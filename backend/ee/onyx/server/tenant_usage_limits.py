"""Tenant-specific usage limit overrides from the control plane (EE version)."""

import requests

from ee.onyx.server.tenants.access import generate_data_plane_token
from ee.onyx.server.tenants.models import TenantUsageLimitState
from onyx.configs.app_configs import CONTROL_PLANE_API_BASE_URL, DEV_MODE
from onyx.server.tenant_usage_limits import TenantUsageLimitOverrides
from onyx.server.usage_limits import NO_LIMIT
from onyx.utils.background_refresh import RemoteCopy
from onyx.utils.logger import setup_logger

logger = setup_logger()


_FETCH_INTERVAL = 60 * 60 * 24
_ERROR_FETCH_INTERVAL = 30 * 60
_FETCH_TIMEOUT_S = 30

# Short, because a cache miss waits for this call inside a user request.
_TENANT_FETCH_TIMEOUT_S = 5


def fetch_tenant_usage_limit_state(tenant_id: str) -> TenantUsageLimitState:
    """Read one playground tenant's trial start and overrides from the control
    plane. Raises on any HTTP or parse error; the caller decides what to do."""
    response = requests.get(
        f"{CONTROL_PLANE_API_BASE_URL}/tenants/{tenant_id}/usage-limit-overrides",
        headers={
            "Authorization": f"Bearer {generate_data_plane_token()}",
            "Content-Type": "application/json",
        },
        timeout=_TENANT_FETCH_TIMEOUT_S,
    )
    response.raise_for_status()
    return TenantUsageLimitState.model_validate(response.json())


def fetch_usage_limit_overrides() -> dict[str, TenantUsageLimitOverrides] | None:
    """
    Fetch tenant-specific usage limit overrides from the control plane.

    Returns:
        Dictionary mapping tenant_id to their specific limit overrides.
        Returns empty dict on any error (falls back to defaults).
    """
    try:
        token = generate_data_plane_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        url = f"{CONTROL_PLANE_API_BASE_URL}/usage-limit-overrides"
        response = requests.get(url, headers=headers, timeout=_FETCH_TIMEOUT_S)
        response.raise_for_status()

        tenant_overrides = response.json()

        result: dict[str, TenantUsageLimitOverrides] = {}
        for override_data in tenant_overrides:
            tenant_id = override_data["tenant_id"]
            try:
                result[tenant_id] = TenantUsageLimitOverrides(**override_data)
            except Exception as e:
                logger.warning(
                    "Failed to parse usage limit overrides for tenant %s: %s",
                    tenant_id,
                    e,
                )

        return result or None

    except requests.exceptions.RequestException as e:
        logger.warning(
            "Failed to fetch usage limit overrides from control plane: %s", e
        )
        return None
    except Exception as e:
        logger.error("Error parsing usage limit overrides: %s", e)
        return None


_usage_limit_overrides: RemoteCopy[dict[str, TenantUsageLimitOverrides]] = RemoteCopy(
    name="tenant usage limit overrides",
    fetch=fetch_usage_limit_overrides,
    cache_duration=_FETCH_INTERVAL,
    retry_after=_ERROR_FETCH_INTERVAL,
    # No copy means no limits, so a caller waits longer than a normal fetch.
    wait_limit=_FETCH_TIMEOUT_S + 5,
)


def unlimited(tenant_id: str) -> TenantUsageLimitOverrides:
    return TenantUsageLimitOverrides(
        tenant_id=tenant_id,
        llm_cost_cents_trial=NO_LIMIT,
        llm_cost_cents_paid=NO_LIMIT,
    )


def get_tenant_usage_limit_overrides(
    tenant_id: str,
) -> TenantUsageLimitOverrides | None:
    """
    Get the usage limit overrides for a specific tenant.

    Args:
        tenant_id: The tenant ID to look up

    Returns:
        TenantUsageLimitOverrides if the tenant has overrides, None otherwise.
    """

    if DEV_MODE:
        return unlimited(tenant_id)

    # Waits for the control plane only while this process has no copy.
    overrides = _usage_limit_overrides.get() or _usage_limit_overrides.get_current()

    # If we have failed to fetch from the control plane, don't usage limit anyone.
    if overrides is None:
        return unlimited(tenant_id)
    return overrides.get(tenant_id)
