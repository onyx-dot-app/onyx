import socket
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx2
import pytest
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.server.query_and_chat import dev_integrations as services


@pytest.fixture(autouse=True)
def remove(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setattr(services, "has_global_permission", Mock(return_value=True))
    monkeypatch.setattr(services, "has_local_registrations", Mock(return_value=False))
    cleanup = Mock(return_value=0)
    monkeypatch.setattr(services, "remove_local_integrations", cleanup)
    return cleanup


def test_lifecycle_is_explicit_idempotent_and_private(remove: Mock) -> None:
    user = User(id=uuid4())
    other = User(id=uuid4())
    db = Mock(spec=Session)
    with patch.object(services, "can_register_local_integrations", return_value=False):
        assert not services.status(user, db).running
        try:
            live = services.change_services("launch", user, db)
            assert live.running and not live.registered
            assert len(live.providers) == 17
            assert services.change_services("launch", user, db) == live
            assert not services.change_services("teardown", other, db).running
            assert services.status(user, db) == live
            spec = next(p.url for p in live.providers if p.shape == "openapi")
            assert "/records" in httpx2.get(spec, timeout=5).json()["paths"]
        finally:
            remove.reset_mock()
            services.change_services("teardown", user, db)
            remove.assert_not_called()
        assert not services.change_services("teardown", user, db).running
        with pytest.raises(httpx2.ConnectError):
            httpx2.get(spec, timeout=5)


def test_failed_registration_releases_the_listener() -> None:
    db = Mock(spec=Session)
    user = User(id=uuid4())
    with (
        patch.object(services, "can_register_local_integrations", return_value=True),
        patch.object(
            services,
            "register_local_integrations",
            side_effect=ValueError("registration failed"),
        ),
        patch.object(services, "_stop", wraps=services._stop) as stop,
    ):
        with pytest.raises(ValueError, match="registration failed"):
            services.change_services("launch", user, db)
        assert not stop.call_args.args[0].thread.is_alive()
        assert not services.status(user, db).running


def test_database_failure_stops_provider_and_allows_cleanup_retry(remove: Mock) -> None:
    user = User(id=uuid4())
    db = Mock(spec=Session)
    with (
        patch.object(services, "can_register_local_integrations", return_value=True),
        patch.object(services, "register_local_integrations", return_value=[42]),
    ):
        live = services.change_services("launch", user, db)
        listener = services._listeners[user.id]
        address = ("127.0.0.1", listener.port)
        remove.reset_mock()
        remove.side_effect = [RuntimeError("offline"), 1]
        try:
            with pytest.raises(RuntimeError, match="offline"):
                services.change_services("teardown", user, db)
            status = services.status(user, db)
            assert not status.running and status.registered and not status.providers
            with socket.socket() as other, pytest.raises(OSError):
                other.bind(address)
            for shape in ("graphql", "openapi", "mcp_server"):
                url = next(p.url for p in live.providers if p.shape == shape)
                assert httpx2.post(url, json={}, timeout=2).status_code == 503
        finally:
            services.change_services("teardown", user, db)
        assert remove.call_count == 2
        remove.assert_called_with(db, user.id)
        assert user.id not in services._listeners
        assert not listener.thread.is_alive()
        with pytest.raises(httpx2.ConnectError):
            httpx2.get(live.providers[0].url, timeout=2)


def test_shutdown_releases_the_port_even_if_database_is_offline() -> None:
    user = User(id=uuid4())
    db = Mock(spec=Session)
    with (
        patch.object(services, "can_register_local_integrations", return_value=True),
        patch.object(services, "register_local_integrations", return_value=[42]),
        patch.object(
            services,
            "get_session_with_current_tenant",
            side_effect=RuntimeError("offline"),
        ),
    ):
        services.change_services("launch", user, db)
        listener = services._listeners[user.id]
        try:
            services._shutdown()
            assert not listener.thread.is_alive()
        finally:
            services.change_services("teardown", user, db)
