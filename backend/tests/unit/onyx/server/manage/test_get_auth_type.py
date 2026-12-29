"""Unit tests for the /auth/type response."""

import asyncio
import threading
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import Response

from onyx.server.manage import get_state
from onyx.server.manage.models import AuthConfigResponse

_SECURITY_SETTINGS = SimpleNamespace(
    password_min_length=8,
    password_max_length=64,
    password_require_uppercase=False,
    password_require_lowercase=False,
    password_require_digit=False,
    password_require_special_char=False,
    password_auth_enabled=True,
)


def _auth_type(
    read_settings: Callable[[], SimpleNamespace] = lambda: _SECURITY_SETTINGS,
) -> AuthConfigResponse:
    with (
        patch.object(get_state, "get_security_settings", read_settings),
        patch.object(get_state, "user_needs_to_be_verified", return_value=False),
        patch.object(get_state, "anonymous_user_enabled", return_value=False),
        patch.object(get_state, "is_sso_only", return_value=False),
        patch.object(get_state, "_fetch_sso_provider_options", return_value=[]),
        patch.object(get_state, "MULTI_TENANT", True),
        patch.object(get_state, "OAUTH_ENABLED", False),
    ):
        return asyncio.run(get_state.get_auth_type(Response()))


@pytest.mark.parametrize("is_playground", [True, False])
def test_auth_type_reports_playground(is_playground: bool) -> None:
    with patch.object(get_state, "IS_PLAYGROUND", is_playground):
        assert _auth_type().is_playground is is_playground


@pytest.mark.parametrize(
    ("codes", "required"),
    [(frozenset(), False), (frozenset({"spring-launch"}), True)],
    ids=["no codes set", "codes set"],
)
def test_auth_type_reports_a_required_signup_code(
    codes: frozenset[str], required: bool
) -> None:
    with patch.object(get_state, "CLOUD_SIGNUP_CODES", codes):
        assert _auth_type().signup_code_required is required


def test_auth_type_reads_the_settings_off_the_event_loop() -> None:
    """A read can wait for a database connection, and only the event loop can
    give connections back."""
    threads: list[threading.Thread] = []

    def read_settings() -> SimpleNamespace:
        threads.append(threading.current_thread())
        return _SECURITY_SETTINGS

    _auth_type(read_settings)
    assert threads and threading.main_thread() not in threads
