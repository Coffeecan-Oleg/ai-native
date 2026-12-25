"""One browser-bound decision per new personal OAuth connection, before code issuance."""
import asyncio
from html import escape
import os
from urllib.parse import parse_qs, urlsplit

from starlette.responses import HTMLResponse, RedirectResponse

from gateway_mcp.services import auth, bitrix_identity, corporate_access as access
from gateway_mcp.services.observability import audit_event

PATH = '/oauth/skill-drafts'
COOKIE = '__Host-platforma-drafts'
HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
           'X-Frame-Options': 'DENY', 'X-Content-Type-Options': 'nosniff',
           'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"}


def _eligible(actor, stored):
    if (not access.drafts_enabled() or actor.tool_allowlist is not None
            or 'skills:read' not in actor.scopes or access.DRAFT_SCOPE not in auth.supported_scopes()):
        return False
    required = {'skills:read', access.DRAFT_SCOPE}
    for raw in (stored.get('scope', ''), os.getenv('GATEWAY_MCP_OAUTH_SCOPES', '')):
        if raw and not required <= set(raw.replace(',', ' ').split()):
            return False
    tools = os.getenv('GATEWAY_MCP_OAUTH_TOOLS', '')
    if tools and not (access.DRAFT_READ | access.DRAFT_WRITE) <= set(tools.replace(',', ' ').split()):
        return False
    possible = access.fresh_actor(actor.subject, ceiling=required)
    return required <= set(possible.scopes)


def consent_page(actor, stored):
    if not _eligible(actor, stored):
        return None
    target = urlsplit(stored['redirect_uri'])
    destination = escape(target.scheme + '://' + (target.hostname or '') +
                         (':' + str(target.port) if target.port else '') + target.path)
    nonce = auth.create_oauth_state_payload(
        {'flow': 'skill_drafts_consent', 'subject': actor.subject, 'authorization': stored},
        ttl_seconds=300)
    body = f"""<!doctype html><html lang="ru"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Доступ к черновикам · Акметрон</title>
    <style>body{{margin:8vh auto;max-width:36em;padding:1.5rem;font:17px/1.5 system-ui;color:#172e47}}
    h1{{font-size:1.65rem;line-height:1.2}}code{{overflow-wrap:anywhere}}button{{background:#154f9e;
    color:white;padding:.8em;margin:.4em 0;cursor:pointer;border:none;border-radius:10px;font:inherit;width:100%}}
    button+button{{background:#e8f1ff;color:#113e79}}</style>
    <h1>Разрешить этому подключению работать с вашими черновиками?</h1>
    <p>{escape(actor.display)} · Акметрон</p><p>Возврат в приложение<br><code>{destination}</code></p>
    <p>Помощник сможет читать ваши черновики и замечания владельца, проверять файлы,
    создавать и менять черновики и отправлять их на проверку. Публикация остаётся у владельца.</p>
    <p>Разрешайте доступ только знакомому приложению. Выбор действует и при продлении этого подключения.</p>
    <p>Для просмотра и использования готовых навыков можно продолжить без черновиков.
    Выберите один вариант в течение 5 минут.</p>
    <form method="post" action="{PATH}"><input type="hidden" name="nonce" value="{escape(nonce)}">
    <button name="choice" value="skip">Продолжить без черновиков</button>
    <button name="choice" value="allow">Разрешить работу с моими черновиками</button></form></html>"""
    # A no-referrer document makes browsers send Origin: null on form POST.
    # Send the origin only, never the callback path, OAuth code or query string.
    response = HTMLResponse(body, headers={**HEADERS, 'Referrer-Policy': 'strict-origin'})
    response.set_cookie(COOKIE, nonce, max_age=300, secure=True, httponly=True, samesite='strict', path='/')
    return response


def _finish(nonce, choice):
    saved = auth.pop_oauth_state(nonce)
    if not saved or saved.get('flow') != 'skill_drafts_consent':
        raise ValueError
    actor = access.fresh_actor(saved['subject'])
    stored = saved['authorization']
    if stored['flow'] != 'mcp_oauth_authorize' or not access.enabled():
        raise ValueError
    grant = choice == 'allow'
    if grant and not _eligible(actor, stored):
        raise PermissionError
    code = auth.create_mcp_authorization_code(actor, {**stored, 'draft_consent': grant})
    target = auth.build_redirect_uri_with_params(stored['redirect_uri'], {
        'code': code, 'state': stored.get('client_state', ''), 'iss': auth.issuer_url()})
    audit_event(event='corporate_login', actor=actor, tool='bitrix24_login', system='identity',
                decision='allow', scope='', status='ok', arguments={'channel':'mcp', 'own_drafts':grant})
    response = RedirectResponse(target, status_code=303, headers=HEADERS)
    response.delete_cookie(COOKIE, path='/', secure=True, httponly=True, samesite='strict')
    return response


def register_consent(server):
    @server.custom_route(PATH, methods=['POST'], include_in_schema=False)
    async def draft_consent(request):
        try:
            if (not access.drafts_enabled() or request.query_params
                    or request.headers.get('content-type', '').split(';')[0] != 'application/x-www-form-urlencoded'
                    or request.headers.get('origin') != auth.public_url().rstrip('/')):
                raise ValueError
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > 512:
                    raise ValueError
                body.extend(chunk)
            fields = parse_qs(body.decode('ascii'), strict_parsing=True, keep_blank_values=True, max_num_fields=2)
            nonce, = fields['nonce']
            choice, = fields['choice']
            if choice not in ('allow', 'skip') or not bitrix_identity.browser_state_matches(
                    nonce, request.cookies.get(COOKIE, '')):
                raise ValueError
            return await asyncio.to_thread(_finish, nonce, choice)
        except Exception:
            return HTMLResponse('Подтверждение недействительно. Вернитесь в ИИ-приложение и начните '
                                'новое подключение. Оставьте одну вкладку входа и сделайте выбор в течение '
                                '5 минут. Если ошибка повторится, сообщите администратору название приложения '
                                'и время ошибки. Ссылку из браузера не пересылайте.',
                                status_code=403, headers=HEADERS)
