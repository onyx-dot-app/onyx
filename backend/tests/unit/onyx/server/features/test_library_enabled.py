"""LIBRARY_ENABLED: with the Library off, every `/library` route answers as a
route that does not exist."""

import re

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from onyx.configs import app_configs
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.server.features.library.api import require_library_enabled, router
from onyx.server.settings.models import Settings, UserSettings

_ID = "0b8f1c2e-5d4a-4c1b-9a7e-3f2d1c0b9a8e"


def _calls() -> list[tuple[str, str]]:
    return [
        (method, re.sub(r"\{[^}]+\}", _ID, route.path))
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods
    ]


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(router)
    return TestClient(app)


@pytest.mark.parametrize(("method", "path"), _calls())
def test_every_library_route_is_not_found_with_the_library_off(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, method: str, path: str
) -> None:
    """The gate runs before the user check and the body check, so the
    answer is the same for every caller and every request."""
    monkeypatch.setattr(app_configs, "LIBRARY_ENABLED", False)
    response = client.request(method, path)
    assert response.status_code == 404, response.text


def test_the_save_route_is_gated() -> None:
    assert ("POST", f"/library/files/{_ID}/save") in _calls()


def test_the_gate_lets_every_route_through_with_the_library_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_configs, "LIBRARY_ENABLED", True)
    require_library_enabled()


def test_the_settings_flag_is_not_a_stored_setting() -> None:
    """The web reads the flag from the user's settings; an admin cannot
    store it."""
    assert "library_enabled" in UserSettings.model_fields
    assert "library_enabled" not in Settings.model_fields
