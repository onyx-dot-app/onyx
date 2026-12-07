from fastapi import FastAPI

from onyx.server.auth_check import PUBLIC_ENDPOINT_SPECS, check_router_auth

EE_PUBLIC_ENDPOINT_SPECS = PUBLIC_ENDPOINT_SPECS + [
    ("/scim/v2/ServiceProviderConfig", {"GET"}),
    ("/scim/v2/ResourceTypes", {"GET"}),
    ("/scim/v2/Schemas", {"GET"}),
    ("/enterprise-settings", {"GET"}),
    ("/enterprise-settings/logo", {"GET"}),
    ("/enterprise-settings/logotype", {"GET"}),
    ("/enterprise-settings/custom-analytics-script", {"GET"}),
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
    check_router_auth(application, public_endpoint_specs)
