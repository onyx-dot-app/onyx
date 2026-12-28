from datetime import datetime, timedelta, timezone

import httpx
import jwt

from onyx.configs.app_configs import DATA_PLANE_SECRET, EXPECTED_API_KEY, JWT_ALGORITHM
from onyx.db.enums import UsageType
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client


def _control_plane_headers() -> dict[str, str]:
    """The headers the control plane signs its calls to the data plane with."""
    token = jwt.encode(
        {
            "iss": "control_plane",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            "iat": datetime.now(timezone.utc),
            "scope": "tenant:create",
        },
        DATA_PLANE_SECRET,
        algorithm=JWT_ALGORITHM,
    )
    return {"Authorization": f"Bearer {token}", "X-API-KEY": EXPECTED_API_KEY}


class ControlPlaneManager:
    """Sets what the mock control plane answers for a tenant, and pushes
    overrides to the data plane the way the control plane does after a sales
    raise."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url

    def set(
        self,
        tenant_id: str,
        limits: dict[UsageType, int] | None = None,
        trial_start: datetime | None = None,
        status: int = 200,
    ) -> None:
        """What the mock answers when the data plane reads the tenant. A
        ``status`` other than 200 is sent instead, as a failing control plane."""
        response = httpx.put(
            f"{self.base_url}/test/tenants/{tenant_id}",
            json={
                "trial_start": (trial_start or datetime.now(timezone.utc)).isoformat(),
                "limits": {
                    usage_type.value: value
                    for usage_type, value in (limits or {}).items()
                },
                "status": status,
            },
            timeout=10,
        )
        response.raise_for_status()

    def reads(self, tenant_id: str) -> list[int]:
        """The status the mock answered each read of the tenant with."""
        response = httpx.get(
            f"{self.base_url}/test/tenants/{tenant_id}/reads", timeout=10
        )
        response.raise_for_status()
        return [read["status"] for read in response.json()]

    @staticmethod
    def push(
        tenant_id: str,
        limits: dict[UsageType, int],
        trial_start: datetime | None = None,
    ) -> None:
        """Push the tenant's overrides to the data plane. They apply at once."""
        response = client.post(
            f"{API_SERVER_URL}/tenants/usage-limit-overrides",
            json={
                "tenant_id": tenant_id,
                "trial_start": (trial_start or datetime.now(timezone.utc)).isoformat(),
                "limits": {
                    usage_type.value: value for usage_type, value in limits.items()
                },
            },
            headers=_control_plane_headers(),
        )
        response.raise_for_status()
        if not response.json()["updated"]:
            raise RuntimeError(f"Override push not applied: {response.json()}")
