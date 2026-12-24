"""Personal drafts only. Review, publication and archival remain in the browser."""
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import json
import re
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZipFile, ZIP_DEFLATED

from gateway_mcp.services import corporate_skills, skill_lifecycle as life
from gateway_mcp.services import skill_library as library, skill_packages, skill_review

PREFIX = 'gateway_skill_draft_'
NOTICE = ('Проверены файлы и структура. Внешние страницы и смысл инструкций не проверялись. '
          'Удалите конфиденциальные данные. Черновик видят автор и владелец Платформы.')
GUIDANCE = {
    'draft': 'Проверьте текст. После согласия автора отправьте редакцию владельцу.',
    'review': 'Дождитесь решения владельца. Эта редакция закрыта для изменения через MCP.',
    'published': 'Владелец опубликовал навык. Для новой редакции откройте управление версиями.',
    'archived': 'Навык в архиве. Восстановление доступно владельцу в Платформе.',
}
# Heuristic for common accidental inclusions. Never echo the matching value.
SECRET = re.compile(
    r'-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|'
    r'\bBearer[ \t]+[A-Za-z0-9._~+/-]{12,}|'
    r'\b(?:password|passwd|api[_-]?key|client_secret|access_token|refresh_token|пароль)'
    r"""["']?\s*[:=]\s*["']?[^\s<${*"'\\]{6,}|"""
    r'https://[^/\s]+/rest/\d+/[\w-]{10,}/', re.I)


def inspect_content(payload):
    if any(SECRET.search(text) for text in [payload['title'], *payload['files'].values()]):
        raise ValueError('Похоже, в материале есть ключ или пароль. Замените значение учебным примером.')
    report = skill_review.inspect_snapshot(payload)
    if report['attention_count']:
        issue = next((i for i in report['issues'] if i['level']=='attention'), {})
        reason = {
            'file_missing': 'Не найден файл по ссылке. Добавьте его в ZIP или исправьте ссылку.',
            'requirements_invalid': 'Проверьте формат requirements.json.',
            'link_outside_package': 'Ссылка должна вести внутрь пакета.',
            'version_mismatch': 'Укажите одинаковые версии в карточке и SKILL.md.',
            'scan_limit': 'Сократите длинные строки или количество ссылок.',
            'reference_missing': 'Нет определения ссылки в Markdown.',
        }.get(issue.get('code'), 'Проверьте ссылки и структуру инструкции.')
        raise ValueError(reason + (f" Строка {issue['line']}." if 'line' in issue else ''))
    try:
        skill_packages.validate_files(payload['files'])
    except skill_packages.ReferencePathError:
        raise
    except ValueError:
        raise ValueError('Проверьте пути и комплектность пакета, включая skill-package.json.') from None
    suggestions = []
    main = payload['files']['SKILL.md'].casefold()
    if not any(term in main for term in ('пример', 'example', 'образец')):
        suggestions.append('Покажите на учебном примере, что получит сотрудник.')
    if not any(term in main for term in ('результат', 'выход', 'формат', 'output', 'верни')):
        suggestions.append('Уточните формат ответа, например таблицу или список.')
    return {'suggestions': suggestions, 'file_count': report['files'], 'bytes': report['bytes'],
            'links_checked': report['local_file_links_checked'],
            'external_unchecked': report['external_links_unchecked'],
            'warnings': sorted({i['code'] for i in report['issues']}), 'notice': NOTICE}


def _revision(value):
    if type(value) is not int or not 1 <= value <= 2147483647:
        raise ValueError('Укажите актуальную редакцию из статуса навыка.')


def _pack(markdown, zip_base64, previous):
    if bool(markdown) == bool(zip_base64):
        raise ValueError('Передайте один материал. Нужен текст SKILL.md или ZIP в base64.')
    if zip_base64:
        if len(zip_base64) > 4 * ((library.MAX_PACKAGE + 2) // 3):
            raise ValueError('Архив не должен превышать 2 МиБ.')
        try:
            return 'skill.zip', b64decode(zip_base64, validate=True)
        except ValueError:
            raise ValueError('Проверьте кодировку ZIP в base64.') from None
    data = markdown.encode('utf-8')
    library._text(data)
    if not previous or len(previous['files']) == 1:
        return 'SKILL.md', data
    # A text edit only replaces SKILL.md. Preserve every supporting text verbatim.
    buf = BytesIO()
    with ZipFile(buf, 'w', compression=ZIP_DEFLATED) as archive:
        for path, text in previous['files'].items():
            archive.writestr(path, data if path == 'SKILL.md' else text.encode('utf-8'))
    return 'skill.zip', buf.getvalue()


def _prepare(actor, title, markdown, zip_base64, skill_id, revision):
    if bool(skill_id) != bool(revision):
        raise ValueError('Для правки нужны ID навыка и текущая редакция.')
    previous = None
    if skill_id:
        _revision(revision)
        with library._db() as conn, conn.cursor() as cur:
            row = life._workflow(cur, actor, skill_id, revision, own_only=True)
            if row['stage'] != 'draft':
                raise ValueError('Можно менять только свои черновики.')
            previous = life._snapshot(cur, skill_id, row['candidate_revision'])
    filename, content = _pack(markdown, zip_base64, previous)
    parsed = library.parse_upload(filename, content)
    version = None
    if previous:
        main = parsed['files']['SKILL.md'].decode('utf-8-sig').replace('\r\n','\n')
        if not (main.startswith('---\n') and re.search(r'^version\s*:', main.split('\n---\n', 1)[0], re.M)):
            version = previous['version']
    payload = life._payload(title, parsed, version)
    report = inspect_content(payload)
    if previous and previous['fingerprint'] == payload['fingerprint']:
        raise ValueError('В новой редакции нет изменений.')
    # This digest binds the preview to the material. It is not approval or a credential.
    binding = [actor.subject, skill_id, revision, payload['fingerprint']]
    check_id = sha256(json.dumps(binding, separators=(',', ':')).encode()).hexdigest()
    key = uuid5(NAMESPACE_URL, 'platforma:draft:' + check_id)
    bundled = corporate_skills.list_skills()['skills']
    with library._db() as conn, conn.cursor() as cur:
        existing = None
        if not skill_id:
            cur.execute('select skill_id from platforma_skill_workflows where author_subject=%s and upload_key=%s',
                        (actor.subject, key))
            existing = cur.fetchone()
        if not existing:
            life._check_title(cur, payload['title'], skill_id or None, bundled)
    preview = {**report, 'title': payload['title'], 'version': payload['version'], 'check_id': check_id,
               'removed_files': sorted(set(previous['files']) - set(payload['files'])) if previous else [],
               'existing': bool(existing), 'saved': False}
    return preview, dict(title=payload['title'], filename=filename, content=content, bundled=bundled), key


def check(actor, *, title, markdown='', zip_base64='', skill_id='', revision=0):
    life._authorize(actor, mcp_tool=PREFIX+'check')
    return _prepare(actor, title, markdown, zip_base64, skill_id, revision)[0]


def save(actor, *, title, check_id, confirmed, markdown='', zip_base64='', skill_id='', revision=0):
    life._authorize(actor, mcp_tool=PREFIX+('update' if skill_id else 'create'))
    if confirmed is not True:
        raise ValueError('Сначала покажите материал автору и получите согласие на сохранение.')
    preview, kwargs, key = _prepare(actor, title, markdown, zip_base64, skill_id, revision)
    if check_id != preview['check_id']:
        raise ValueError('Материал или редакция изменились. Повторите проверку перед сохранением.')
    if skill_id:
        row = life.update_draft(actor, skill_id=skill_id, expected_revision=revision,
                                version=preview['version'], via_mcp=True, **kwargs)
        return {'skill_id': skill_id, 'revision': row['revision'], 'stage': 'draft', 'saved': True}
    row = life.create_draft(actor, upload_key=str(key), via_mcp=True, **kwargs)
    if row['replayed']:
        return {'skill_id': row['name'], 'replayed': True, 'saved': False,
                'next': 'Черновик уже создавался. Прочитайте его текущий статус перед следующим действием.'}
    return {'skill_id': row['name'], 'revision': row['revision'], 'stage': 'draft', 'saved': True}


def submit(actor, *, skill_id, revision, confirmed):
    _revision(revision)
    if confirmed is not True:
        raise ValueError('Нужно согласие автора на отправку этой редакции владельцу.')
    row = life.transition(actor, skill_id=skill_id, expected_revision=revision, action='submit',
                          bundled=[], via_mcp=True)
    return {'skill_id': skill_id, 'revision': row['revision'], 'stage': 'review',
            'status': life.LABELS['review'], 'next': GUIDANCE['review']}


def _summary(row):
    return {'skill_id': row['skill_id'], 'revision': row['revision'], 'stage': row['stage'],
            'status': life.LABELS[row['stage']], 'title': row['title'], 'version': row['version'],
            'catalog_visible': row['published_revision'] is not None and row['stage'] != 'archived'}


def status(actor, *, skill_id='', path='', offset=0, revision=0):
    life._authorize(actor, mcp_tool=PREFIX+'status')
    if type(offset) is not int or offset < 0 or (offset and not path) or (path and not skill_id):
        raise ValueError('Для чтения файла нужны ID, путь и смещение от нуля.')
    if revision:
        _revision(revision)
    if (revision and not skill_id) or (offset and not revision):
        raise ValueError('Для продолжения чтения передайте ID и номер редакции из первой части.')
    with library._db() as conn, conn.cursor() as cur:
        if not skill_id:
            cur.execute("""select w.*,v.title,v.version from platforma_skill_workflows w
                join platforma_skill_versions v on v.skill_id=w.skill_id and v.revision=w.candidate_revision
                where w.author_subject=%s order by w.updated_at desc,w.skill_id""",(actor.subject,))
            return {'items': [_summary(r) for r in cur.fetchall()]}
        row = life._workflow(cur, actor, skill_id, revision or None, own_only=True)
        if path and row['stage'] == 'archived':
            raise ValueError('Материал в архиве. Содержимое можно посмотреть в истории Платформы.')
        payload = life._snapshot(cur, skill_id, row['candidate_revision'])
        cur.execute("""select e.revision,e.action,n.note from platforma_skill_workflow_events e
            left join platforma_skill_review_notes n on n.event_id=e.id
            where e.skill_id=%s order by e.id desc limit 1""",(skill_id,))
        last = cur.fetchone()
        returned = bool(last and last['action']=='changes_requested')
        result = _summary({**row,'title':payload['title'],'version':payload['version']})
        result.update(files=sorted(payload['files']), needs_changes=returned,
                      feedback=last['note'] if returned else None,
                      next='Исправьте замечания и сохраните новую редакцию.' if returned else GUIDANCE[row['stage']])
        if path:
            text = payload['files'].get(path)
            if text is None or offset > len(text):
                raise ValueError('Проверьте имя файла и смещение.')
            end = min(offset + 8192, len(text))
            result.update(path=path, text=text[offset:end], next_offset=end if end<len(text) else None)
        return result
