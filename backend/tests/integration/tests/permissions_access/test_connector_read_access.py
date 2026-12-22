"""Integration tests for the READ_CONNECTORS gate on connector read endpoints.

``GET /manage/connector`` (list) and ``GET /manage/connector/{id}`` (by-id) return
full ``ConnectorSnapshot``s including ``connector_specific_config`` and
``credential_ids``. They must be restricted to global READ_CONNECTORS holders
(pentest M8 / ENG-4249); basic users, limited service accounts, bot users,
external-permission users, and anonymous clients must be denied. Group managers are
denied too: a ``Connector`` row has no group on it, so these routes cannot filter per
user. That case is covered in ``test_group_manager_resources.py``.
"""

from typing import Any

import pytest

from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.permissions._access_matrix import (
    NON_HOLDER_USER_KINDS,
    Endpoint,
    assert_access_case,
)

# The by-id path targets an id that does not exist on purpose: the gate runs
# before the handler, so a denied caller gets 403 and an admin gets 404.
ENDPOINTS: list[Endpoint] = [
    ("GET", "/manage/connector", None),
    ("GET", "/manage/connector/1", None),
]


@pytest.mark.parametrize("user_kind,expected", NON_HOLDER_USER_KINDS)
@pytest.mark.parametrize("method,path,body", ENDPOINTS)
def test_access_matrix(
    user_kind: str,
    expected: str,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    request: pytest.FixtureRequest,
    permission_admin_user: DATestUser,  # noqa: ARG001 -- ensures module_reset ran
) -> None:
    assert_access_case(method, path, body, user_kind, expected, request)
