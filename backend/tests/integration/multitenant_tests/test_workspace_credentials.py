from uuid import uuid4

import pytest

from ee.onyx.db.user_tenant_mapping import get_tenant_id_for_email
from ee.onyx.server.license.models import CustomerTier
from ee.onyx.server.tenants.tier_management import update_tenant_tier
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.api_key import APIKeyManager
from tests.integration.common_utils.managers.pat import PATManager
from tests.integration.common_utils.managers.scim_client import ScimClient
from tests.integration.common_utils.managers.scim_token import ScimTokenManager
from tests.integration.common_utils.managers.user import UserManager


@pytest.mark.usefixtures("reset_multitenant")
def test_invalid_credentials_do_not_disclose_workspace_existence() -> None:
    user = UserManager.create(email=f"credentials_{uuid4().hex}@example.com")
    live = get_tenant_id_for_email(user.email)
    missing = f"tenant_{uuid4()}"
    client.cookies.clear()
    for prefix in ("onyx_pat_", "on_", "onyx_scim_"):
        for path in ("/auth/type", "/me"):
            responses = [
                client.get(
                    f"{API_SERVER_URL}{path}",
                    headers={
                        "Authorization": f"Bearer {prefix}{workspace}.{uuid4().hex}"
                    },
                )
                for workspace in (live, missing)
            ]
            assert [response.status_code for response in responses] == [401, 401]
            assert responses[0].json() == responses[1].json()


@pytest.mark.usefixtures("reset_multitenant")
def test_workspace_credentials_without_a_session() -> None:
    admin = UserManager.create(email=f"admin_{uuid4().hex}@example.com")
    update_tenant_tier(get_tenant_id_for_email(admin.email), CustomerTier.ENTERPRISE)
    pat = PATManager.create("workspace", None, admin).token
    scim = ScimTokenManager.create("workspace", admin).raw_token
    key = APIKeyManager.create(admin)
    assert pat and scim and key.api_key
    client.cookies.clear()
    assert PATManager.authenticate(pat).json()["email"] == admin.email
    assert ScimClient.get("/Users", scim).status_code == 200
    for value in (key.api_key, f"Bearer {key.api_key}"):
        response = client.get(f"{API_SERVER_URL}/me", headers={"Authorization": value})
        assert response.status_code == 200
        assert response.json()["id"] == str(key.user_id)


@pytest.mark.usefixtures("reset_multitenant")
def test_scim_rejects_invalid_and_revoked_credentials_identically() -> None:
    admin = UserManager.create(email=f"scim_{uuid4().hex}@example.com")
    live = get_tenant_id_for_email(admin.email)
    update_tenant_tier(live, CustomerTier.ENTERPRISE)
    revoked = ScimTokenManager.create("first", admin).raw_token
    assert revoked
    ScimTokenManager.create("replacement", admin)
    client.cookies.clear()

    for path in ("/Users", "/Groups"):
        responses = [
            ScimClient.get(path, token)
            for token in (
                revoked,
                f"onyx_scim_{live}.{uuid4().hex}",
                f"onyx_scim_tenant_{uuid4()}.{uuid4().hex}",
                f"onyx_scim_public.{uuid4().hex}",
            )
        ]
        for response in responses:
            assert response.status_code == 401
            assert response.headers["content-type"] == "application/scim+json"
            body = response.json()
            assert body["schemas"] == ["urn:ietf:params:scim:api:messages:2.0:Error"]
            assert body["status"] == "401"
            assert body["detail"]
            assert body == responses[0].json()


@pytest.mark.parametrize(
    "path", ["/ServiceProviderConfig", "/ResourceTypes", "/Schemas"]
)
def test_scim_discovery_needs_no_workspace(path: str) -> None:
    client.cookies.clear()
    response = ScimClient.get(path, f"onyx_scim_tenant_{uuid4()}.{uuid4().hex}")
    assert response.status_code == 200
    assert response.json()["schemas"]
