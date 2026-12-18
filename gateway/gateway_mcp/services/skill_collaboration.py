"""Personal contributions. A proposal is never a catalogue item or a permission grant."""
import base64
import hashlib
import re
from pathlib import PurePosixPath
from uuid import UUID, uuid4

from gateway_mcp.services import (
    corporate_skills as skills, platforma_onboarding as users, skill_editions as editions,
    skill_library as library, skill_lifecycle as life, skill_review, skill_workspace,
)

MAIN = 'SKILL.md'
STALE = 'Навык уже изменился. Откройте свежую версию и проверьте правку заново.'
SECRET = re.compile(r'(?i)-----BEGIN [\w ]*PRIVATE KEY|(?:password|api[_-]?key|token|пароль)\s*[:=]\s*\S{6,}|'
                    r'bearer\s+[a-z0-9._-]{12,}|/rest/\d+/[\w-]{8,}/|(?:ghp_|sk-)[a-z0-9_-]{18,}')


def _employee(actor):
    skill_workspace.require_employee(actor)
    if not life.enabled() or not skills.enabled():
        raise PermissionError
    if users.is_owner(actor):
        users.require_owner(actor)


def _safe(value, minimum, maximum):
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise ValueError(f'Нужно от {minimum} до {maximum} знаков.')
    library._text(value.encode())
    if SECRET.search(value):
        raise ValueError('Похоже на пароль или ключ. Уберите секреты и используйте вымышленный пример.')
    return value


def split(text):
    text = text.lstrip('\ufeff').replace('\r\n', '\n').replace('\r', '\n')
    end = text.find('\n---\n', 4, 16384) if text.startswith('---\n') else -1
    if text.startswith('---\n') and end == -1:
        raise ValueError('Проверьте заголовок исходного навыка.')
    return (text[:end+5], text[end+5:]) if end >= 0 else ('', text)


def suggest(original, idea):
    """Local, deterministic helper. No model or external requests."""
    idea = _safe(idea, 4, 1200).strip()
    if re.search('таблиц', idea, re.I) and all(part in idea.lower() for part in ('оплат', 'штраф', 'гарант')):
        change = ('Отдельно сравни сроки оплаты, штрафы и гарантийные обязательства. '
                  'Для каждого изменения укажи пункт договора и заполни таблицу.\n\n'
                  '| Условие | Было | Стало | Что проверить |\n| --- | --- | --- | --- |\n\n'
                  'Если условие отсутствует, укажи это явно. Не додумывай данные.')
    else:
        change = re.sub(r'(?i)^хочу,?\s+чтобы\s+', '', idea)
        change = change[:1].upper() + change[1:]
        change = 'Учти пожелание сотрудника при подготовке результата.\n\n' + change
    return original.rstrip() + '\n\n## Дополнительные требования к результату\n\n' + change + '\n'


def next_version(value):
    match = re.fullmatch(r'(\d+\.\d+\.)(\d+)', value)
    if match:
        return match[1] + str(int(match[2]) + 1)
    suffix = re.fullmatch(r'(.*)-r(\d+)', value)
    return ((suffix[1] if suffix else value)[:50] + '-r' +
            (str(int(suffix[2]) + 1) if suffix else '1'))


def _current(actor, key):
    if not isinstance(key, str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,127}', key):
        raise ValueError('Неверный адрес навыка.')
    row = skill_workspace.published(skills.list_skills(actor)['skills']).get(key)
    if not row:
        raise PermissionError
    return row


def _base(row):
    # Include the catalogue revision to invalidate changes to legacy titles too.
    return hashlib.sha256(f"{editions.digest(row)}:{row['revision']}".encode()).hexdigest()


def _parts(cur, row, *, all_files=False):
    files, omitted = {}, []
    if row['origin'] == 'uploaded':
        life.readable(cur, row['name'])
        cur.execute("""select path,content from platforma_shared_skill_files
                       where skill_id=%s and (%s or path='SKILL.md')""", (row['name'], all_files))
        files = {f['path']: bytes(f['content']) for f in cur.fetchall()}
    else:
        for path, spec in row['files'].items():
            if not all_files and path != MAIN:
                continue
            unsupported = PurePosixPath(path).suffix.casefold() not in library.TEXT_SUFFIXES
            if (unsupported and path != 'LICENSE') or spec['bytes'] > library.MAX_FILE:
                omitted.append(path)
                continue
            data = skills._read_bundle(row, 'akmetron-corporate', path)
            if data['encoding'] == 'utf-8':
                files[path] = data['content'].encode()
            else:
                blob = bytearray()
                while True:
                    blob.extend(base64.b64decode(data['content'], validate=True))
                    if data['next_offset'] is None:
                        break
                    data = skills._read_bundle(row, 'akmetron-corporate', path, data['next_offset'])
                files[path] = bytes(blob)
    if set(files) | set(omitted) != (set(row['files']) if all_files else {MAIN}):
        raise ValueError('Комплект навыка изменился. Откройте его заново.')
    for path, blob in files.items():
        spec = row['files'][path]
        if len(blob) != spec['bytes'] or hashlib.sha256(blob).hexdigest() != spec['sha256']:
            raise ValueError('Контрольная сумма материала не совпадает.')
    return files, omitted


def _candidate(cur, row, body, *, fork_title=None):
    files, omitted = _parts(cur, row, all_files=True)
    header, before = split(library._text(files[MAIN]))
    body = _safe(body.replace('\r\n', '\n').replace('\r', '\n'), 4, library.MAX_FILE)
    if not header and body.lstrip('\ufeff').startswith('---\n'):
        raise ValueError('В редакторе меняется только текст инструкции.')
    if fork_title is None and body.strip() == before.strip():
        raise ValueError('Текст пока не изменился. Добавьте правку.')
    version = next_version(row['version']) if fork_title is None else '1.0.0'
    header = re.sub(r'(?m)^version[ \t]*:.*$', f'version: "{version}"', header)
    files[MAIN] = (header + body).encode()
    parsed = library.parse_upload(MAIN, files[MAIN])
    if fork_title is not None:
        # Distinguish the copy when exported to a client that reads the YAML name.
        if header:
            variant = 'variant-' + uuid4().hex
            header = re.sub(r'(?m)^name[ \t]*:.*$', 'name: ' + variant, header)
            files[MAIN] = (header + body).encode()
        # Apply the same full package checks as the upload form.
        import io
        import zipfile
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for path, blob in files.items():
                archive.writestr(path, blob)
        parsed = library.parse_upload('skill.zip', stream.getvalue())
    else:
        parsed['manifest'] = {path: row['files'][path] for path in files} | parsed['manifest']
        parsed['files'] = files
    parsed['description'] = row['description']
    payload = life._payload(row['title'] if fork_title is None else fork_title, parsed, version)
    report = skill_review.inspect_snapshot(payload)
    return payload, report, omitted


def _label(actor):
    return (actor.login or 'Сотрудник')[:100]


def _proposal(cur, actor, row, identifier):
    cur.execute('select * from platforma_skill_proposals where id=%s and skill_id=%s',
                (UUID(identifier), row['name']))
    prop = cur.fetchone()
    if not prop or not (row['is_author'] or users.is_owner(actor) or prop['author_subject'] == actor.subject):
        raise PermissionError
    return prop


def inbox(actor, *, total=False, page=1, rows=None):
    _employee(actor)
    if not 1 <= page <= 100000:
        raise ValueError('Неверный номер страницы.')
    visible = skill_workspace.published(skills.list_skills(actor)['skills'] if rows is None else rows)
    review = [k for k, v in visible.items() if users.is_owner(actor) or v['is_author']]
    with library._db() as conn, conn.cursor() as cur:
        if total:
            cur.execute("""select count(*) n from platforma_skill_proposals
                           where skill_id=any(%s) and status='pending'""", (review,))
            return cur.fetchone()['n']
        cur.execute("""select id,skill_id,status,submitted_at,author_label,summary,base_version
                       from platforma_skill_proposals where skill_id=any(%s)
                       and (author_subject=%s or skill_id=any(%s))
                       order by (status='pending') desc,submitted_at desc,id limit 51 offset %s""",
                    (list(visible), actor.subject, review, (page-1)*50))
        return [r | {'title': visible[r['skill_id']]['title']} for r in cur.fetchall()]


def view(actor, key, *, proposal='', restore=None, fork=False):
    _employee(actor)
    with library._db() as conn, conn.cursor() as cur:
        row = _current(actor, key)
        files, omitted = _parts(cur, row, all_files=fork)
        body = split(library._text(files[MAIN]))[1]
        base = _base(row)
        cur.execute("""select round(avg(score),1) average, count(*) votes,
                       max(score) filter(where actor_subject=%s) mine
                       from platforma_skill_ratings where skill_id=%s and base_hash=%s""",
                    (actor.subject, key, base))
        stats = cur.fetchone()
        cur.execute("""select e.id,e.version,e.base_version,e.published_at,p.author_label,
                       p.decision_label,p.decision_note from platforma_skill_editions e
                       join platforma_skill_proposals p on p.id=e.proposal_id
                       where e.skill_id=%s and p.status='published' order by e.id desc limit 100""", (key,))
        changes = cur.fetchall()
        cur.execute('select source_id,source_version from platforma_skill_forks where skill_id=%s', (key,))
        origin = cur.fetchone()
        previous = None
        if restore:
            cur.execute("""select prior_text,base_version from platforma_skill_editions
                           where skill_id=%s and id=%s""", (key, int(restore)))
            previous = cur.fetchone()
            if not previous:
                raise ValueError('Нет такой редакции.')
            previous['body'] = split(previous.pop('prior_text'))[1]
        prop = _proposal(cur, actor, row, proposal) if proposal else None
        check = None
        if prop and prop['base_hash'] == base and prop['status'] == 'pending':
            _, check, omitted = _candidate(cur, row, prop['instruction'])
        return dict(row=row, base=base, body=body, omitted=omitted, stats=stats, changes=changes,
                    origin=origin, previous=previous, proposal=prop, check=check,
                    owner=users.is_owner(actor), subject=actor.subject)


def _publish(cur, actor, row, prop, payload, prior):
    key = row['name']
    bundle_hash = None
    if row['origin'] == 'uploaded':
        workflow = life._adopt_locked(cur, actor, key, row['revision'])
        if workflow['stage'] != 'published':
            raise ValueError('У автора уже есть черновик или версия на проверке. Сначала завершите её.')
        revision = workflow['revision'] + 1
        life._insert_snapshot(cur, key, revision, payload, actor)
        workflow = life._advance(cur, workflow, 'draft', candidate=revision)
        life._event(cur, workflow, actor, 'draft_updated')
        bundled = skills.list_skills()['skills']
        for action in ('submit', 'publish'):
            workflow = life._transition_locked(cur, actor, key, workflow['revision'], action, bundled, True)
    else:
        raw = next(item for item in skills._catalog()['skills'] if item['name'] == key)
        bundle_hash = editions.digest(raw)
    cur.execute("""select 1 from platforma_skill_editions where skill_id=%s and version=%s""",
                (key, payload['version']))
    if cur.fetchone():
        raise ValueError('Номер версии уже занят. Проверьте обновления исходного комплекта.')
    cur.execute("""insert into platforma_skill_editions
                   (proposal_id,skill_id,base_version,version,bundle_hash,prior_text,instruction,entry_hash)
                   values (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (prop['id'], key, row['version'], payload['version'], bundle_hash, prior,
                 payload['files'][MAIN], payload['manifest'][MAIN]['sha256']))


def act(actor, key, form):
    op = form['op']
    _employee(actor)
    if op in ('publish', 'decline'):
        users.require_owner(actor)
    with library._db() as conn, conn.cursor() as cur:
        library._lock(cur)
        row = _current(actor, key)
        base = _base(row)
        if form['base'] != base and op not in ('withdraw', 'decline'):
            raise ValueError(STALE)
        if op == 'rate':
            if form['score'] not in ('1','2','3','4','5'):
                raise ValueError('Выберите оценку от 1 до 5.')
            cur.execute("""insert into platforma_skill_ratings(skill_id,base_hash,actor_subject,score)
                           values (%s,%s,%s,%s) on conflict(skill_id,base_hash,actor_subject)
                           do update set score=excluded.score,updated_at=now()""",
                        (key, base, actor.subject, int(form['score'])))
            return {'tab': 'rate', 'saved': 'yes'}
        if op in ('submit','fork'):
            if form.get('ack') != 'yes':
                raise ValueError('Проверьте текст и подтвердите отправку.')
            title = library.clean_title(form['title']) if op == 'fork' else None
            payload, _, omitted = _candidate(cur, row, form['body'], fork_title=title)
            if op == 'fork':
                if omitted and form.get('text_only') != 'yes':
                    raise ValueError('Подтвердите исключение перечисленных файлов из копии.')
                uid = UUID(form['nonce'])
                # A form key must not reassign the origin of an existing draft.
                cur.execute('select 1 from platforma_skill_workflows where upload_key=%s', (uid,))
                if cur.fetchone():
                    raise ValueError('Черновик уже создан. Откройте раздел «Мои черновики и версии».')
                result = life._create_locked(cur, actor, uid, payload, skills.list_skills()['skills'])
                cur.execute("""insert into platforma_skill_forks(skill_id,source_id,source_version,source_hash)
                               values (%s,%s,%s,%s)""", (result['name'], key, row['version'], base))
                return {'draft': result['name']}
            if form['kind'] not in ('idea', 'edit', 'restore'):
                raise ValueError('Неизвестный вид предложения.')
            summary = _safe(form['summary'], 4, 1200).strip()
            cur.execute("""select count(*) n from platforma_skill_proposals
                           where author_subject=%s and submitted_at>now()-interval '24 hours'""",
                        (actor.subject,))
            if cur.fetchone()['n'] >= 30:
                raise ValueError('За сутки можно отправить до 30 предложений.')
            identifier = uuid4()
            cur.execute("""insert into platforma_skill_proposals
                           (id,skill_id,base_hash,base_version,author_subject,author_label,kind,summary,instruction)
                           values (%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing returning id""",
                        (identifier, key, base, row['version'], actor.subject, _label(actor),
                         form['kind'], summary, form['body'].replace('\r\n','\n')))
            if not cur.fetchone():
                raise ValueError('Ваше предложение уже на проверке. Его можно отозвать в разделе «Предложения».')
            return {'proposal': str(identifier)}
        if op not in ('publish','decline','withdraw'):
            raise ValueError('Неизвестное действие.')
        prop = _proposal(cur, actor, row, form['proposal'])
        if prop['status'] != 'pending':
            raise ValueError('Предложение уже рассмотрено.')
        note = None
        if op == 'withdraw':
            if prop['author_subject'] != actor.subject:
                raise PermissionError
            status = 'withdrawn'
        else:
            note = _safe(form['note'], 4, 500).strip()
            status = 'declined'
            if op == 'publish':
                if prop['base_hash'] != base:
                    raise ValueError(STALE)
                if form.get('ack') != 'yes':
                    raise ValueError('Сначала подтвердите проверку текста, прав и примера результата.')
                payload, report, _ = _candidate(cur, row, prop['instruction'])
                if report['attention_count'] and form.get('issues') != 'yes':
                    raise ValueError('Проверьте замечания к материалам и подтвердите решение.')
                prior = library._text(_parts(cur, row)[0][MAIN])
                _publish(cur, actor, row, prop, payload, prior)
                status = 'published'
        cur.execute("""update platforma_skill_proposals set status=%s,decision_by=%s,decision_label=%s,
                       decision_note=%s,decided_at=now() where id=%s and status='pending' returning id""",
                    (status, actor.subject, _label(actor), note, prop['id']))
        if not cur.fetchone():
            raise ValueError('Предложение уже рассмотрено.')
        return {'proposal': str(prop['id'])}
