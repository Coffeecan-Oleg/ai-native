import os
from typing import Any

try:
    from mcp.server import MCPServer
    from mcp.server.caching import CacheHint

    MCP_SDK_V2 = True
except ImportError:
    from mcp.server.fastmcp import FastMCP as MCPServer

    CacheHint = None
    MCP_SDK_V2 = False


def _frame_app(app):
    from gateway_mcp.services.activity_delivery import ActivityLifespan, configured
    from gateway_mcp.services.bitrix_embed import BitrixFrameMiddleware, enabled
    from gateway_mcp.services import registry_notices
    if configured():
        app = ActivityLifespan(app)
    if registry_notices.enabled():
        app = ActivityLifespan(app, enabled=registry_notices.enabled, start=registry_notices.start)
    return BitrixFrameMiddleware(app) if enabled() else app


class BrowserMCPServer(MCPServer):
    def streamable_http_app(self,*args,**kwargs):
        app = _frame_app(super().streamable_http_app(*args,**kwargs))
        policy = os.getenv("GATEWAY_COMPANY_MCP_POLICY_FILE")
        if not policy:
            return app
        from gateway_mcp.config import public_url
        from gateway_mcp.services import auth, corporate_access
        from gateway_mcp.services.company_connector import CompanyConnector, PATH
        if not auth.auth_enabled() or not corporate_access.enabled() or _mcp_path().rstrip("/") == PATH:
            raise RuntimeError("Company MCP requires a separate route and protected Bitrix24 Gateway")
        return CompanyConnector(app, policy, public_url())

    def sse_app(self,*args,**kwargs):
        return _frame_app(super().sse_app(*args,**kwargs))


def create_server(*, name: str, token_verifier: Any, auth: Any) -> Any:
    """Create an MCP server with the constructor expected by the installed SDK."""
    from gateway_mcp.services.bitrix_embed import enabled as frame_enabled
    from gateway_mcp.services.bitrix_identity import enabled as corporate_login
    if MCP_SDK_V2 and frame_enabled():
        raise RuntimeError('Bitrix embedded HTTP adapter requires verification before an SDK v2 upgrade')
    common = {
        "token_verifier": token_verifier,
        "auth": auth,
    }
    if corporate_login():
        common["instructions"] = (
            "При вопросах о компании проверь свои разрешения через gateway_access_profile. "
            "Если доступно чтение общих знаний, найди паспорт через gateway_knowledge_search. "
            "Передай идентификатор общего пространства из описания этого инструмента. "
            "Прочитай найденный документ через gateway_knowledge_document_get и укажи источник ответа. "
            "Если документ недоступен или в нём нет нужных сведений, сообщи об этом. "
            "На вопрос о доступных навыках вызови gateway_corporate_skill_list один раз с view=\"employee\" без query. "
            "По полученным названиям объясни простыми словами, с какими задачами можно обратиться. "
            "Приведи примеры запросов и перечисли все названия, если сотрудник просит полный список. "
            "Обещай внешнее действие только после проверки возможности его выполнить."
        )
        from gateway_mcp.services.corporate_access import drafts_enabled
        if drafts_enabled():
            common["instructions"] += (
                " Для создания навыка проверь наличие gateway_skill_draft_check. "
                "До передачи убери секреты. Покажи результат проверки, уточни согласие автора на сохранение "
                "и на отправку владельцу. Не называй отправку публикацией. "
                "Если инструментов нет, предложи личное подключение с доступом к черновикам "
                "или раздел «Каталог навыков» → «Загрузить навык»."
            )
    if MCP_SDK_V2:
        return BrowserMCPServer(
            name,
            version=os.getenv("GATEWAY_SERVER_VERSION", "0.1.0"),
            cache_hints=_cache_hints(),
            **common,
        )
    return BrowserMCPServer(
        name,
        host=_host(),
        port=_port(),
        streamable_http_path=_mcp_path(),
        **common,
    )


def run_server(server: Any, *, transport: str) -> None:
    """Run one MCP server while preserving compatibility with SDK v1."""
    if not MCP_SDK_V2 or transport == "stdio":
        server.run(transport=transport)
        return

    kwargs: dict[str, Any] = {
        "host": _host(),
        "port": _port(),
    }
    if transport == "streamable-http":
        kwargs.update(
            {
                "streamable_http_path": _mcp_path(),
                "stateless_http": _bool_env("GATEWAY_STATELESS_LEGACY_HTTP", True),
                "max_request_body_size": int(
                    os.getenv("GATEWAY_MAX_REQUEST_BODY_BYTES", "4194304")
                ),
            }
        )
    server.run(transport=transport, **kwargs)


def _host() -> str:
    return os.getenv("GATEWAY_HOST", "127.0.0.1")


def _port() -> int:
    return int(os.getenv("GATEWAY_PORT", "8000"))


def _mcp_path() -> str:
    return os.getenv("GATEWAY_MCP_PATH", "/mcp")


def _bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().casefold() in {"1", "true", "yes", "on"}


def _cache_hints() -> dict[str, Any]:
    ttl_ms = int(os.getenv("GATEWAY_MCP_CATALOG_TTL_MS", "300000"))
    return {
        "server/discover": CacheHint(ttl_ms=ttl_ms, scope="private"),
        "tools/list": CacheHint(ttl_ms=ttl_ms, scope="private"),
        "resources/list": CacheHint(ttl_ms=ttl_ms, scope="private"),
        "resources/templates/list": CacheHint(ttl_ms=ttl_ms, scope="private"),
        "resources/read": CacheHint(ttl_ms=60000, scope="private"),
    }
