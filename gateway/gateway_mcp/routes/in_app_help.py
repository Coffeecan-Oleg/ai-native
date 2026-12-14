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
    "overview": ("start", "meeting", "connect"),
    "skills": ("find", "meeting", "upload"),
    "card": ("use", "connect", "version"),
    "drafts": ("publish", "version", "upload"),
    "upload": ("upload", "publish", "version"),
    "connection": ("check", "connect", "report"),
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


def _markup(page, nonce):
    def shortcut(key):
        return f'<button type="button" data-choice="{key}">{escape(help_qwen.TOPICS[key][0])}</button>'

    # Only curated general directions, never page HTML, employee details or results.
    tips = "".join(
        f'<article data-tip="{key}" hidden><strong>{escape(title)}</strong>'
        f'<p>{escape(body)}</p><a href="{escape(path, quote=True)}">{escape(label)} →</a></article>'
        for key, (title, body, path, label) in help_qwen.TOPICS.items()
    )
    presets = "".join(shortcut(key) for key in PICKS[page])
    return f"""
<style>
#ak-help {{position:fixed;bottom:16px;right:16px;z-index:90;max-width:calc(100vw - 32px);font:15px/1.48 Inter,system-ui,sans-serif;color:#16233f}}
#ak-help summary {{cursor:pointer;list-style:none;padding:11px 18px;font-weight:600;background:#175f9f;color:white;
 border-radius:24px;width:fit-content;margin-left:auto;box-shadow:0 4px 12px #163a6126}}
#ak-help summary::-webkit-details-marker {{display:none}}
#ak-help[open] summary {{display:none}}
#ak-help .ah-box {{background:white;border:1px solid #cddced;border-radius:16px;width:385px;max-width:100%;
 max-height:min(80vh,660px);overflow:auto;overscroll-behavior:contain;padding:18px;box-sizing:border-box;box-shadow:0 12px 40px #173a6433}}
#ak-help .ah-row {{display:flex;align-items:center;justify-content:space-between;gap:8px}}
#ak-help button {{cursor:pointer;white-space:normal;height:auto;min-height:36px;font:inherit;font-weight:600;
 color:#154e82;background:#edf5ff;border:0;border-radius:8px;text-align:left;padding:8px 11px;box-shadow:none}}
#ak-help button:hover {{background:#dcecff}}
#ak-help button[data-choice] {{display:block;width:100%;margin:7px 0;font-size:14px}}
#ak-help textarea {{display:block;box-sizing:border-box;resize:vertical;min-height:65px;width:100%;font:inherit;
 padding:8px 10px;background:white;color:#16233f;border:1px solid #91aec9;border-radius:8px;margin:6px 0}}
#ak-help label {{display:block;font:inherit;font-weight:600;color:#16233f;margin-top:12px}}
#ak-help small {{display:block;font-size:13px;color:#425675;margin:5px 0 11px}}
#ak-help button[data-ask] {{text-align:center;background:#175f9f;color:white;width:100%}}
#ak-help button:disabled {{opacity:.65}}
#ak-help article {{padding:14px;background:#edf6ff;border-radius:12px;font-size:14px}}
#ak-help article[hidden] {{display:none}}
#ak-help article p {{margin:7px 0;color:#16233f;overflow-wrap:anywhere}}
#ak-help a {{color:#075194;text-decoration:underline}}
#ak-help [role=status] {{color:#355575;font-size:13px;margin:9px 0}}
#ak-help :focus-visible {{outline:3px solid #bf6d0b;outline-offset:2px}}
</style>
<details id="ak-help" data-area="{page}">
<summary>Помощь</summary>
<div class="ah-box">
<div class="ah-row"><strong>Помощник по Платформе</strong>
<button type="button" data-close aria-label="Закрыть помощь">Закрыть</button></div>
<small>Раздел «{escape(help_qwen.PAGES[page])}»</small>
{presets}
<label for="ak-help-question">Ваш вопрос о Платформе</label>
<textarea id="ak-help-question" rows="2" maxlength="300" autocomplete="off" spellcheck="false"
 placeholder="Например, как оформить итоги встречи?"></textarea>
<small>Для подбора подсказки ваш вопрос и название раздела получит корпоративная Qwen.
Не вставляйте пароли, данные клиентов и документы.</small>
<button type="button" data-ask>Получить подсказку</button>
<div role="status"></div><div aria-live="polite">{tips}</div>
</div></details><script nonce="{nonce}">{STATIC.read_text(encoding="utf-8")}</script>"""


def attach(response, actor, page, nonce=None):
    if (response.status_code != 200 or page not in PICKS or not enabled() or not eligible(actor)
            or response.media_type != "text/html"):
        return response
    before, marker, after = response.body.rpartition(b"</body>")
    if not marker:
        return response
    policy = response.headers.get("content-security-policy", "")
    nonce = nonce or secrets.token_urlsafe(24)
    try:
        panel = _markup(page, nonce).encode()
    except OSError:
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
        if (not isinstance(data, dict) or set(data) != {"page", "question"}
                or not isinstance(data["page"], str) or data["page"] not in PICKS
                or not help_qwen.valid(data["question"])):
            return _reply(400)
    except (ValueError, RecursionError):
        return _reply(400)

    topic = await help_qwen.classify(actor.subject, data["page"], data["question"])
    if topic is None:
        return _reply(503)
    current = _authorized(request)
    if current is None or current.subject != actor.subject:
        return _reply(403)
    return _reply(200, topic=topic)


def register_in_app_help(mcp):
    mcp.custom_route(ASK, methods=["POST"], include_in_schema=False)(ask)
