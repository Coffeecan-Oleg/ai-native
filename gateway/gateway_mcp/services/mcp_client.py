"""Display-only application hints. Never use these values for access decisions.

No raw request header, arbitrary client name, OAuth identifier or redirect is
copied into a label. No per-person or process-global "last client" cache.
"""
import re

LABELS = {
    'chatgpt': 'ChatGPT', 'claude': 'Claude', 'claude-code': 'Claude Code',
    'codex': 'Codex', 'cursor': 'Cursor', 'opencode': 'OpenCode', 'openclaw': 'OpenClaw',
    'vscode': 'VS Code', 'bitrix-cowork': 'Коворк/Код', 'gigacowork': 'GigaCowork',
    'gigacode': 'GigaCode',
}
SOURCES = {
    'oauth': 'По адресу возврата при входе',
    'registered_uri': 'По адресу в регистрации приложения',
    'registration': 'По названию при регистрации',
    'client': 'Название сообщает сам клиент',
    'agent': 'По названию в HTTP-запросе',
}
_ALIASES = {
    **{key: key for key in LABELS},
    'chatgpt web': 'chatgpt', 'chatgpt-desktop': 'chatgpt', 'chatgpt desktop': 'chatgpt',
    'claude desktop': 'claude', 'claude-desktop': 'claude', 'claude-ai': 'claude',
    'claude code': 'claude-code', 'claude-code-cli': 'claude-code',
    'codex-desktop': 'codex', 'codex desktop': 'codex', 'codex-cli': 'codex',
    'codex_cli_rs': 'codex', 'codex-mcp-client': 'codex', 'codex-app-server': 'codex',
    'cursor-vscode': 'cursor', 'cursor desktop': 'cursor',
    'vs code': 'vscode', 'visual studio code': 'vscode', 'visual studio code - insiders': 'vscode',
    'vibecode': 'bitrix-cowork', 'bitrix24 cowork': 'bitrix-cowork',
    'коворк/код': 'bitrix-cowork', 'битрикс24 коворк/код': 'bitrix-cowork',
    'giga cowork': 'gigacowork', 'giga code': 'gigacode',
    'opencode-desktop': 'opencode', 'openclaw-gateway': 'openclaw',
}
_RETURN = {
    'https://chatgpt.com/connector_platform_oauth_redirect': 'chatgpt',
    'https://claude.ai/api/mcp/auth_callback': 'claude',
    'https://vibecode.bitrix24.tech/api/connectors/mcp-servers/oauth/callback': 'bitrix-cowork',
}
_VERSION = re.compile(r'[0-9]{1,4}(?:\.[0-9]{1,4}){0,3}')


def _known(value):
    if isinstance(value, str) and len(value) <= 96:
        return _ALIASES.get(value.strip().lower())
    return None


def _callback(uri):
    if not isinstance(uri, str) or len(uri) > 512:
        return None
    if re.fullmatch(r'https://chatgpt\.com/connector/oauth/[a-zA-Z0-9_-][a-zA-Z0-9_.~-]{0,255}', uri):
        return 'chatgpt'
    return _RETURN.get(uri)


def oauth_hint(metadata, redirect=None):
    """Use only the actual validated redirect, or a single unambiguous registration on refresh."""
    metadata = metadata if isinstance(metadata, dict) else {}
    if redirect is None:
        uris = metadata.get('redirect_uris')
        if not isinstance(uris, list) or len(uris) != 1:
            return {}
        name = _callback(uris[0])
        source = 'registered_uri'
    else:
        name = _callback(redirect)
        source = 'oauth'
    if not name:
        name = _known(metadata.get('client_name'))
        source = 'registration'
    return {'name': name, 'source': source} if name else {}


def safe_hint(value):
    if isinstance(value, dict):
        name, source = value.get('name'), value.get('source')
        if isinstance(name, str) and name in LABELS and source in ('oauth', 'registered_uri', 'registration'):
            return {'name': name, 'source': source}
    return {}


def clean(value):
    """Normalize on read too, including the original {name, version} diagnostic records."""
    value = value if isinstance(value, dict) else {}
    name, version = value.get('name'), value.get('version')
    source = value.get('source') or 'client'
    if not isinstance(name, str) or name not in LABELS or not isinstance(source, str) or source not in SOURCES:
        return {'name': 'unknown', 'version': ''}
    result = {'name': name, 'version': version if isinstance(version, str) and _VERSION.fullmatch(version) else ''}
    if source != 'client':
        result['source'] = source
    return result


def display(value):
    info = clean(value)
    if info['name'] == 'unknown':
        return 'Не определено', 'Недостаточно данных о приложении'
    label = LABELS[info['name']]
    if info['version']:
        label += ' ' + info['version']
    return label, SOURCES[info.get('source', 'client')]


def _request_data(mcp):
    if mcp is not None:
        ctx = mcp.get_context()
        # Use the same raw SDK request as the generic audit hook.
        ctx = getattr(ctx, 'request_context', ctx)
    else:
        from mcp.server.lowlevel.server import request_ctx
        ctx = request_ctx.get()
    params = getattr(getattr(ctx, 'session', None), 'client_params', None)
    info = getattr(params, 'clientInfo', None)
    if info is None:
        meta = getattr(ctx, 'meta', None)
        extra = meta if isinstance(meta, dict) else getattr(meta, 'model_extra', None)
        if isinstance(extra, dict):
            info = extra.get('io.modelcontextprotocol/clientInfo')
    read = info.get if isinstance(info, dict) else lambda key: getattr(info, key, None)
    name = _known(read('name')) or _known(read('title'))
    if name:
        return clean({'name': name, 'version': read('version')})
    request = getattr(ctx, 'request', None)
    scope = getattr(request, 'scope', {})
    if isinstance(scope, dict) and 'company_grant' in scope:
        return clean(scope.get('company_application'))
    return agent_hint(getattr(request, 'headers', {}).get('user-agent', ''))


def agent_hint(agent):
    # Do not infer the product from generic SDKs, browsers or substrings.
    if isinstance(agent, str) and len(agent) <= 128:
        product, sep, version = agent.partition('/')
        name = _known(product)
        if name and sep and _VERSION.fullmatch(version):
            return clean({'name': name, 'version': version, 'source': 'agent'})
    return {}


def current(mcp=None):
    """Resolve this call only. A missing SDK context must never fail a tool call."""
    try:
        from mcp.server.auth.middleware.auth_context import get_access_token
        claims = getattr(get_access_token(), 'claims', None) or {}
        hint = safe_hint(claims.get('mcp_client'))
    except (AttributeError, LookupError, ImportError, RuntimeError):
        hint = {}
    try:
        reported = _request_data(mcp)
    except (AttributeError, LookupError, ImportError, RuntimeError, TypeError, ValueError):
        reported = {}
    if hint and (hint['source'] != 'registration' or not reported or reported.get('source') == 'agent'):
        # A known OAuth service identifies the connection. Never attach a
        # conflicting client's version to it, including in proxied sessions.
        if reported.get('name') == hint['name']:
            hint['version'] = reported['version']
        return clean(hint)
    return clean(reported)


def journal_text(row):
    """Plain display strings for both the admin and the employee journal."""
    if row.get('mcp_client') is None:
        return '—', ''
    return display(row['mcp_client'])
