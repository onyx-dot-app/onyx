from fastapi import FastAPI

from ee.onyx.server.scim.constants import SCIM_DISCOVERY_PATHS
from onyx.server.auth_check import PUBLIC_ENDPOINT_SPECS, check_router_auth

EE_PUBLIC_ENDPOINT_SPECS = PUBLIC_ENDPOINT_SPECS + [
    *((path, {"GET"}) for path in SCIM_DISCOVERY_PATHS),
    # needs to be accessible prior to user login
    ("/enterprise-settings", {"GET"}),
    ("/enterprise-settings/logo", {"GET"}),
    ("/enterprise-settings/logotype", {"GET"}),
    ("/enterprise-settings/custom-analytics-script", {"GET"}),
    # Stripe publishable key is safe to expose publicly
    ("/tenants/stripe-publishable-key", {"GET"}),
    ("/admin/billing/stripe-publishable-key", {"GET"}),
    ("/proxy/create-checkout-session", {"POST"}),
    ("/proxy/claim-license", {"POST"}),
    ("/proxy/create-customer-portal-session", {"POST"}),
    ("/proxy/billing-information", {"GET"}),
    ("/proxy/license/{tenant_id}", {"GET"}),
    ("/proxy/seats/update", {"POST"}),
]


def check_ee_router_auth(
    application: FastAPI,
    public_endpoint_specs: list[tuple[str, set[str]]] = EE_PUBLIC_ENDPOINT_SPECS,
) -> None:
    # similar to the open source version of this function, but checking for the EE-only
    # endpoints as well
    check_router_auth(application, public_endpoint_specs)
