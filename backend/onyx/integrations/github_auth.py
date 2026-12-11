from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.integration import list_catalog_integrations
from onyx.db.users import fetch_user_by_id
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connections import ConnectionProblem

# The catalog entry (``integration_catalog.json``) whose sign-in reads
# private GitHub repositories.
_GITHUB_CATALOG_KEY = "github"


def github_authorization_for(user_id: UUID, db_session: Session) -> str | None:
    """The Authorization header of the user's first working connection to a
    GitHub integration from the catalog that the user has access to, or None
    when the user has none."""
    user = fetch_user_by_id(db_session, user_id)
    if user is None:
        return None
    for integration in list_catalog_integrations(
        db_session, _GITHUB_CATALOG_KEY, accessible_to=user_id
    ):
        credentials = resolve_call_credentials(integration, user, db_session)
        if isinstance(credentials, ConnectionProblem):
            continue
        authorization = next(
            (
                value
                for name, value in credentials.headers.items()
                if name.lower() == "authorization"
            ),
            None,
        )
        if authorization is not None:
            return authorization
    return None
