"""Opt-in in-app guidance for a signed-in Bitrix employee. No personal data retrieval."""
import json
import os
import secrets
from html import escape
from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from gateway_mcp.config import public_url
from gateway_mcp.services import bitrix_identity, corporate_access, corporate_skills, help_qwen, skill_library
from gateway_mcp.services.auth import auth_enabled
from gateway_mcp.web import web_actor

ASK = "/platforma/help/ask"
LIMIT = 1536
SECTIONS = {
    "/platforma/skills": "skills", "/platforma/skills/view": "card",
    "/platforma/skills/manage": "drafts", "/platforma/skills/upload": "upload",
}
PICKS = {
    "overview": ("start", "find", "quick", "check"),
    "skills": ("find", "use", "copy", "upload"),
    "card": ("use", "copy", "favorites", "version"),
    "drafts": ("publish", "version", "upload"),
    "upload": ("upload", "publish", "version"),
    "connection": ("check", "expired", "report", "access"),
    "guide": ("basics", "use", "access"),
}
STATIC = Path(__file__).resolve().parents[1] / "help_assets" / "in-app-help.js"


def enabled():
    return (bool(os.getenv("GATEWAY_HELP_QWEN_USERS", "").strip()) and auth_enabled()
            and corporate_access.enabled() and corporate_skills.enabled() and skill_library.enabled())


def eligible(actor):
    if (actor is None or actor.tool_allowlist is not None or "skills:read" not in actor.scopes
            or actor.subject == os.getenv("GATEWAY_KNOWLEDGE_GUIDE_SUBJECT")):
        return False
    try:
        member, user = bitrix_identity.parse_subject(actor.subject)
    except PermissionError:
        return False
    pin = os.getenv("GATEWAY_BITRIX_MEMBER_ID", "")
    if pin and member != pin:
        return False
    audience = os.getenv("GATEWAY_HELP_QWEN_USERS", "").strip()
    return audience == "all" or user in {v.strip() for v in audience.split(",")}


def _markup(page, nonce, workspace=False):
    def shortcut(key):
        return (f'<button type="button" data-choice="{key}"><span>{escape(help_qwen.TOPICS[key][0])}</span>'
                '<span aria-hidden="true">›</span></button>')

    tips = "".join(
        f'<template data-tip="{key}"><h3>{escape(title)}</h3><p>{escape(body)}</p>'
        f'<a class="ah-link" href="{escape(path, quote=True)}">{escape(label)}</a></template>'
        for key, (title, body, path, label) in help_qwen.TOPICS.items()
    )
    presets = "".join(shortcut(key) for key in PICKS[page])
    use_model = help_qwen.endpoint() is not None
    privacy = ("Текст остаётся в этом окне. Для подбора инструкции Qwen получит только тип задачи и раздел."
               if use_model else "Текст вопроса обрабатывается в этом окне. Личные данные не нужны.")
    signal = ('<svg width="26" height="26" viewBox="0 0 28 28" aria-hidden="true" fill="none">'
              '<path d="M2 15h5l4-10 5 18 4-11 2 3h4" stroke="currentColor" stroke-width="2.4" '
              'stroke-linecap="round" stroke-linejoin="round"/></svg>')
    css = STATIC.with_suffix('.css').read_text(encoding="utf-8")
    script = STATIC.read_text(encoding="utf-8")
    if not workspace and page != 'card':
        from gateway_mcp.routes.employee_tasks import COPY_SCRIPT
        script = COPY_SCRIPT + script
    return f"""
<style>{css}</style>
<aside id="ak-help" data-area="{page}" data-model="{int(use_model)}" aria-label="Помощь по Платформе">
<button type="button" data-launch aria-haspopup="dialog" aria-controls="ah-panel" hidden>{signal}Помощник</button>
<dialog id="ah-panel" aria-labelledby="ah-title">
<div class="ah-top"><span class="ah-sign">{signal}</span>
<div><strong id="ah-title">Помощник по Платформе</strong>
<small>{escape(help_qwen.PAGES[page])}</small></div>
<button type="button" data-close aria-label="Закрыть помощника">×</button></div>
<div class="ah-scroll">
<div data-index>
<h3>Чем вам помочь?</h3>
<div class="ah-presets">{presets}</div>
<div class="ah-personal">
<button type="button" data-list="favorites">Избранное</button>
<button type="button" data-list="recent">Недавние</button>
</div></div>
<div data-view hidden>
<button type="button" data-back>‹ Все вопросы</button>
<section data-result aria-live="polite"></section></div>
<div role="status" aria-atomic="true"></div>
</div>
<div class="ah-foot"><label for="ak-help-question">Ваш вопрос</label>
<div class="ah-field"><textarea id="ak-help-question" rows="2" maxlength="300" autocomplete="off"
 spellcheck="false" aria-describedby="ah-policy" placeholder="Например, как найти зависшие сделки?"></textarea>
<button type="button" data-ask aria-label="Получить подсказку" title="Получить подсказку">
<svg viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="currentColor" stroke-width="2"
 stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="M12 20V4m-7 7 7-7 7 7"/></svg></button></div>
<small id="ah-policy">{privacy}</small></div>
</dialog>{tips}</aside><script nonce="{nonce}">{script}</script>"""


def attach(response, actor, page, nonce=None):
    if response.status_code != 200 or response.media_type != "text/html":
        return response
    workspace = (page in {"overview", "skills", "card"} and corporate_access.enabled()
                 and b'data-ak-workspace="' in response.body)
    help_on = page in PICKS and enabled() and eligible(actor)
    check_copy = page == "connection" and b'id="copy-task"' in response.body
    if not workspace and not help_on and not check_copy:
        return response
    before, marker, after = response.body.rpartition(b"</body>")
    if not marker:
        return response
    policy = response.headers.get("content-security-policy", "")
    nonce = nonce or secrets.token_urlsafe(24)
    try:
        panel = _markup(page, nonce, workspace).encode() if help_on else b""
    except OSError:
        panel = b""
    if check_copy and not panel:
        # With help enabled _markup already loads this same frame-safe handler.
        from gateway_mcp.routes.employee_tasks import COPY_SCRIPT
        panel = (f'<script nonce="{nonce}">' + COPY_SCRIPT + '</script>').encode()
    if workspace:
        from gateway_mcp.routes.employee_tasks import COPY_SCRIPT, WORKSPACE_SCRIPT
        script = ("" if page == "card" else COPY_SCRIPT) + WORKSPACE_SCRIPT
        panel += (f'<script nonce="{nonce}">' + script + '</script>').encode()
    if not panel:
        return response
    if policy:
        # Keep frame, form, style and base restrictions. Never allow inline JS globally.
        if "script-src " not in policy:
            policy += f"; script-src 'nonce-{nonce}'"
        elif page == "overview" and "script-src 'self';" in policy:
            # The verified Bitrix launch must still load the local frame client and SDK.
            policy = policy.replace("script-src 'self';", f"script-src 'self' 'nonce-{nonce}';")
        elif f"'nonce-{nonce}'" not in policy:
            return response
        if "connect-src " not in policy:
            policy += "; connect-src 'self'"
        else:
            policy = policy.replace("connect-src 'none'", "connect-src 'self'")
        response.headers["Content-Security-Policy"] = policy
    response.body = before + panel + marker + after
    response.headers["Content-Length"] = str(len(response.body))
    response.headers["Cache-Control"] = "no-store"
    return response


def _reply(status, **fields):
    return JSONResponse(fields, status_code=status, headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})


def _unique(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError("duplicate key")
    return result


def _authorized(request):
    try:
        actor = web_actor(request)
        return actor if eligible(actor) else None
    except (HTTPException, PermissionError, ValueError):
        return None


async def ask(request):
    if not enabled():
        return _reply(404)
    headers = request.headers
    if (headers.getlist("origin") != [public_url()] or headers.getlist("x-platforma-help") != ["1"]
            or headers.get("sec-fetch-site", "same-origin") != "same-origin"
            or "authorization" in headers or not request.cookies):
        return _reply(403)
    if (request.scope.get("query_string") or "content-encoding" in headers
            or headers.getlist("content-type") != ["application/json"]):
        return _reply(400)
    actor = _authorized(request)
    if actor is None:
        return _reply(403)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > LIMIT:
            return _reply(413)
        raw.extend(chunk)
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if (not isinstance(data, dict) or set(data) != {"page", "signals"}
                or not isinstance(data["page"], str) or data["page"] not in PICKS
                or not help_qwen.valid(data["signals"])):
            return _reply(400)
    except (ValueError, RecursionError):
        return _reply(400)

    topic = await help_qwen.classify(actor.subject, data["page"], data["signals"])
    if topic is None:
        return _reply(503)
    current = _authorized(request)
    if current is None or current.subject != actor.subject:
        return _reply(403)
    return _reply(200, topic=topic)


def register_in_app_help(mcp):
    mcp.custom_route(ASK, methods=["POST"], include_in_schema=False)(ask)
