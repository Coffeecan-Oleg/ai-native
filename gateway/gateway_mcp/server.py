from gateway_mcp.mcp_runtime import create_server
from gateway_mcp.routes.application_registry import register_registry_routes
from gateway_mcp.routes.admin_access import register_admin_access_routes
from gateway_mcp.routes.admin_audit import register_admin_audit_routes
from gateway_mcp.routes.activity_notifications import register_activity_notification_routes
from gateway_mcp.routes.admin_factory_connections import (
    register_admin_factory_connection_routes,
)
from gateway_mcp.routes.admin_integrations import register_admin_integration_routes
from gateway_mcp.routes.admin_metrics import register_admin_metrics_routes
from gateway_mcp.routes.admin_showcase import register_admin_showcase_routes
from gateway_mcp.routes.admin_telemetry import register_admin_telemetry_routes
from gateway_mcp.routes.admin_user_roles import register_admin_user_role_routes
from gateway_mcp.routes.auth import register_auth_routes
from gateway_mcp.routes.connection_diagnostics import register_connection_diagnostics_routes
from gateway_mcp.routes.in_app_help import register_in_app_help
from gateway_mcp.routes.branding import register_branding_routes
from gateway_mcp.tools.corporate_skills import register_corporate_skill_tools
from gateway_mcp.routes.credentials import register_credentials_routes
from gateway_mcp.routes.factory_git import register_factory_git_routes
from gateway_mcp.routes.file_transfers import register_file_transfer_routes
from gateway_mcp.routes.health import register_health_routes
from gateway_mcp.routes.llm_proxy import register_llm_proxy_routes
from gateway_mcp.routes.notifications import register_notification_routes
from gateway_mcp.routes.platforma_onboarding import register_platforma_onboarding_routes
from gateway_mcp.routes.platforma_requests import register_platforma_request_routes
from gateway_mcp.routes.platforma_skills import register_platforma_skill_routes
from gateway_mcp.routes.skill_lifecycle import register_skill_lifecycle_routes
from gateway_mcp.routes.skill_activity import register_skill_activity_routes
from gateway_mcp.routes.platforma_guide import register_platforma_guide_routes
from gateway_mcp.routes.telemetry import register_telemetry_routes
from gateway_mcp.services.auth import mcp_auth_settings, token_verifier
from gateway_mcp.tools.access import register_access_tools
from gateway_mcp.tools.access_requests import register_access_request_tools
from gateway_mcp.tools.approvals import register_approval_tools
from gateway_mcp.tools.company import register_company_tools
from gateway_mcp.tools.discovery import register_discovery_tools
from gateway_mcp.tools.factory import register_factory_tools
from gateway_mcp.tools.files import register_file_tools
from gateway_mcp.tools.knowledge import register_knowledge_tools
from gateway_mcp.tools.memory import register_memory_tools
from gateway_mcp.tools.notifications import register_notification_tools
from gateway_mcp.tools.privacy import register_privacy_tools
from gateway_mcp.tools.process import register_process_tools
from gateway_mcp.tools.router import register_router_tools
from gateway_mcp.tools.telemetry import register_telemetry_tools
from gateway_mcp.tools.work import register_work_tools


def create_mcp():
    server = create_server(
        name="gateway",
        token_verifier=token_verifier(),
        auth=mcp_auth_settings(),
    )
    register_branding_routes(server)
    register_corporate_skill_tools(server)
    register_health_routes(server)
    register_telemetry_routes(server)
    register_auth_routes(server)
    register_connection_diagnostics_routes(server)
    register_in_app_help(server)
    register_credentials_routes(server)
    register_file_transfer_routes(server)
    register_factory_git_routes(server)
    register_llm_proxy_routes(server)
    register_notification_routes(server)
    register_admin_audit_routes(server)
    register_activity_notification_routes(server)
    register_admin_access_routes(server)
    register_admin_user_role_routes(server)
    register_admin_showcase_routes(server)
    register_admin_integration_routes(server)
    register_admin_metrics_routes(server)
    register_admin_factory_connection_routes(server)
    register_admin_telemetry_routes(server)
    register_platforma_onboarding_routes(server)
    from gateway_mcp.services import corporate_access
    if corporate_access.drafts_enabled():
        from gateway_mcp.tools.skill_drafts import register_drafts
        register_drafts(server)
    if corporate_access.external_enabled():
        from gateway_mcp.routes.external_mcp import register_external_admin
        from gateway_mcp.tools.external_mcp import register_external_tools
        register_external_admin(server)
        register_external_tools(server)
    if not corporate_access.enabled():
        register_platforma_request_routes(server)
    register_platforma_skill_routes(server)
    register_registry_routes(server)
    register_skill_lifecycle_routes(server)
    register_skill_activity_routes(server)
    register_platforma_guide_routes(server)
    register_company_tools(server)
    register_memory_tools(server)
    register_notification_tools(server)
    register_knowledge_tools(server)
    from gateway_mcp.services.bitrix_identity import deals_enabled
    if deals_enabled():
        from gateway_mcp.tools.deals import register_deal_tools
        register_deal_tools(server)
    register_process_tools(server)
    register_privacy_tools(server)
    register_factory_tools(server)
    register_file_tools(server)
    register_work_tools(server)
    register_telemetry_tools(server)
    register_discovery_tools(server)
    register_access_tools(server)
    register_access_request_tools(server)
    register_approval_tools(server)
    register_router_tools(server)
    from gateway_mcp.services.usage_meter import register as register_meter
    from gateway_mcp.services.addon_guard import register as register_addon_guard
    register_addon_guard(server)
    register_meter(server)
    return server


mcp = create_mcp()
