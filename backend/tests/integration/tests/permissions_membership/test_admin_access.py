"""Integration tests for FULL_ADMIN_PANEL_ACCESS permission gate.

Verifies that endpoints protected by
``require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)``
allow admin users but reject basic users, limited service accounts,
bot users, external-permission users, and anonymous (unauthenticated) client.
"""

from typing import Any

import pytest

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser
from tests.integration.tests.permissions._access_matrix import (
    NON_HOLDER_USER_KINDS,
    Endpoint,
    assert_access_case,
)

# Representative endpoints that use require_permission(Permission.FULL_ADMIN_PANEL_ACCESS).
# One per major router file to cover breadth without redundancy.
ENDPOINTS: list[Endpoint] = [
    ("GET", "/admin/spending-limits", None),
    ("GET", "/manage/users/counts", None),
    ("GET", "/manage/users/invited", None),
    ("GET", "/manage/admin/valid-domains", None),
    ("GET", "/manage/users/download", None),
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
    resp = assert_access_case(method, path, body, user_kind, expected, request)
    if user_kind == "admin":
        # These routes take no ID and no body, so an admin gets a real answer.
        assert resp.status_code < 400, resp.text


def test_basic_user_cannot_add_users_to_admin_group(
    permission_admin_user: DATestUser,
    permission_basic_user: DATestUser,
) -> None:
    """A basic user calling the MANAGE_USER_GROUPS-protected add-users
    endpoint on the Admin default group is rejected — the closest-still-alive
    replacement for the removed "basic cannot promote to GLOBAL_CURATOR"
    check from the deleted ``test_user_role_permissions.py``."""
    groups_response = client.get(
        f"{API_SERVER_URL}/manage/admin/user-group?include_default=true",
        headers=permission_admin_user.headers,
        timeout=30,
    )
    groups_response.raise_for_status()
    admin_group = next(
        (
            g
            for g in groups_response.json()
            if g.get("is_default") is True and g.get("name") == "Admin"
        ),
        None,
    )
    assert admin_group is not None, "Admin default group not found"

    resp = client.post(
        f"{API_SERVER_URL}/manage/admin/user-group/{admin_group['id']}/add-users",
        json={"user_ids": [permission_basic_user.id]},
        headers=permission_basic_user.headers,
        timeout=30,
    )
    assert resp.status_code == 403, (
        "Basic user should not be able to add users to the Admin group, "
        f"got {resp.status_code}"
    )
