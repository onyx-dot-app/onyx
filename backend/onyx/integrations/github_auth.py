from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.integration import list_integrations_by_ids
from onyx.db.integration_access import load_user_integration_states
from onyx.db.users import fetch_user_by_id
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connections import ConnectionProblem, mcp_catalog_entries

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
    entries = mcp_catalog_entries(
        [
            state.integration_id
            for state in load_user_integration_states([user_id], db_session)
        ],
        db_session,
    )
    github_ids = [
        integration_id
        for integration_id, entry in entries.items()
        if entry is not None and entry.key == _GITHUB_CATALOG_KEY
    ]
    for integration in list_integrations_by_ids(github_ids, db_session):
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
