"""Personal index member routes (F4) on a running stack: list, connect,
sign-in required, hide from chat, and stop indexing."""

import os
from typing import Any

import pytest

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import PluginInstallationPolicy
from onyx.db.models import Integration
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.personal_index import (
    create_oauth_integration,
    create_template,
    create_user_connection,
)
from tests.integration.common_utils.test_models import DATestUser

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="The personal index routes are Enterprise only (tier gate)",
)

_PREFIX = f"{API_SERVER_URL}/personal-index"
_TIMEOUT_S = 30


@pytest.fixture(autouse=True)
def _reset_first(reset: None) -> None:  # noqa: ARG001
    """Reset before the user fixtures run, so the reset never deletes the
    users that a test asked for."""


@pytest.fixture
def connector_id(admin_user: DATestUser) -> int:
    integration_id = create_oauth_integration(admin_user)
    with get_session_with_current_tenant() as db_session:
        integration = db_session.get(Integration, integration_id)
        assert integration is not None
        integration.installation_policy = PluginInstallationPolicy.AVAILABLE
        db_session.commit()
    return create_template(admin_user, integration_id)


def _templates(user: DATestUser) -> list[dict[str, Any]]:
    response = client.get(
        f"{_PREFIX}/templates", headers=user.headers, timeout=_TIMEOUT_S
    )
    response.raise_for_status()
    return response.json()


def _connect(user: DATestUser, connector_id: int) -> dict[str, Any]:
    response = client.post(
        f"{_PREFIX}/templates/{connector_id}/connect",
        json={"return_path": "/chat"},
        headers=user.headers,
        timeout=_TIMEOUT_S,
    )
    response.raise_for_status()
    return response.json()


def test_member_connect_lifecycle(basic_user: DATestUser, connector_id: int) -> None:
    (listed,) = _templates(basic_user)
    assert listed["connector_id"] == connector_id
    assert listed["state"] == "not_connected"

    # The fixture integration has no MCP server, so the sign-in that connect
    # starts without a connection is covered by test_tc_connect.py.
    create_user_connection(listed["integration_id"], basic_user)
    connected = _connect(basic_user, connector_id)
    assert connected["state"] == "connected"
    cc_pair_id = connected["cc_pair_id"]
    assert _connect(basic_user, connector_id)["cc_pair_id"] == cc_pair_id

    (listed,) = _templates(basic_user)
    assert listed["cc_pair_id"] == cc_pair_id
    assert listed["state"] in ("indexing", "connected")

    hidden = client.post(
        f"{_PREFIX}/templates/{connector_id}/hidden",
        json={"hidden": True},
        headers=basic_user.headers,
        timeout=_TIMEOUT_S,
    )
    hidden.raise_for_status()
    assert hidden.json()["hidden_from_chat"] is True

    stopped = client.delete(
        f"{_PREFIX}/templates/{connector_id}/connection",
        headers=basic_user.headers,
        timeout=_TIMEOUT_S,
    )
    assert stopped.status_code == 204
    (listed,) = _templates(basic_user)
    assert listed["state"] == "not_connected"
    assert listed["cc_pair_id"] is None


def test_closed_template_reads_as_missing(
    admin_user: DATestUser, basic_user: DATestUser, connector_id: int
) -> None:
    patched = client.patch(
        f"{API_SERVER_URL}/manage/admin/personal-index/templates/{connector_id}"
        "/connect-settings",
        json={"connect_enabled": False},
        headers=admin_user.headers,
        timeout=_TIMEOUT_S,
    )
    patched.raise_for_status()

    assert _templates(basic_user) == []
    refused = client.post(
        f"{_PREFIX}/templates/{connector_id}/connect",
        json={},
        headers=basic_user.headers,
        timeout=_TIMEOUT_S,
    )
    assert refused.status_code == 404
