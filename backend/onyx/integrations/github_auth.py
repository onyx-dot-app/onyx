from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.integration import list_mcp_app_integrations
from onyx.db.integration_access import user_can_use_integration
from onyx.db.users import fetch_user_by_id
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connections import ConnectionProblem

# The app of the catalog (``mcp_app_catalog.json``) whose sign-in reads
# private GitHub repositories.
_GITHUB_MCP_APP = "github"


def github_authorization_for(user_id: UUID, db_session: Session) -> str | None:
    """The Authorization header of the user's connection to the GitHub app of
    the catalog, or None when the user has no access to it or no connection
    that works."""
    integration = next(
        (
            integration
            for integration in list_mcp_app_integrations(db_session)
            if integration.mcp_app == _GITHUB_MCP_APP
        ),
        None,
    )
    user = fetch_user_by_id(db_session, user_id)
    if (
        integration is None
        or user is None
        or not user_can_use_integration(db_session, integration.id, user.id)
    ):
        return None
    credentials = resolve_call_credentials(integration, user, db_session)
    if isinstance(credentials, ConnectionProblem):
        return None
    return next(
        (
            value
            for name, value in credentials.headers.items()
            if name.lower() == "authorization"
        ),
        None,
    )
