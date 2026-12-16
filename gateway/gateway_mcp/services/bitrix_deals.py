"""Employee-scoped deal reads. Every lookup is a fresh, permission-filtered CRM list."""
import json

import httpx

from gateway_mcp.services import bitrix_identity as identity, corporate_access, external_limits

ROUTE = {'transport': 'bitrix24-rest', 'name': 'crm.item.list'}
FIELDS = ('id', 'title', 'stageId', 'stageSemanticId', 'opportunity', 'currencyId', 'assignedById', 'companyId', 'closedate')
STATES = {'open': 'P', 'won': 'S', 'lost': 'F'}
MAX_BYTES = 256 * 1024
MAX_ID = 2**31 - 1


class DealError(RuntimeError):
    """Public error code. Raw CRM errors and employee data stay out of logs."""


def _request(actor, filters):
    try:
        token = identity.personal_token(actor.subject, 'crm')
    except identity.PersonalGrantError as exc:
        raise DealError(str(exc)) from None
    permit = external_limits.require(ROUTE, actor)
    external_limits.consume(permit, ROUTE, actor)
    body = {'entityTypeId': 2, 'select': list(FIELDS), 'filter': filters,
            'order': {'id': 'ASC'}, 'start': -1, 'auth': token}
    try:
        with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
            with client.stream('POST', f'https://{identity.PORTAL}/rest/crm.item.list.json', json=body) as response:
                status = response.status_code
                if status in (429, 503):
                    external_limits.cooldown(ROUTE, external_limits.retry_after(response.headers.get('Retry-After')))
                    raise DealError('temporarily_unavailable')
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > MAX_BYTES:
                        raise DealError('unavailable')
                    data.extend(chunk)
        payload = json.loads(data)
        code = payload.get('error')
        if status == 401 or code in ('expired_token', 'invalid_token', 'insufficient_scope', 'INVALID_CREDENTIALS'):
            raise DealError('reconnect_required')
        if status == 403 or code in ('ACCESS_DENIED', 'ERROR_ACCESS_DENIED', 'ACCESS_DENIED_ERROR'):
            raise DealError('crm_access_denied')
        if status != 200 or code:
            raise DealError('unavailable')
        rows = payload['result']['items']
        if not isinstance(rows, list) or len(rows) > 50:
            raise DealError('unavailable')
        return rows
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
        raise DealError('unavailable') from None


def _deal(row):
    if not isinstance(row, dict):
        raise DealError('unavailable')
    deal_id = row.get('id')
    if type(deal_id) is not int or not 1 <= deal_id <= MAX_ID or not isinstance(row.get('title'), str):
        raise DealError('unavailable')
    if any(isinstance(row.get(key), (dict, list, bool)) for key in FIELDS):
        raise DealError('unavailable')
    deal = {key: row[key] for key in FIELDS if row.get(key) is not None}
    deal['url'] = f'https://{identity.PORTAL}/crm/deal/details/{deal_id}/'
    return deal


def read(actor, tool, *, deal_id=None, query='', mine_only=False, company_id=None, status='all', after_id=0, limit=10):
    if not identity.deals_enabled() or tool not in corporate_access.DEAL_TOOLS:
        raise PermissionError('deal_access_denied')
    fresh = corporate_access.fresh_actor(actor.subject, ceiling=actor.scope_ceiling, tools=actor.tool_allowlist)
    if (corporate_access.DEAL_SCOPE not in fresh.scopes
            or fresh.tool_allowlist is not None and tool not in fresh.tool_allowlist):
        raise PermissionError('deal_access_denied')
    if tool == 'gateway_deal_get':
        if type(deal_id) is not int or not 1 <= deal_id <= MAX_ID:
            raise DealError('invalid_request')
        try:
            rows = _request(fresh, {'=id': deal_id})
        except DealError as exc:
            if str(exc) == 'crm_access_denied':
                raise DealError('not_found') from None
            raise
        if not rows:
            raise DealError('not_found')
        if len(rows) != 1:
            raise DealError('unavailable')
        deal = _deal(rows[0])
        if deal['id'] != deal_id:
            raise DealError('unavailable')
        return {'deal': deal}

    if (not isinstance(query, str) or len(query) > 150 or type(mine_only) is not bool
            or type(limit) is not int or not 1 <= limit <= 20 or type(after_id) is not int
            or not 0 <= after_id <= MAX_ID or (status != 'all' and status not in STATES)
            or company_id is not None and (type(company_id) is not int or not 1 <= company_id <= MAX_ID)):
        raise DealError('invalid_request')
    filters = {}
    if query.strip():
        filters['%title'] = query.strip()
    if mine_only:
        _, user_id = identity.parse_subject(fresh.subject)
        filters['=assignedById'] = int(user_id)
    if company_id is not None:
        filters['=companyId'] = company_id
    if status != 'all':
        filters['=stageSemanticId'] = STATES[status]
    if after_id:
        filters['>id'] = after_id
    rows = [_deal(row) for row in _request(fresh, filters)]
    last_id = after_id
    for row in rows:
        if (row['id'] <= last_id
                or mine_only and str(row.get('assignedById')) != user_id
                or company_id is not None and str(row.get('companyId')) != str(company_id)
                or status != 'all' and row.get('stageSemanticId') != STATES[status]):
            raise DealError('unavailable')
        last_id = row['id']
    return {'deals': rows[:limit], 'next_after_id': rows[limit - 1]['id'] if len(rows) > limit else None}
