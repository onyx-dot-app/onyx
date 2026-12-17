from unittest.mock import Mock, patch
from uuid import uuid4

import httpx2
import pytest
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.server.query_and_chat import dev_integrations as services


def test_lifecycle_is_explicit_idempotent_and_private() -> None:
    user = User(id=uuid4())
    other = User(id=uuid4())
    db = Mock(spec=Session)
    with patch.object(services, "can_register_local_integrations", return_value=False):
        assert not services.status(user).running
        try:
            live = services.change_services("launch", user, db)
            assert live.running and not live.registered
            assert len(live.providers) == 17
            assert services.change_services("launch", user, db) == live
            assert not services.change_services("teardown", other, db).running
            assert services.status(user) == live
            spec = next(p.url for p in live.providers if p.shape == "openapi")
            assert "/records" in httpx2.get(spec, timeout=5).json()["paths"]
        finally:
            services.change_services("teardown", user, db)
        assert not services.change_services("teardown", user, db).running
        with pytest.raises(httpx2.ConnectError):
            httpx2.get(spec, timeout=5)


def test_failed_registration_releases_the_listener() -> None:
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
            services.change_services("launch", user, Mock(spec=Session))
        assert not stop.call_args.args[0].thread.is_alive()
        assert not services.status(user).running


def test_database_failure_stops_provider_and_retains_cleanup_ids() -> None:
    user = User(id=uuid4())
    db = Mock(spec=Session)
    with (
        patch.object(services, "can_register_local_integrations", return_value=True),
        patch.object(services, "register_local_integrations", return_value=[42]),
        patch.object(services, "fetch_user_by_id", return_value=user),
        patch.object(
            services,
            "remove_local_integrations",
            side_effect=[RuntimeError("offline"), 1],
        ) as remove,
    ):
        services.change_services("launch", user, db)
        try:
            with pytest.raises(RuntimeError, match="offline"):
                services.change_services("teardown", user, db)
            assert not services.status(user).running
        finally:
            services.change_services("teardown", user, db)
        assert remove.call_count == 2
        assert remove.call_args.args[-1] == [42]
        assert user.id not in services._listeners
