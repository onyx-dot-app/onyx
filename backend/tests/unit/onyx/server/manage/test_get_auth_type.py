"""Unit tests for the /auth/type response."""

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from fastapi import Response

from onyx.server.manage import get_state
from onyx.server.manage.models import AuthConfigResponse


def _auth_type() -> AuthConfigResponse:
    with (
        patch.object(get_state, "get_security_settings", return_value=MagicMock()),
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
