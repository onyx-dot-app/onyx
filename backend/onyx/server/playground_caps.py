"""The playground's caps, with what is used, for the admin pages that show
them before they are hit: connectors on the connector pages, MCP servers and
custom APIs on the Integrations page."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from onyx.auth.permissions import (
    has_global_permission,
    require_permission,
    token_allows,
)
from onyx.connectors.web.config import SITEMAP_PAGE_LIMIT
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission, UsageType
from onyx.db.models import User
from onyx.db.usage import count_connectors, count_custom_apis, count_mcp_servers
from onyx.server.models import CapUsage, PlaygroundCaps
from onyx.server.usage_limits import playground_cap
from shared_configs.configs import IS_PLAYGROUND, PLAYGROUND_CONNECTOR_FILE_MAX_MB
from shared_configs.contextvars import get_current_tenant_id

router = APIRouter(prefix="/manage")


def _manages(request: Request, user: User, permission: Permission) -> bool:
    """The user holds ``permission`` organization-wide, and the request's
    token, when scoped, allows it."""
    return has_global_permission(user, permission) and token_allows(request, permission)


def _usage(usage_type: UsageType, tenant_id: str, used: int) -> CapUsage | None:
    limit = playground_cap(usage_type, tenant_id)
    return None if limit is None else CapUsage(used=used, limit=limit)


@router.get("/admin/playground-caps")
def get_playground_caps(
    request: Request,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PlaygroundCaps:
    """The caps of the kinds the user manages, as they apply to this tenant,
    with what is used: connector caps for an organization-wide connector
    manager, integration caps for an organization-wide action manager, each
    only when the request's token allows that permission. The counts are
    tenant-wide, so a scoped manager gets neither. A cap sales lifted is left
    out. Empty off the playground."""
    if not IS_PLAYGROUND:
        return PlaygroundCaps()
    tenant_id = get_current_tenant_id()
    caps = PlaygroundCaps()
    if _manages(request, user, Permission.MANAGE_CONNECTORS):
        caps.connectors = _usage(
            UsageType.CONNECTORS, tenant_id, count_connectors(db_session)
        )
        caps.sitemap_pages = SITEMAP_PAGE_LIMIT
        caps.connector_file_mb = PLAYGROUND_CONNECTOR_FILE_MAX_MB
    if _manages(request, user, Permission.MANAGE_ACTIONS):
        caps.mcp_servers = _usage(
            UsageType.MCP_SERVERS, tenant_id, count_mcp_servers(db_session)
        )
        caps.custom_apis = _usage(
            UsageType.CUSTOM_APIS, tenant_id, count_custom_apis(db_session)
        )
    return caps
