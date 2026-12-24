"""Personal application register. No writes to VibeCode, deployment or tool grants."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import re
from uuid import UUID, uuid4

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from gateway_mcp.services import bitrix_identity as identity, corporate_access, platforma_onboarding
from gateway_mcp.services.policy import has_scope

PORTAL = identity.PORTAL
STAGES = dict(idea='Идея', draft='Черновик', building='В разработке', testing='На проверке',
              ready='Готово к выпуску', live='Работает', paused='Приостановлено', archive='В архиве')
ORIGINS = dict(platform='С Платформой', independent='Без Платформы', unknown='Нужно уточнить')
ACTIONS = dict(guide='Обновление инструкции', create='Создание', save='Обновление', offer='Предложение владельцу',
               cancel='Отмена предложения', decline='Отказ', accept='Смена владельца',
               link='Подтверждение связи', unlink='Отмена связи')
FIELDS = ('title', 'purpose', 'version', 'stage', 'origin', 'proposed_id')
HISTORY = (*FIELDS, 'owner_subject', 'owner_name', 'offered_to', 'linked_id')
STALE = timedelta(hours=24)


class Conflict(Exception):
    """Stale revision, invalid transition or contested link."""


def employee(actor):
    if not corporate_access.enabled() or not actor or actor.tool_allowlist is not None:
        raise PermissionError
    identity.parse_subject(actor.subject)
    current = corporate_access.fresh_actor(actor.subject, ceiling=actor.scopes)
    if current.tool_allowlist is not None or not has_scope(current, 'skills:read'):
        raise PermissionError
    return current


def admin(actor):
    return corporate_access.is_owner(actor) and has_scope(actor, 'access:admin')


def label(raw, maximum):
    if not isinstance(raw, str) or not raw.strip() or len(raw) > maximum or '\x00' in raw:
        raise ValueError
    return ' '.join(raw.split())


def stable_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', value):
        raise ValueError
    return value


def _fields(form):
    if form['stage'] not in STAGES or form['origin'] not in ORIGINS:
        raise ValueError
    hint = form['proposed_id'].strip()
    return dict(title=label(form['title'], 120), purpose=label(form['purpose'], 1200),
                version=label(form['version'], 40), stage=form['stage'], origin=form['origin'],
                proposed_id=stable_id(hint) if hint else None)


def _record(db, actor, row, action, observation=None):
    snapshot = {k: row[k] for k in HISTORY}
    if action == 'guide':
        # The previous reader only understands the original event vocabulary.
        snapshot['guide_updated'] = True
        action = 'save'
    if observation:
        snapshot['observation'] = observation
    db.execute("""insert into registry_revisions
        (project_id,revision,action,actor_subject,actor_name,snapshot) values (%s,%s,%s,%s,%s,%s)""",
        (row['id'], row['revision'], action, actor.subject, actor.login, Jsonb(snapshot)))


def _create(db, actor, form):
    if set(form) != {'nonce', 'action', 'confirm', *FIELDS} or form.get('confirm') != 'yes':
        raise ValueError
    values = _fields(form)
    nonce = UUID(form['nonce'])
    row = db.execute("""insert into registry_projects
        (id,portal,author_subject,author_name,owner_subject,owner_name,creation_nonce,revision,
         title,purpose,version,stage,origin,proposed_id)
        values (%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s,%s,%s,%s)
        on conflict (portal,author_subject,creation_nonce) do nothing returning *""",
        (uuid4(), PORTAL, actor.subject, actor.login, actor.subject, actor.login, nonce,
         *(values[k] for k in FIELDS))).fetchone()
    if row:
        _record(db, actor, row, 'create')
        return row['id']
    original = db.execute("""select p.id,r.snapshot from registry_projects p
        join registry_revisions r on r.project_id=p.id and r.revision=1
        where p.portal=%s and p.author_subject=%s and p.creation_nonce=%s and p.owner_subject=%s""",
        (PORTAL, actor.subject, nonce, actor.subject)).fetchone()
    if not original or any(original['snapshot'][k] != v for k, v in values.items()):
        raise Conflict
    return original['id']


def _observations(db):
    last = db.execute("""select id,observed_at,source,outcome from registry_observations
        where portal=%s order by id desc limit 1""", (PORTAL,)).fetchone()
    good = db.execute("""select * from registry_observations where portal=%s and outcome='ok'
        order by id desc limit 1""", (PORTAL,)).fetchone()
    usable = bool(last and good and last['id'] == good['id']
                  and datetime.now(timezone.utc) - good['observed_at'] <= STALE)
    return last, good, usable


def _change(db, actor, row, form):
    action = form['action']
    if action in ('link', 'unlink'):
        if not admin(actor):
            raise PermissionError
        if action == 'link':
            _, good, usable = _observations(db)
            key = row['proposed_id']
            if (not usable or str(good['id']) != form['observation'] or not key or row['linked_id']
                    or key not in good['items'] or form['confirm'] != 'yes'):
                raise Conflict
            row['linked_id'] = key
            row['observation'] = dict(id=good['id'], source=good['source'],
                                      at=good['observed_at'].isoformat())
        elif row['linked_id'] and form['confirm'] == 'yes':
            row['linked_id'] = None
        else:
            raise Conflict
    elif action in ('accept', 'decline'):
        if actor.subject != row['offered_to']:
            raise PermissionError
        if action == 'accept':
            row.update(owner_subject=actor.subject, owner_name=actor.login)
        row['offered_to'] = None
    elif row['owner_subject'] != actor.subject:
        raise PermissionError
    elif action == 'save':
        changes = _fields(form)
        if row['linked_id'] and row['linked_id'] != changes['proposed_id']:
            raise Conflict
        if all(row[k] == v for k, v in changes.items()):
            return False
        row.update(changes)
        # Consent covers exactly the card shown when the offer was made.
        row['offered_to'] = None
    elif action == 'offer' and not row['offered_to']:
        member, uid = identity.parse_subject(actor.subject)
        if not re.fullmatch(r'[1-9]\d{0,18}', form['recipient'], re.ASCII) or form['recipient'] == uid:
            raise ValueError
        row['offered_to'] = f"bitrix24:{member}:{form['recipient']}"
    elif action == 'cancel' and row['offered_to']:
        row['offered_to'] = None
    else:
        raise Conflict
    return True


def submit(actor, form):
    from gateway_mcp.services import registry_discovery, registry_guide
    actor = employee(actor)
    action = form['action']
    with platforma_onboarding._db() as db:
        if action in registry_discovery.ACTIONS:
            return registry_discovery.submit(db,actor,form)
        if action == 'guide':
            return registry_guide.save(db,actor,form)
        if action == 'create':
            return _create(db, actor, form)
        extra = {'save': FIELDS, 'offer': ('recipient',), 'link': ('observation','confirm'),
                 'unlink': ('confirm',)}.get(action, ())
        if action not in ACTIONS or set(form) != {'action','id','revision', *extra}:
            raise ValueError
        if action == 'link':
            db.execute("select pg_advisory_xact_lock(hashtextextended('registry-snapshot',0))")
        row = db.execute("select * from registry_projects where portal=%s and id=%s for update",
                         (PORTAL, UUID(form['id']))).fetchone()
        if not row or (not admin(actor) and actor.subject not in (row['owner_subject'], row['offered_to'])):
            raise PermissionError
        if str(row['revision']) != form['revision']:
            raise Conflict
        if _change(db, actor, row, form):
            observation = row.get('observation')
            try:
                row = db.execute("""update registry_projects set
                    title=%s,purpose=%s,version=%s,stage=%s,origin=%s,proposed_id=%s,
                    owner_subject=%s,owner_name=%s,offered_to=%s,linked_id=%s,
                    updated_at=clock_timestamp(),revision=revision+1 where id=%s returning *""",
                    (*(row[k] for k in HISTORY), row['id'])).fetchone()
            except UniqueViolation:
                raise Conflict from None
            _record(db, actor, row, action, observation)
        return row['id'] if admin(actor) or actor.subject == row['owner_subject'] else None


def read(actor, *, view='', project='', query='', stage='', state=''):
    from gateway_mcp.services import registry_discovery, registry_guide
    actor = employee(actor)
    manager = admin(actor)
    if view in ('review','inventory') and not manager:
        raise PermissionError
    if view not in ('', 'new', 'review','inventory','requests') or (stage and stage not in STAGES) or len(query) > 120:
        raise ValueError
    if view == 'new':
        return {}
    with platforma_onboarding._db() as db:
        db.execute('set transaction isolation level repeatable read, read only')
        if view == 'requests':
            return dict(requests=registry_discovery.requests(db,actor), active=registry_discovery.current(db))
        if project:
            row = db.execute("""select * from registry_projects where portal=%s and id=%s
                and (%s or owner_subject=%s)""", (PORTAL, UUID(project), manager, actor.subject)).fetchone()
            if not row:
                raise PermissionError
            history = db.execute("""select * from registry_revisions where project_id=%s
                order by revision desc""", (row['id'],)).fetchall()
            for entry in history:
                if entry['action'] == 'save' and entry['snapshot'].get('guide_updated') is True:
                    entry['action'] = 'guide'
            result = dict(row=row, history=history)
            if row['owner_subject']==actor.subject:
                result['guide'] = registry_guide.prepare(db, actor, row, history)
            if manager and row['proposed_id']:
                last, good, usable = _observations(db)
                if usable and row['proposed_id'] in good['items']:
                    result.update(match=good['items'][row['proposed_id']], observation=last['id'])
            return result
        if view in ('review','inventory'):
            rows = db.execute('select * from registry_projects where portal=%s order by title,id',
                              (PORTAL,)).fetchall()
            last, good, usable = _observations(db)
            if view=='inventory':
                return registry_discovery.dashboard(db,rows,last,good,usable,query,state)
            return dict(last=last, good=good, usable=usable, issues=compare(rows, good))
        invitations = db.execute("""select id,title,revision,owner_name from registry_projects
            where portal=%s and offered_to=%s order by updated_at desc""", (PORTAL, actor.subject)).fetchall()
        rows = db.execute("""select * from registry_projects where portal=%s and (%s or owner_subject=%s)
            and (%s='' or stage=%s) order by updated_at desc,id""",
            (PORTAL, manager, actor.subject, stage, stage)).fetchall()
        query = query.strip().casefold()
        return dict(invitations=invitations,requests=registry_discovery.requests(db,actor),rows=[r for r in rows if query in
                    ' '.join(r[k] for k in ('title','purpose','owner_name','author_name','version')).casefold()])


def compare(rows, good):
    """Report facts and suspicions separately. Absence from one key is never deletion."""
    items = good['items'] if good else {}
    selected = bool(good and good.get('source') == 'vibecode:selected')
    used = {r['linked_id'] for r in rows if r['linked_id']}
    proposed = Counter(r['proposed_id'] for r in rows if r['proposed_id'])
    issues = []
    for r in rows:
        key = r['linked_id']
        if selected and (key or r['proposed_id']) not in items:
            continue
        reasons = []
        if not key:
            reasons.append('Подтвердите связь' if r['proposed_id'] else 'Уточните ID Вайбкода, если приложение там есть')
            if r['proposed_id'] in used:
                reasons.append('ID уже связан с другой карточкой')
            elif proposed[r['proposed_id']] > 1:
                reasons.append('Один ID указан в нескольких карточках')
            if good and r['proposed_id'] and r['proposed_id'] not in items:
                reasons.append('Заявленный ID не виден ключу')
        elif good and key not in items:
            reasons.append('Нет в доступной выборке. Проверьте видимость')
        elif key in items:
            remote = items[key]
            display_title = remote['title'].removeprefix('Приложение: ')
            if r['title'] not in (display_title, remote['title']):
                reasons.append('Различаются названия')
            if remote['author'] and remote['author'].casefold() != r['owner_name'].casefold():
                reasons.append('Сверьте имена владельцев')
            # The editor's save number cannot be compared to an app release label.
            if remote.get('check_owner'):
                reasons.append('Проверьте владельца сервера')
            if r['stage'] == 'live' and remote['status'] in ('STOPPED','ERROR'):
                reasons.append('Проверьте доступность сервера')
            if r['stage'] == 'archive' and remote['status'] == 'RUNNING':
                reasons.append('В архиве, но сервер запущен')
        if reasons:
            issues.append((r, r['proposed_id'], items.get(r['proposed_id']), reasons))
    for key in sorted(items.keys() - used):
        if key not in proposed:
            issues.append((None, key, items[key], ['Укажите этот ID в существующей карточке и проверьте связь' if selected else 'В Вайбкоде без карточки']))
    return issues
