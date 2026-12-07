"""Constants for multi-tenant cloud subscription gating.

Cloud-only. Self-hosted licensing lives in `license_enforcement_config.py`
and is unrelated — do NOT merge the two surfaces.

Consumed by `tenant_tracking` middleware. When a tenant is in the
`gated_tenants` Redis set (control-plane marks `application_status =
GATED_ACCESS` on trial expiry / payment failure), every request whose
path is NOT in the allowlist below returns 402 SUBSCRIPTION_INACTIVE.
"""

MULTI_TENANT_GATING_ALLOWED_PREFIXES: frozenset[str] = frozenset(
    {
        "/auth",
        "/health",
        "/me",
        "/settings",
        "/enterprise-settings",
        "/billing",
        "/admin/billing",
        "/tenants/billing-information",
        "/tenants/create-customer-portal-session",
        "/tenants/create-subscription-session",
        "/tenants/stripe-publishable-key",
    }
)
