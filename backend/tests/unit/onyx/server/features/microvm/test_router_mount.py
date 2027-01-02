"""Node routes require Firecracker. The admin status route is always available."""

import importlib

import pytest
from fastapi.routing import APIRoute


@pytest.mark.parametrize("firecracker_enabled", [True, False])
def test_sandbox_routes(
    firecracker_enabled: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    onyx_main = importlib.import_module("onyx.main")
    monkeypatch.setattr(onyx_main, "SANDBOX_FIRECRACKER_ENABLED", firecracker_enabled)
    monkeypatch.setattr(onyx_main, "APP_API_PREFIX", "")
    routes = {
        (method, route.path)
        for route in onyx_main.get_application().routes
        if isinstance(route, APIRoute)
        for method in route.methods
    }

    assert ("GET", "/admin/sandbox/status") in routes
    node_routes = {
        ("PUT", "/microvm/node/signing-key"),
        ("POST", "/microvm/node/state"),
        ("POST", "/microvm/node/deregister"),
    }
    if firecracker_enabled:
        assert node_routes <= routes
    else:
        assert node_routes.isdisjoint(routes)
