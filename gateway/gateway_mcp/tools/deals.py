"""Two personal CRM reads; no generic CRM method, fields, credentials or subject inputs."""
import json
from asyncio import to_thread
from typing import Annotated, Literal

from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from gateway_mcp.services import bitrix_deals, corporate_access, external_limits
from gateway_mcp.tools.runtime import ToolRun

MESSAGES = {
    'not_found': 'Сделка не найдена или у вас нет доступа к ней.',
    'crm_access_denied': 'У вашей учётной записи нет доступа к этому списку сделок.',
    'reconnect_required': 'Откройте Платформу в Битрикс24 под своей учётной записью, затем повторите запрос.',
    'invalid_request': 'Проверьте номер сделки, фильтры и размер страницы.',
    'temporarily_unavailable': 'Битрикс24 временно ограничил запросы. Повторите позже.',
    'unavailable': 'Не удалось прочитать данные Битрикс24. Повторите позже.',
    'deal_access_denied': 'У этого подключения нет права читать сделки.'
}


def _result(data, *, failed=False):
    return CallToolResult(content=[TextContent(type='text', text=json.dumps(data, ensure_ascii=False))],
                          isError=failed)


async def _call(name, **filters):
    run = ToolRun.start(tool=name, system='bitrix24-crm', scope=corporate_access.DEAL_SCOPE, arguments={})
    try:
        actor = run.require_scope()
        data = await to_thread(bitrix_deals.read, actor, name, **filters)
    except PermissionError:
        code = 'deal_access_denied'
        run.denied(PermissionError(code))
    except external_limits.LimitError as exc:
        run.error(exc)
        return _result(exc.response(), failed=True)
    except bitrix_deals.DealError as exc:
        code = str(exc)
        denied = code in {'crm_access_denied', 'not_found'}
        run.finish(status='denied' if denied else 'error', decision='deny' if denied else 'allow', error=code)
    else:
        run.finish()
        return _result({'ok': True, **data})
    return _result({'ok': False, 'error': code, 'message': MESSAGES[code]}, failed=True)


def register_deal_tools(mcp):
    @mcp.tool(annotations=ToolAnnotations(title='Найти сделки в Битрикс24', readOnlyHint=True))
    async def gateway_deal_search(query: Annotated[str, Field(max_length=150)] = '', mine_only: bool = False,
                                  company_id: Annotated[int, Field(gt=0, le=bitrix_deals.MAX_ID)] | None = None,
                                  status: Literal['all', 'open', 'won', 'lost'] = 'all',
                                  after_id: Annotated[int, Field(ge=0, le=bitrix_deals.MAX_ID)] = 0,
                                  limit: Annotated[int, Field(ge=1, le=20)] = 10) -> CallToolResult:
        """Найдите сделки по части названия или ID компании. Для «где я ответственный» задайте mine_only. Статусы open/won/lost означают в работе/выиграна/проиграна. Для продолжения передайте next_after_id как after_id. Показывайте названия и ссылки."""
        return await _call('gateway_deal_search', query=query, mine_only=mine_only, company_id=company_id, status=status,
                           after_id=after_id, limit=limit)

    @mcp.tool(annotations=ToolAnnotations(title='Прочитать сделку Битрикс24', readOnlyHint=True))
    async def gateway_deal_get(deal_id: Annotated[int, Field(gt=0, le=bitrix_deals.MAX_ID)]) -> CallToolResult:
        """Прочитайте доступную сотруднику сделку по номеру. Покажите название, сумму с валютой и ссылку на карточку, если сведения есть."""
        return await _call('gateway_deal_get', deal_id=deal_id)
