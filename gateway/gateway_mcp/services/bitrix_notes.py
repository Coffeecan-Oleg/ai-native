"""Read live Bitrix24 knowledge with the caller's own portal grant."""
from html.parser import HTMLParser
import json
import re
import time

import httpx

from gateway_mcp.services import bitrix_identity as identity, external_limits
from gateway_mcp.services.knowledge import _snippet

PATHS = {'bitrix24/notes/489.md': 489, 'bitrix24/notes/531.md': 531}
ROUTE = {'transport': 'bitrix24-rest', 'name': 'note.document.get'}
SEARCH_ROUTE = {'transport': 'bitrix24-rest', 'name': 'note.document.search.list'}
RECONNECT = 'Откройте «Платформу Акметрон» в Битрикс24 под своей учётной записью и повторите поиск. Если ошибка сохраняется, попросите администратора проверить право приложения на Базу знаний (note).'
DENIED = {'BITRIX_REST_V3_EXCEPTION_ACCESSDENIEDEXCEPTION',
          'BITRIX_REST_V3_EXCEPTION_ENTITYNOTFOUNDEXCEPTION'}
# Links verified against the published table of contents. If a heading changes,
# its text remains searchable, with a citation to the article instead.
SECTIONS = {
    (489, 'Что понадобится'): ('chto-ponadobitsya', ''),
    (489, 'Шаг 1. Откройте Платформу в Битрикс24'): ('shag-1-otkroyte-platformu-v-bitriks24', ''),
    (489, 'Если не получилось'): ('esli-ne-poluchilos', ''),
    (489, 'Что прислать для помощи'): ('chto-prislat-dlya-pomoshchi', ''),
    (489, 'Шаг 2. Подключите Платформу в своём ИИ-приложении'):
        ('shag-2-podklyuchite-platformu-v-svoyem-ii-prilozhenii',
         'Как подключить помощника к Платформе? Как подключить MCP в ИИ-приложении?'),
    (489, 'Шаг 3. Отправьте проверочный запрос'):
        ('shag-3-otpravte-proverochnyy-zapros', 'Как проверить подключение помощника?'),
    (489, 'Коворк/Код: после добавления MCP перезапустите приложение'):
        ('kovork-kod-posle-dobavleniya-mcp-perezapustite-prilozhenie', 'Как подключить Коворк/Код?'),
    (531, '1. Найдите подходящую инструкцию'):
        ('1-naydite-podkhodyashchuyu-instruktsiyu', 'Как найти подходящий навык?'),
    (531, '2. Скопируйте запрос из карточки'):
        ('2-skopiruyte-zapros-iz-kartochki', 'Как применить найденный навык? Как использовать готовый навык?'),
    (531, '4. Проверьте результат и журнал'):
        ('4-proverte-rezultat-i-zhurnal', 'Где посмотреть результат и журнал применения навыка?'),
    (531, 'Часть А. Использовать готовый навык'): ('chast-a-ispolzovat-gotovyy-navyk', ''),
    (531, '3. Пройдите простой пример'): ('3-proydite-prostoy-primer', ''),
    (531, 'Часть Б. Поделиться своим навыком'): ('chast-b-podelitsya-svoim-navykom', ''),
    (531, '1. Опишите повторяемую задачу'): ('1-opishite-povtoryaemuyu-zadachu', ''),
    (531, '2. Получите файл SKILL.md'): ('2-poluchite-fayl-skill-md', ''),
    (531, '3. Загрузите черновик'): ('3-zagruzite-chernovik', 'Как загрузить черновик навыка?'),
    (531, '4. Отправьте на проверку и дождитесь публикации'):
        ('4-otpravte-na-proverku-i-dozhdites-publikatsii', ''),
    (531, '5. Передайте коллегам ссылку и готовый запрос'):
        ('5-peredayte-kollegam-ssylku-i-gotovyy-zapros', ''),
    (531, 'Как обновлять и убирать устаревшее'): ('kak-obnovlyat-i-ubirat-ustarevshee', ''),
    (531, 'Если навык должен работать с другим сервисом'): ('esli-navyk-dolzhen-rabotat-s-drugim-servisom', ''),
}


class SourceUnavailable(RuntimeError):
    """A safe public reason, without request content, upstream errors or credentials."""


def guide_question(path, query):
    key = PATHS[path]
    text = query.rstrip('?.!').strip().casefold()
    return bool(text) and any(text == alias.strip().casefold()
                              for (doc, _), (_, aliases) in SECTIONS.items() if doc == key
                              for alias in aliases.split('?'))


def _token(subject):
    from gateway_mcp.services.storage import get_user_oauth_token
    member, user = identity.parse_subject(subject)
    identity.require_member(member)
    try:
        try:
            record = get_user_oauth_token(identity.PROVIDER, subject)
        except Exception:
            raise SourceUnavailable('bitrix_notes_unavailable') from None
        if not record or set(record['scopes']) != {'user_brief', 'note'}:
            raise SourceUnavailable('bitrix_notes_reconnect_required')
        envelope = json.loads(record['access_token'])
        if (envelope['member_id'] != member or record['metadata']['user_id'] != user
                or record['metadata']['portal'] != identity.PORTAL or envelope['expires_at'] <= time.time()):
            raise SourceUnavailable('bitrix_notes_reconnect_required')
        return envelope['access_token']
    except (TypeError, KeyError, ValueError):
        raise SourceUnavailable('bitrix_notes_reconnect_required') from None


def _rest(actor, route, fields):
    token = _token(actor.subject)
    try:
        permit = external_limits.require(route, actor)
        external_limits.consume(permit, route, actor)
        with httpx.Client(follow_redirects=False, trust_env=False, timeout=4) as client:
            with client.stream('POST', f'https://{identity.PORTAL}/rest/api/{route["name"]}',
                               json={**fields, 'auth': token}) as response:
                status = response.status_code
                if status in (429, 503):
                    external_limits.cooldown(route, external_limits.retry_after(response.headers.get('Retry-After')))
                    raise SourceUnavailable('bitrix_notes_unavailable')
                buf = bytearray()
                for chunk in response.iter_bytes():
                    if len(buf) + len(chunk) > 256 * 1024:
                        raise SourceUnavailable('bitrix_notes_unavailable')
                    buf.extend(chunk)
        payload = json.loads(buf)
        error = payload.get('error')
        code = error.get('code') if isinstance(error, dict) else error
        if code in DENIED:
            return None
        if code in ('expired_token', 'insufficient_scope', 'INVALID_CREDENTIALS'):
            raise SourceUnavailable('bitrix_notes_reconnect_required')
        if status != 200 or error:
            raise SourceUnavailable('bitrix_notes_unavailable')
        result = payload['result']
        if not isinstance(result, dict):
            raise SourceUnavailable('bitrix_notes_unavailable')
        return result
    except (httpx.HTTPError, external_limits.LimitError, ValueError, TypeError, AttributeError, KeyError):
        raise SourceUnavailable('bitrix_notes_unavailable') from None


def document_id(path):
    match = re.fullmatch(r'bitrix24/notes/([1-9][0-9]{0,17})\.md', path) if isinstance(path, str) else None
    return int(match[1]) if match else None


def read(actor, space, path, *, all_bases=False):
    key = document_id(path) if all_bases else PATHS.get(path)
    if not identity.notes_enabled() or key is None:
        raise PermissionError('corporate_knowledge_document_denied')
    result = _rest(actor, ROUTE, {'id':key})
    item = result.get('item') if result is not None else None
    if not isinstance(item, dict) or type(item.get('id')) is not int or item['id'] != key or item.get('state') != 'live':
        raise PermissionError('corporate_knowledge_document_denied')
    if not all_bases and item.get('collectionId') != 29:
        raise PermissionError('corporate_knowledge_document_denied')
    if not isinstance(item.get('markdown'), str) or not isinstance(item.get('title'), str):
        raise SourceUnavailable('bitrix_notes_unavailable')
    return {'space': space, 'path': path, 'id': f'bitrix24-note-{item["id"]}',
            'title': item['title'], 'content': item['markdown'], 'kind': 'note',
            'source_url': f'https://{identity.PORTAL}/note/document/{item["id"]}/',
            'updated_at': item.get('contentUpdatedAt') or ''}


class _SnippetText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def search_portal(actor, space, query, limit):
    """Search the portal index once. It authorises every returned hit for this user."""
    result = _rest(actor, SEARCH_ROUTE, {'query':query, 'pagination':{'limit':limit}})
    if result is None:
        raise SourceUnavailable('bitrix_notes_access_denied')
    if not isinstance(result.get('items'), list) or type(result.get('hasMore')) is not bool:
        raise SourceUnavailable('bitrix_notes_unavailable')
    hits = []
    seen = set()
    for row in result['items'][:limit]:
        if not isinstance(row, dict):
            raise SourceUnavailable('bitrix_notes_unavailable')
        key, title = row.get('documentId'), row.get('title')
        if type(key) is not int or not 1 <= key < 10**18 or not isinstance(title, str):
            raise SourceUnavailable('bitrix_notes_unavailable')
        if key in seen:
            continue
        seen.add(key)
        snippet = _SnippetText()
        try:
            snippet.feed(str(row.get('snippet') or '')[:4096])
            snippet.close()
        except (ValueError, AssertionError):
            snippet.parts.clear()
        hits.append({'space':space, 'kind':'note', 'path':f'bitrix24/notes/{key}.md',
                     'id':f'bitrix24-note-{key}', 'title':title, 'snippet':''.join(snippet.parts)[:800],
                     'source_url':f'https://{identity.PORTAL}/note/document/{key}/',
                     'score':90-len(hits)})
    return hits, result['hasMore'] or len(result['items']) > limit


def sections(markdown):
    heading, body, fence = '', [], ''
    for line in markdown.splitlines():
        marker = re.match(r'^\s{0,3}(\x60{3,}|~{3,})(.*)$', line)
        if marker:
            run, tail = marker.groups()
            if not fence:
                fence = run
            elif run.startswith(fence) and not tail.strip():
                fence = ''
        match = None if fence or marker else re.match(r'^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$', line)
        if match:
            if body:
                yield heading, '\n'.join(body).strip()
            heading, body = match[1].strip(), []
        else:
            body.append(line)
    if body:
        yield heading, '\n'.join(body).strip()


def best_section(document, question):
    doc_id = PATHS[document['path']]
    best = None
    for heading, body in sections(document['content']):
        if not body:
            continue
        anchor, aliases = SECTIONS.get((doc_id, heading), ('', ''))
        score, word = question.match(heading + '\n' + aliases, body)
        if score and (best is None or score > best['score']):
            best = {k: v for k, v in document.items() if k != 'content'}
            best.update(score=score, section=heading, snippet=_snippet(body, word, size=1800))
            if anchor:
                best['source_url'] += '#' + anchor
    if best is None:
        score, _ = question.match(document['title'], '')
        if score:
            best = {k: v for k, v in document.items() if k != 'content'}
            best.update(score=score, snippet=_snippet(document['content'], ''))
    return best
