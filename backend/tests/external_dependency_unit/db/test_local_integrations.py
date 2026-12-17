from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs.constants import ANONYMOUS_USER_UUID, NO_AUTH_PLACEHOLDER_USER_UUID
from onyx.db.enums import Permission
from onyx.db.integration import list_integration_actions
from onyx.db.models import Integration, User
from onyx.db.seeding import local_integrations as local
from onyx.db.seeding.local_providers import PROVIDERS, build_provider_app
from onyx.integrations.service import list_member_integrations
from onyx.server.features.integrations.models import MemberIntegrationState
from onyx.server.security.models import SSRFProtectionLevel
from tests.external_dependency_unit.mcp_test_servers import serve_asgi
from tests.external_dependency_unit.permission_grants import grant_through_group


@pytest.fixture
def db(db_session: Session) -> Generator[Session]:
    # Keep commits inside the test transaction. Only these test clients may use loopback.
    settings = MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED)
    with (
        Session(
            db_session.connection(),
            join_transaction_mode="create_savepoint",
        ) as session,
        patch.object(local, "LOCAL_SEEDING", True),
        patch.object(local, "get_security_settings", return_value=settings),
        patch(
            "onyx.server.features.mcp.ssrf.get_security_settings", return_value=settings
        ),
        patch(
            "onyx.tools.tool_implementations.http_request.get_security_settings",
            return_value=settings,
        ),
    ):
        yield session


@pytest.fixture
def owner(db: Session) -> User:
    user = db.get_one(User, UUID(NO_AUTH_PLACEHOLDER_USER_UUID))
    grant_through_group(db, user, [Permission.CREATE_INTEGRATIONS])
    return user


def test_private_providers_and_teardown(db: Session, owner: User) -> None:
    other = db.get_one(User, UUID(ANONYMOUS_USER_UUID))
    with serve_asgi(build_provider_app()) as base:
        port = int(base.rsplit(":", 1)[1])
        ids = local.register_local_integrations(db, owner, port)
        assert len(set(ids)) == len(PROVIDERS) == 17
        views = {view.id: view for view in list_member_integrations(owner, db)}
        for key, provider in zip(ids, PROVIDERS, strict=True):
            assert views[key].name == provider.name
            assert views[key].shape.value == provider.shape
            assert views[key].access.state == MemberIntegrationState.CONNECTED
            assert list_integration_actions(key, db)
        assert set(ids).isdisjoint(
            view.id for view in list_member_integrations(other, db)
        )
        assert local.remove_local_integrations(db, other, port, ids) == 0
        assert local.remove_local_integrations(db, owner, port + 1, ids) == 0
        db.get_one(Integration, ids[0]).name = "My integration"
        assert local.remove_local_integrations(db, owner, port, ids) == len(ids) - 1
        assert local.remove_local_integrations(db, owner, port, ids) == 0
        assert list(
            db.scalars(select(Integration.id).where(Integration.id.in_(ids)))
        ) == [ids[0]]


def test_blocked_loopback_never_starts_discovery(db: Session, owner: User) -> None:
    with patch.object(
        local,
        "get_security_settings",
        return_value=MagicMock(ssrf_protection_level=SSRFProtectionLevel.VALIDATE_ALL),
    ):
        assert not local.can_register_local_integrations()
        with pytest.raises(ValueError, match="loopback"):
            local.register_local_integrations(db, owner, 1234)


def test_failed_discovery_rolls_back_all_providers(db: Session, owner: User) -> None:
    query = select(Integration.id).where(Integration.owner_user_id == owner.id)
    original = set(db.scalars(query))
    with serve_asgi(build_provider_app()) as base:
        port = int(base.rsplit(":", 1)[1])
        with patch.object(
            local,
            "_config",
            side_effect=[local._config(base, 0), RuntimeError("unavailable")],
        ):
            with pytest.raises(RuntimeError, match="unavailable"):
                local.register_local_integrations(db, owner, port)
    assert set(db.scalars(query)) == original
