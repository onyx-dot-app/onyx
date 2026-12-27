from collections.abc import Generator
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.enums import Permission
from onyx.db.integration import (
    get_openapi_tool_for_integration,
    list_integration_actions,
    list_mcp_servers,
)
from onyx.db.models import (
    ApiApp,
    Integration,
    Persona__Integration,
    ScheduledTask,
    ScheduledTask__Integration,
    User,
)
from onyx.db.seeding import environment
from onyx.db.seeding import local_integrations as local
from onyx.db.seeding.local_providers import PROVIDERS, build_provider_app
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.service import (
    list_member_integrations,
    refresh_actions__no_commit,
    update_integration__no_commit,
)
from onyx.server.features.integrations.models import (
    IntegrationUpdate,
    MemberIntegrationState,
)
from onyx.server.query_and_chat import dev_integrations as services
from onyx.server.security.models import SSRFProtectionLevel
from tests.external_dependency_unit.conftest import create_test_user
from tests.external_dependency_unit.mcp_test_servers import serve_asgi
from tests.external_dependency_unit.permission_grants import (
    grant_only,
    grant_through_group,
)


@pytest.fixture
def db(db_session: Session) -> Generator[Session]:
    # Keep commits inside the test transaction. Only these test clients may use loopback.
    settings = MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED)
    with (
        Session(
            db_session.connection(),
            join_transaction_mode="create_savepoint",
        ) as session,
        patch.object(environment, "LOCAL_SEEDING", True),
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
    user = create_test_user(db, "local-provider", assign_default_group=False)
    grant_through_group(db, user, [Permission.CREATE_INTEGRATIONS])
    return user


def test_private_providers_and_teardown(db: Session, owner: User) -> None:
    other = create_test_user(db, "other-provider", assign_default_group=False)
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
        assert local.remove_local_integrations(db, other.id) == 0
        db.get_one(Integration, ids[0]).name = "My integration"
        assert local.remove_local_integrations(db, owner.id) == len(ids) - 1
        assert local.remove_local_integrations(db, owner.id) == 0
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


def test_teardown_preserves_edits_and_durable_links(db: Session, owner: User) -> None:
    with serve_asgi(build_provider_app()) as base:
        port = int(base.rsplit(":", 1)[1])
        ids = local.register_local_integrations(db, owner, port)
        update_integration__no_commit(
            owner,
            ids[0],
            IntegrationUpdate(description="My description"),
            db,
            own_private=True,
        )
        task = ScheduledTask(
            user_id=owner.id,
            name="Review",
            prompt="Preview",
            rrule="RRULE:FREQ=DAILY",
            editor_mode="daily",
        )
        db.add(task)
        db.flush()
        db.add(
            ScheduledTask__Integration(scheduled_task_id=task.id, integration_id=ids[1])
        )
        db.add(
            Persona__Integration(persona_id=DEFAULT_PERSONA_ID, integration_id=ids[2])
        )
        task_id = task.id
        db.commit()
        assert local.remove_local_integrations(db, owner.id) == len(ids) - 3
        assert db.get_one(Integration, ids[0]).description == "My description"
        assert db.get(ScheduledTask__Integration, (task_id, ids[1])) is not None
        assert db.get(Persona__Integration, (DEFAULT_PERSONA_ID, ids[2])) is not None


def test_teardown_retries_after_worker_loss(db: Session, owner: User) -> None:
    with serve_asgi(build_provider_app()) as base:
        ids = local.register_local_integrations(db, owner, int(base.rsplit(":", 1)[1]))
    query = select(Integration.id).where(Integration.id.in_(ids))
    assert owner.id not in services._listeners
    pending = services.status(owner, db)
    assert pending.registered and not pending.running and not pending.providers
    with patch.object(
        local,
        "delete_integration__no_commit",
        side_effect=RuntimeError("offline"),
    ):
        with pytest.raises(RuntimeError, match="offline"):
            services.change_services("teardown", owner, db)
    assert set(db.scalars(query)) == set(ids)
    assert services.status(owner, db) == pending
    assert not services.change_services("teardown", owner, db).registered
    assert not list(db.scalars(query))


def test_teardown_removes_refreshed_servers(db: Session, owner: User) -> None:
    with serve_asgi(build_provider_app()) as base:
        ids = local.register_local_integrations(db, owner, int(base.rsplit(":", 1)[1]))
        integration = db.get_one(Integration, ids[0])
        server = list_mcp_servers(integration.id, db)[0]
        refresh_actions__no_commit(owner, integration, db)
        db.commit()
        assert server.last_refreshed_at is not None
        # PostgreSQL now() is fixed across the test transaction's savepoints.
        server.last_refreshed_at += timedelta(minutes=5)
        server.updated_at += timedelta(minutes=5)
        integration.updated_at += timedelta(minutes=5)
        db.commit()
        assert local.remove_local_integrations(db, owner.id) == len(ids)


def test_cleanup_after_permission_revocation(db: Session, owner: User) -> None:
    with serve_asgi(build_provider_app()) as base:
        ids = local.register_local_integrations(db, owner, int(base.rsplit(":", 1)[1]))
    grant_only(db, owner, [Permission.BASIC_ACCESS])
    db.commit()
    with patch("onyx.auth.permissions.global_version.is_ee_version", return_value=True):
        assert services.status(owner, db).registered
        with pytest.raises(OnyxError) as denied:
            services.change_services("launch", owner, db)
        assert denied.value.status_code == 403
        result = services.change_services("teardown", owner, db)
        assert not result.registered and not result.running
        with pytest.raises(OnyxError) as hidden:
            services.status(owner, db)
        assert hidden.value.status_code == 403
        assert not list(
            db.scalars(select(Integration.id).where(Integration.id.in_(ids)))
        )


def test_retained_registrations_cannot_call_a_reused_port(
    db: Session, owner: User
) -> None:
    with serve_asgi(build_provider_app()) as base:
        ids = local.register_local_integrations(db, owner, int(base.rsplit(":", 1)[1]))
    retained = [
        ids[next(i for i, item in enumerate(PROVIDERS) if item.shape == shape)]
        for shape in ("mcp_server", "openapi", "graphql")
    ]
    for key in retained:
        db.get_one(Integration, key).description = "Edited"
    db.commit()
    assert local.remove_local_integrations(db, owner.id) == len(ids) - len(retained)
    for key in retained:
        row = db.get_one(Integration, key)
        assert row.description == "Edited"
        assert not any(action.available for action in list_integration_actions(key, db))
        for server in list_mcp_servers(key, db):
            assert not server.enabled
            assert base not in server.server_url
        if row.api_app_id:
            app = db.get_one(ApiApp, row.api_app_id)
            assert base not in app.base_url
            assert base not in (app.openapi_document or "")
        if row.tool_id:
            tool = get_openapi_tool_for_integration(key, db)
            assert tool is not None and base not in str(tool.openapi_schema)


def test_teardown_preserves_replacement_endpoints(db: Session, owner: User) -> None:
    with serve_asgi(build_provider_app()) as base:
        ids = local.register_local_integrations(db, owner, int(base.rsplit(":", 1)[1]))
    mcp_id = ids[0]
    graphql_id = ids[
        next(i for i, provider in enumerate(PROVIDERS) if provider.shape == "graphql")
    ]
    server = list_mcp_servers(mcp_id, db)[0]
    app_id = db.get_one(Integration, graphql_id).api_app_id
    assert app_id is not None
    app = db.get_one(ApiApp, app_id)
    server.server_url = "https://replacement.example.invalid/mcp"
    app.base_url = "https://replacement.example.invalid/graphql"
    db.commit()
    assert local.remove_local_integrations(db, owner.id) == len(ids) - 2
    assert (
        server.enabled
        and server.server_url == "https://replacement.example.invalid/mcp"
    )
    assert app.base_url == "https://replacement.example.invalid/graphql"
    for key in (mcp_id, graphql_id):
        assert any(action.available for action in list_integration_actions(key, db))
