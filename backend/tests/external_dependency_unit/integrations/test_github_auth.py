"""The GitHub connection that reads a private marketplace: the first GitHub
integration from the catalog that the user has access to and a working
connection for."""

from sqlalchemy.orm import Session

from onyx.db.enums import IntegrationAuthMethod, IntegrationAuthMode
from onyx.db.integration_connection import upsert_connection__no_commit
from onyx.db.models import Integration
from onyx.integrations.github_auth import github_authorization_for
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    make_mcp_integration,
)


def _github_integration(
    db_session: Session, auth_mode: IntegrationAuthMode
) -> Integration:
    integration, _ = make_mcp_integration(
        db_session,
        server_url="https://api.githubcopilot.com/mcp/",
        auth_mode=auth_mode,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {api_key}"},
    )
    return integration


def test_uses_the_first_accessible_github_app_with_a_working_connection(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    user = make_test_user("github_auth_member")
    other = make_test_user("github_auth_other")
    not_given = _github_integration(db_session, IntegrationAuthMode.SHARED)
    give_access(db_session, [not_given], for_everyone=False, owner_user_id=other.id)
    upsert_connection__no_commit(
        db_session,
        integration_id=not_given.id,
        user_id=None,
        secret={"fields": {"api_key": "org-token"}},
        expires_at=None,
        granted_scopes=None,
    )
    # A connected integration of another catalog entry gives no GitHub token.
    linear, _ = make_mcp_integration(
        db_session,
        server_url="https://mcp.linear.app/mcp",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {api_key}"},
    )
    give_access(db_session, [linear])
    upsert_connection__no_commit(
        db_session,
        integration_id=linear.id,
        user_id=user.id,
        secret={"fields": {"api_key": "linear-token"}},
        expires_at=None,
        granted_scopes=None,
    )
    not_connected = _github_integration(db_session, IntegrationAuthMode.INDIVIDUAL)
    connected = _github_integration(db_session, IntegrationAuthMode.INDIVIDUAL)
    give_access(db_session, [not_connected, connected])
    upsert_connection__no_commit(
        db_session,
        integration_id=connected.id,
        user_id=user.id,
        secret={"fields": {"api_key": "user-token"}},
        expires_at=None,
        granted_scopes=None,
    )
    db_session.commit()

    assert github_authorization_for(user.id, db_session) == "Bearer user-token"


def test_a_github_app_without_access_gives_no_credential(
    db_session: Session,
    make_test_user: MakeTestUser,
) -> None:
    user = make_test_user("github_auth_no_access")
    owner = make_test_user("github_auth_owner")
    shared = _github_integration(db_session, IntegrationAuthMode.SHARED)
    give_access(db_session, [shared], for_everyone=False, owner_user_id=owner.id)
    upsert_connection__no_commit(
        db_session,
        integration_id=shared.id,
        user_id=None,
        secret={"fields": {"api_key": "org-token"}},
        expires_at=None,
        granted_scopes=None,
    )
    db_session.commit()

    assert github_authorization_for(user.id, db_session) is None
    assert github_authorization_for(owner.id, db_session) == "Bearer org-token"
