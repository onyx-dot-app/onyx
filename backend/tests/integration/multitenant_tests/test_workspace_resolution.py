from uuid import uuid4

import pytest

from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client


@pytest.mark.parametrize(
    ("path", "prefix"),
    [("/me", "onyx_pat_"), ("/me", "on_"), ("/scim/v2/Users", "onyx_scim_")],
)
@pytest.mark.parametrize("workspace", ["public", "tenant_template", "deleted"])
def test_unavailable_workspace_credentials(
    path: str, prefix: str, workspace: str
) -> None:
    client.cookies.clear()
    if workspace == "deleted":
        workspace = f"tenant_{uuid4()}"
    token = f"{prefix}{workspace}.{uuid4().hex}"
    response = client.get(
        f"{API_SERVER_URL}{path}", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401


def test_unknown_address_cannot_be_identified_by_recovery_routes() -> None:
    client.cookies.clear()
    email = f"unknown_{uuid4().hex}@example.com"
    for route in ("request-verify-token", "forgot-password"):
        response = client.post(f"{API_SERVER_URL}/auth/{route}", json={"email": email})
        assert response.status_code == 202
    verify = client.post(f"{API_SERVER_URL}/auth/verify", json={"token": uuid4().hex})
    assert verify.status_code == 400
