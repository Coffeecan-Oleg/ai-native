"""Portal-scoped inbox of unverified VibeCode metadata. Names are never credentials."""
import re
from collections import Counter
from uuid import UUID, uuid4

from gateway_mcp.services import application_registry as reg, registry_notices

SOURCE = 'vibecode:inventory'
ACTIONS = {'invite', 'withdraw', 'ignore', 'restore', 'claim', 'reject'}
KINDS = {'app':'Витрина', 'server':'Сервер', 'legacy-app':'Старое приложение'}


def event(db, item, action, actor=None, target=None):
    row = db.execute("""insert into registry_discovery_events(discovery_id,action,actor_subject,recipient)
        values (%s,%s,%s,%s) returning event_id""",
        (item['id'],action,actor.subject if actor else 'registry-sync',target)).fetchone()
    if action == 'invite' and registry_notices.enabled():
        db.execute("""insert into registry_author_notices(event_id,discovery_revision)
                      values (%s,%s)""", (row['event_id'],item['revision'] + 1))


def reconcile(db, apps, signals):
    """Called under the snapshot lock. One commit covers the entire inventory and its timestamp."""
    existing = {(r['kind'],r['external_id']):r for r in db.execute(
        'select * from registry_discoveries where portal=%s for update', (reg.PORTAL,))}
    records = {('app',key):value for key,value in apps.items()} | signals
    for (kind,key), data in records.items():
        prev = existing.pop((kind,key), None)
        identity = (data['title'], data['author'], data.get('server_id'))
        if not prev:
            row = db.execute("""insert into registry_discoveries
                (id,portal,kind,external_id,title,reported_owner,server_id)
                values (%s,%s,%s,%s,%s,%s,%s) returning id""",
                (uuid4(),reg.PORTAL,kind,key,*identity)).fetchone()
            event(db,row,'found')
            continue
        changed = not prev['visible'] or identity != (prev['title'],prev['reported_owner'],prev['server_id'])
        if changed:
            db.execute("""update registry_discoveries set title=%s,reported_owner=%s,server_id=%s,
                visible=true,recipient=null,dismissed=false,revision=revision+1,seen_at=clock_timestamp()
                where id=%s""", (*identity,prev['id']))
            event(db,prev,'returned' if not prev['visible'] else 'changed')
    # Refresh the timestamp of unchanged items only once per batch.
    db.execute("""update registry_discoveries set seen_at=clock_timestamp()
                  where portal=%s and visible and not (id=any(%s::uuid[]))""",
               (reg.PORTAL,[r['id'] for r in existing.values()]))
    for prev in existing.values():
        if prev['visible']:
            db.execute("""update registry_discoveries set visible=false,recipient=null,
                          revision=revision+1 where id=%s""", (prev['id'],))
            event(db,prev,'missing')


def current(db):
    last, good, fresh = reg._observations(db)
    return bool(fresh and good['source']==SOURCE)


def requests(db, actor):
    if not current(db):
        return []
    return db.execute("""select id,revision,title,kind from registry_discoveries
        where portal=%s and recipient=%s and visible and not dismissed and project_id is null
        order by title,id""", (reg.PORTAL,actor.subject)).fetchall()


def dashboard(db, projects, last, good, usable, query, state):
    entries = db.execute("""select d.*, delivery.status as notice_status, delivery.retry as notice_retry
        from registry_discoveries d left join lateral (
        select n.status,n.attempts>0 as retry from registry_discovery_events e join registry_author_notices n using(event_id)
        where e.discovery_id=d.id and n.discovery_revision=d.revision and e.recipient=d.recipient
    ) delivery on true where portal=%s
        order by first_seen desc,title,id""",(reg.PORTAL,)).fetchall()
    active = bool(usable and good['source']==SOURCE)
    by_id = {p['id']:p for p in projects}
    by_key = {}
    for p in projects:
        if p['proposed_id']:
            by_key.setdefault(p['proposed_id'],[]).append(p)
    # A formerly unmatched server may later join the catalogue. Never migrate ownership by inference.
    prior = {r['server_id']:r['project_id'] for r in entries
             if r['kind']=='server' and r['project_id'] and r['server_id']}
    stats = Counter()
    result = []
    actual = good['items'] if good and good['source']==SOURCE else {}
    for r in entries:
        app = r['kind']=='app'
        key = r['external_id']
        related = list(by_key.get(key,())) if app else []
        for pid in (r['project_id'],prior.get(r['server_id']) if app else None):
            if pid in by_id and by_id[pid] not in related:
                related.append(by_id[pid])
        r['related'] = related
        r['warnings'] = []
        if app and r['visible']:
            stats['apps'] += 1
            if any(p['linked_id']==key for p in related):
                stats['linked'] += 1
            if actual.get(key,{}).get('server_match'):
                stats['matched'] += 1
            if actual.get(key,{}).get('check_owner'):
                r['warnings'].append('Проверьте владельца сервера')
        if len(related)>1:
            r['warnings'].append('Несколько карточек')
        if r['dismissed']:
            bucket = 'ignored'
        elif not r['visible']:
            bucket = 'missing'
        elif related:
            bucket = 'linked' if app and any(p['linked_id']==key for p in related) and not r['warnings'] else 'review'
        elif r['recipient']:
            bucket = 'waiting'
        else:
            bucket = 'new' if app else 'signals'
        r['bucket'] = bucket
        stats['bucket_'+bucket] += 1
        if state and bucket!=state:
            continue
        if query and query.strip().casefold() not in ' '.join((r['title'],r['reported_owner'],key)).casefold():
            continue
        result.append(r)
    events = db.execute("""select e.action,e.recorded_at,d.title,e.actor_subject,e.recipient
        from registry_discovery_events e join registry_discoveries d on d.id=e.discovery_id
        where d.portal=%s order by e.event_id desc limit 8""",(reg.PORTAL,)).fetchall()
    return dict(entries=result,stats=stats,active=active,last=last,good=good,events=events,
                notice_channel=registry_notices.channel())


def submit(db, actor, form):
    action = form['action']
    personal = action in ('claim','reject')
    if not personal and not reg.admin(actor):
        raise PermissionError
    extra = {'claim':{'purpose','version','stage','origin'},'invite':{'recipient'}}.get(action,set())
    if set(form)!={'id','revision','action','confirm'} | extra or form['confirm']!='yes':
        raise ValueError
    db.execute("select pg_advisory_xact_lock(hashtextextended('registry-snapshot',0))")
    r = db.execute('select * from registry_discoveries where portal=%s and id=%s for update',
                   (reg.PORTAL,UUID(form['id']))).fetchone()
    if not r or (personal and r['recipient']!=actor.subject):
        raise PermissionError
    if str(r['revision'])!=form['revision'] or r['project_id']:
        raise reg.Conflict
    recipient = None
    project = None
    key = r['external_id'] if r['kind']=='app' else None
    if action in ('invite','claim'):
        if not current(db) or not r['visible'] or r['dismissed']:
            raise reg.Conflict
        if key and db.execute("""select 1 from registry_projects
                where portal=%s and proposed_id=%s""",(reg.PORTAL,key)).fetchone():
            raise reg.Conflict
        if key and r['server_id'] and db.execute("""select 1 from registry_discoveries where portal=%s
                and kind='server' and server_id=%s and project_id is not null""",
                (reg.PORTAL,r['server_id'])).fetchone():
            raise reg.Conflict
    if action=='invite':
        member,_ = reg.identity.parse_subject(actor.subject)
        if r['recipient'] or not re.fullmatch('[1-9][0-9]{0,18}',form['recipient']):
            raise ValueError
        recipient = f"bitrix24:{member}:{form['recipient']}"
        if registry_notices.enabled() and not registry_notices.allowed(recipient):
            raise PermissionError
    elif action=='claim':
        # The trusted personal session supplies both author and responsible person.
        project = reg._create(db,actor,dict(action='create',nonce=str(uuid4()),confirm='yes',
            title=r['title'][:120],proposed_id=key or '',**{k:form[k] for k in extra}))
    elif action=='withdraw' and not r['recipient']:
        raise reg.Conflict
    elif action in ('ignore','restore') and (r['recipient'] or r['dismissed']==(action=='ignore')):
        raise reg.Conflict
    db.execute("""update registry_discoveries set revision=revision+1,recipient=%s,
        dismissed=%s,project_id=%s where id=%s""",(recipient,action=='ignore',project,r['id']))
    event(db,r,action,actor,recipient or r['recipient'])
    return project
