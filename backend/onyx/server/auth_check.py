from typing import cast

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from starlette.routing import BaseRoute

from onyx.auth.users import (
    current_chat_accessible_user,
    current_limited_user,
    current_user,
    current_user_from_websocket,
    current_user_with_expired_token,
)
from onyx.configs.app_configs import APP_API_PREFIX
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop

PUBLIC_ENDPOINT_SPECS = [
    # Built-in API docs / schema. These routes only exist when ENABLE_PUBLIC_DOCS
    # is set (see get_application); they are gated off by default so the API
    # surface is not exposed publicly. When the flag is off the routes are not
    # registered, so these specs simply go unmatched. When on, they are served
    # publicly with no session (the renderers never bypass per-route auth).
    ("/openapi.json", {"GET", "HEAD"}),
    ("/docs", {"GET", "HEAD"}),
    ("/docs/oauth2-redirect", {"GET", "HEAD"}),
    ("/redoc", {"GET", "HEAD"}),
    # should always be callable, will just return 401 if not authenticated
    ("/me", {"GET"}),
    # liveness: just returns 200 to validate that the process is up
    ("/health", {"GET"}),
    # readiness: 200 while the server can serve traffic, 503 when saturated
    ("/health/ready", {"GET"}),
    # just returns auth type, needs to be accessible before the user is logged
    # in to determine what flow to give the user
    ("/auth/type", {"GET"}),
    # just gets the version of Onyx (e.g. 0.3.11)
    ("/version", {"GET"}),
    # Gets stable and beta versions for Onyx docker images
    ("/versions", {"GET"}),
    # stuff related to basic auth
    ("/auth/refresh", {"POST"}),
    ("/auth/register", {"POST"}),
    ("/auth/login", {"POST"}),
    # reCAPTCHA pre-OAuth challenge — user is not yet authenticated when
    # they solve it, and the endpoint's own handler enforces the only
    # thing that matters (valid Google siteverify response).
    ("/auth/captcha/oauth-verify", {"POST"}),
    ("/auth/logout", {"POST"}),
    ("/auth/forgot-password", {"POST"}),
    ("/auth/reset-password", {"POST"}),
    ("/auth/request-verify-token", {"POST"}),
    ("/auth/verify", {"POST"}),
    # native mobile bearer-token auth — mirrors the basic-auth routes above,
    # but the session token is delivered as a Bearer instead of a cookie.
    # (refresh/logout still enforce the token via their own dependencies;
    # listing them here only satisfies the startup public-route assertion.)
    ("/auth/mobile/login", {"POST"}),
    ("/auth/mobile/refresh", {"POST"}),
    ("/auth/mobile/logout", {"POST"}),
    # swaps a one-time SSO code (+ PKCE verifier) for the session token; it has
    # no user dependency by design (the code IS the credential), so it must be
    # declared public to satisfy the startup public-route assertion.
    ("/auth/mobile/sso/exchange", {"POST"}),
    # /request only mails a link and
    # /redeem is authenticated by the one-time token in its body.
    ("/auth/magic-link/request", {"POST"}),
    ("/auth/magic-link/redeem", {"POST"}),
    # The signed token in the address names whose optional emails stop, so
    # the link in an email works without a sign-in.
    ("/email/unsubscribe", {"GET"}),
    ("/email/unsubscribe", {"POST"}),
    ("/users/me", {"GET"}),
    ("/users/me", {"PATCH"}),
    ("/users/{id}", {"GET"}),
    ("/users/{id}", {"PATCH"}),
    ("/users/{id}", {"DELETE"}),
    # oauth
    ("/auth/oauth/authorize", {"GET"}),
    ("/auth/oauth/callback", {"GET"}),
    ("/mcp/oauth/client-metadata", {"GET"}),
    ("/oauth-provider/metadata", {"GET", "OPTIONS"}),
    ("/oauth-provider/register", {"POST", "OPTIONS"}),
    ("/oauth-provider/authorize", {"GET", "POST"}),
    ("/oauth-provider/token", {"POST", "OPTIONS"}),
    ("/oauth-provider/revoke", {"POST", "OPTIONS"}),
    # dedicated mobile google oauth (callback routes to the api_server, not the web app)
    ("/auth/mobile/oauth/authorize", {"GET"}),
    ("/auth/mobile/oauth/callback", {"GET"}),
    # oidc
    ("/auth/oidc/authorize", {"GET"}),
    ("/auth/oidc/callback", {"GET"}),
    # db-backed multi-provider oidc/google (oidc_multi router)
    ("/auth/oidc/{provider_name}/authorize", {"GET"}),
    ("/auth/oidc/{provider_name}/callback", {"GET"}),
    # Resolves a workspace's SSO buttons before the user has any session. Public
    # only because it answers uniformly for unknown, ambiguous, and SSO-less
    # addresses, and is rate limited.
    ("/auth/sso/discover", {"POST"}),
    # saml (single router: legacy-compatible + parametric authorize, one
    # issuer-resolved callback)
    ("/auth/saml/authorize", {"GET"}),
    ("/auth/saml/{provider_name}/authorize", {"GET"}),
    ("/auth/saml/callback", {"POST"}),
    ("/auth/saml/complete", {"GET"}),
    ("/auth/saml/logout", {"POST"}),
    # anonymous user on cloud
    ("/tenants/anonymous-user", {"POST"}),
    ("/metrics", {"GET"}),  # added by prometheus_fastapi_instrumentator
    # Firecracker host agents; the handler checks the shared cluster credential.
    ("/microvm/node/signing-key", {"PUT"}),
    # Firecracker host agents; the handler checks a JWT from the node's key.
    ("/microvm/node/state", {"POST"}),
    ("/microvm/node/deregister", {"POST"}),
]


def is_route_in_spec_list(
    route: BaseRoute, public_endpoint_specs: list[tuple[str, set[str]]]
) -> bool:
    if not hasattr(route, "path") or not hasattr(route, "methods"):
        return False

    # try adding the prefix AND not adding the prefix, since some endpoints
    # are not prefixed (e.g. /openapi.json)
    if (route.path, route.methods) in public_endpoint_specs:
        return True

    processed_global_prefix = f"/{APP_API_PREFIX.strip('/')}" if APP_API_PREFIX else ""
    if not processed_global_prefix:
        return False

    for endpoint_spec in public_endpoint_specs:
        base_path, methods = endpoint_spec
        prefixed_path = f"{processed_global_prefix}/{base_path.strip('/')}"

        if prefixed_path == route.path and route.methods == methods:
            return True

    return False


def _is_require_permission_dependency(fn: object) -> bool:
    """Detect closures generated by ``require_permission()``."""
    return bool(getattr(fn, "_is_require_permission", False))  # ods: ignore[getattr]


def _is_websocket_auth_dependency(fn: object) -> bool:
    return bool(
        getattr(fn, "_is_websocket_auth_dependency", False)  # ods: ignore[getattr]
    )


def check_router_auth(
    application: FastAPI,
    public_endpoint_specs: list[tuple[str, set[str]]] = PUBLIC_ENDPOINT_SPECS,
) -> None:
    """Ensures that all endpoints on the passed in application either
    (1) have auth enabled OR
    (2) are explicitly marked as a public endpoint
    """

    control_plane_dep = fetch_ee_implementation_or_noop(
        "onyx.server.tenants.access", "control_plane_dep"
    )
    control_plane_decommission_dep = fetch_ee_implementation_or_noop(
        "onyx.server.tenants.access", "control_plane_decommission_dep"
    )
    control_plane_email_dep = fetch_ee_implementation_or_noop(
        "onyx.server.tenants.access", "control_plane_email_dep"
    )
    current_cloud_superuser = fetch_ee_implementation_or_noop(
        "onyx.auth.users", "current_cloud_superuser"
    )
    verify_scim_token = fetch_ee_implementation_or_noop(
        "onyx.server.scim.auth", "verify_scim_token"
    )

    for route in application.routes:
        # explicitly marked as public
        if is_route_in_spec_list(route, public_endpoint_specs):
            continue

        # check for auth
        found_auth = False
        route_dependant_obj = cast(
            Dependant | None, route.dependant if hasattr(route, "dependant") else None
        )
        if route_dependant_obj:
            for dependency in route_dependant_obj.dependencies:
                depends_fn = dependency.call
                if (
                    depends_fn == current_limited_user
                    or depends_fn == current_user
                    or depends_fn == current_user_with_expired_token
                    or depends_fn == current_chat_accessible_user
                    or depends_fn == current_user_from_websocket
                    or depends_fn == control_plane_dep
                    or depends_fn == control_plane_decommission_dep
                    or depends_fn == control_plane_email_dep
                    or depends_fn == current_cloud_superuser
                    or depends_fn == verify_scim_token
                    or _is_require_permission_dependency(depends_fn)
                    or _is_websocket_auth_dependency(depends_fn)
                ):
                    found_auth = True
                    break

        if not found_auth:
            # uncomment to print out all route(s) that are missing auth
            # print(f"(\"{route.path}\", {set(route.methods)}),")

            raise RuntimeError(
                f"Did not find user dependency in private route - {route}"
            )
