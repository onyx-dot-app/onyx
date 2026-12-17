import asyncio
import logging
import sys
from collections.abc import Callable
from contextvars import Token

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import ProgrammingError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ee.onyx.auth.users import decode_anonymous_user_jwt_token
from ee.onyx.auth.workspace_tokens import require_live_workspace
from ee.onyx.configs.multi_tenant_gating_config import (
    MULTI_TENANT_GATING_ALLOWED_PREFIXES,
    READ_ONLY_ALLOWED_WRITES,
    READ_ONLY_REFUSED_READS,
)
from ee.onyx.server.scim.constants import SCIM_DISCOVERY_PATHS, SCIM_PREFIX
from ee.onyx.server.scim.responses import scim_error_response
from ee.onyx.server.tenants.product_gating import (
    is_tenant_gated,
    is_tenant_read_only,
)
from onyx.auth.utils import (
    extract_tenant_from_auth_header,
    workspace_token_from_auth_header,
)
from onyx.configs.constants import ANONYMOUS_USER_COOKIE_NAME
from onyx.db.engine.shard_routing import is_undefined_table
from onyx.db.engine.sql_engine import is_valid_schema_name
from onyx.db.engine.tenant_utils import is_workspace_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import (
    OnyxError,
    log_onyx_error,
    onyx_error_to_json_response,
)
from onyx.oauth_provider.auth import oauth_provider_tenant_from_request
from onyx.redis.redis_pool import (
    retrieve_auth_token_data_from_bearer,
    retrieve_auth_token_data_from_redis,
)
from onyx.server.middleware.api_prefix import strip_api_prefix
from onyx.server.models import LimitPolicyName
from shared_configs.configs import (
    IS_PLAYGROUND,
    MULTI_TENANT,
    POSTGRES_DEFAULT_SCHEMA,
)
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

# Unauthenticated, non-tenant-scoped endpoints (LB/Prometheus probes, API docs),
# so tenant resolution is skipped for them.
TENANT_RESOLUTION_SKIP_PATHS = frozenset(
    {
        *SCIM_DISCOVERY_PATHS,
        "/health",
        "/health/ready",
        "/metrics",
        "/microvm/node/signing-key",
        "/openapi.json",
        "/oauth-provider/metadata",
        "/oauth-provider/register",
        "/oauth-provider/authorize",
        "/oauth-provider/token",
        "/oauth-provider/revoke",
    }
)

# Methods that only read. A read-only tenant may send these anywhere.
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

_READ_ONLY_DETAIL = (
    "The trial has ended, so the playground is read-only. Nothing can be changed."
)


def tenant_id_middleware(app: ASGIApp, logger: logging.LoggerAdapter) -> ASGIApp:
    async def middleware(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return

        request = Request(scope)
        response_started = False
        token: Token[str | None] | None = None

        async def send_with_status(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            skip_resolution = (
                strip_api_prefix(request.url.path) in TENANT_RESOLUTION_SKIP_PATHS
            )
            if MULTI_TENANT and not skip_resolution:
                tenant_id = await _get_tenant_id_from_request(request, logger)
            else:
                tenant_id = POSTGRES_DEFAULT_SCHEMA
            token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)

            # Block tenants whose subscription has lapsed (`application_status =
            # GATED_ACCESS` in the cloud control plane → `gated_tenants` Redis
            # set) from reaching anything outside the resubscribe surface. The
            # frontend ProductGatingWrapper only swaps UI; direct API callers
            # (bots with stored auth, PATs, scripts) used to walk past it and
            # keep burning the cloud LLM key. Skip the lookup for the default
            # schema (unauthenticated requests) — it is never in the gated set
            # and the round-trip is wasted. Allowlist is the cloud-only
            # `MULTI_TENANT_GATING_ALLOWED_PREFIXES` (auth, /me, /settings,
            # billing endpoints) — see that constant for the exact surface.
            tenant_scoped = MULTI_TENANT and tenant_id != POSTGRES_DEFAULT_SCHEMA
            if tenant_scoped and not _is_path_allowed(request.url.path):
                gated = await _in_tenant_set(
                    is_tenant_gated, "gated", tenant_id, logger
                )
                if gated:
                    logger.info(
                        "[tenant_tracking] Blocking gated tenant: tenant=%s path=%s",
                        tenant_id,
                        request.url.path,
                    )
                    code, status = OnyxErrorCode.SUBSCRIPTION_INACTIVE.value
                    response = JSONResponse(
                        status_code=status,
                        content={
                            "error_code": code,
                            "detail": "Your subscription is inactive. Update your billing to restore access.",
                        },
                    )

                    await response(scope, receive, send_with_status)
                    return

            # A playground tenant in the read-only week after its trial reads
            # everything and writes nothing, whoever calls over HTTP: browser,
            # API key, PAT or MCP. A route added later is covered on the day it
            # is added. Reads skip the lookup.
            if (
                tenant_scoped
                and IS_PLAYGROUND
                and _is_refused_when_read_only(request)
                and await _in_tenant_set(
                    is_tenant_read_only, "read-only", tenant_id, logger
                )
            ):
                logger.info(
                    "[tenant_tracking] Refusing a write from a read-only tenant: "
                    "tenant=%s method=%s path=%s",
                    tenant_id,
                    request.method,
                    request.url.path,
                )
                response = onyx_error_to_json_response(
                    OnyxError(
                        OnyxErrorCode.TRIAL_READ_ONLY,
                        _READ_ONLY_DETAIL,
                        extra={"policy": LimitPolicyName.PLAYGROUND.value},
                    )
                )
                await response(scope, receive, send_with_status)
                return

            try:
                await app(scope, receive, send_with_status)
            except ProgrammingError as exc:
                # A Redis session or signed cookie can outlive its schema.
                # Healthy sessions need no extra database round trip.
                if (
                    not response_started
                    and MULTI_TENANT
                    and tenant_id is not None
                    and is_workspace_id(tenant_id)
                    and is_undefined_table(exc)
                ):
                    # Only a confirmed deletion should replace the database error.
                    try:
                        async with asyncio.timeout(2):
                            await require_live_workspace(tenant_id)
                    except OnyxError as lookup_error:
                        if lookup_error.error_code == OnyxErrorCode.UNAUTHENTICATED:
                            raise
                    except Exception:
                        logger.warning("Workspace recheck failed", exc_info=True)
                raise
        except OnyxError as error:
            if response_started:
                raise
            path = strip_api_prefix(request.url.path)
            if error.status_code == 401 and path.startswith(f"{SCIM_PREFIX}/"):
                response = scim_error_response(401, "Invalid SCIM bearer token")
            else:
                log_onyx_error(error)
                response = onyx_error_to_json_response(error)
            await response(scope, receive, send)
        except Exception as exc:
            if not response_started:
                logger.exception("Error in tenant ID middleware: %s", str(exc))
            raise
        finally:
            if token is not None:
                CURRENT_TENANT_ID_CONTEXTVAR.reset(token)

    return middleware


def _is_path_allowed(path: str) -> bool:
    return _path_starts_with(path, MULTI_TENANT_GATING_ALLOWED_PREFIXES)


def _path_starts_with(path: str, prefixes: frozenset[str]) -> bool:
    path = strip_api_prefix(path)
    return any(path.startswith(prefix) for prefix in prefixes)


def _is_refused_when_read_only(request: Request) -> bool:
    """A write outside `READ_ONLY_ALLOWED_WRITES`, or a GET route that writes
    (`READ_ONLY_REFUSED_READS`)."""
    if request.method in _READ_METHODS:
        return _path_starts_with(request.url.path, READ_ONLY_REFUSED_READS)
    return not _path_starts_with(request.url.path, READ_ONLY_ALLOWED_WRITES)


async def _in_tenant_set(
    check: Callable[[str], bool],
    set_name: str,
    tenant_id: str,
    logger: logging.LoggerAdapter,
) -> bool:
    """Runs a tenant-set lookup off the event loop: the cache client is
    synchronous. A cache error lets the request through, so a cache outage
    does not lock tenants out."""
    try:
        return await asyncio.to_thread(check, tenant_id)
    except Exception:
        logger.warning(
            "[tenant_tracking] %s tenant check failed; allowing request", set_name
        )
        return False


def _workspace_id(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Missing workspace.")
    if not is_valid_schema_name(value):
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "Invalid tenant ID format")
    if not is_workspace_id(value):
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid workspace.")
    return value


async def _get_tenant_id_from_request(
    request: Request, logger: logging.LoggerAdapter
) -> str:
    """Select a schema for credential verification. A token prefix is untrusted."""
    mcp_tenant = await oauth_provider_tenant_from_request(request)
    if mcp_tenant is not None:
        return mcp_tenant

    tenant_id = extract_tenant_from_auth_header(request)
    if tenant_id is not None:
        # A token can outlive a deleted workspace. A missing table in an
        # existing schema is a database fault and must still surface.
        tenant_id = _workspace_id(tenant_id)
        await require_live_workspace(tenant_id, request)
        return tenant_id

    try:
        # Look up the session token data in Redis. Web clients send it as the
        # `fastapiusersauth` cookie; mobile clients send the same opaque token as
        # an Authorization: Bearer header and carry no cookie.
        token_data = await retrieve_auth_token_data_from_redis(request)
        if token_data is None:
            token_data = await retrieve_auth_token_data_from_bearer(request)

        if token_data:
            tenant_id_from_payload = token_data.get(
                "tenant_id", POSTGRES_DEFAULT_SCHEMA
            )

            tenant_id = (
                str(tenant_id_from_payload)
                if tenant_id_from_payload is not None
                else None
            )

            if tenant_id and not is_valid_schema_name(tenant_id):
                raise OnyxError(OnyxErrorCode.BAD_REQUEST, "Invalid tenant ID format")

        anonymous_user_cookie = request.cookies.get(ANONYMOUS_USER_COOKIE_NAME)
        if anonymous_user_cookie:
            try:
                anonymous_user_data = decode_anonymous_user_jwt_token(
                    anonymous_user_cookie
                )
                tenant_id = anonymous_user_data.get(
                    "tenant_id", POSTGRES_DEFAULT_SCHEMA
                )

                if not tenant_id or not is_valid_schema_name(tenant_id):
                    raise OnyxError(
                        OnyxErrorCode.BAD_REQUEST, "Invalid tenant ID format"
                    )

                return tenant_id

            except Exception as e:
                logger.error("Error decoding anonymous user cookie: %s", str(e))

        # The default schema holds no tokens, so a workspace token that
        # names no workspace cannot authenticate.
        if not tenant_id and workspace_token_from_auth_header(request) is not None:
            raise OnyxError(
                OnyxErrorCode.UNAUTHENTICATED, "This token does not name a workspace."
            )

        logger.debug(
            "Token data not found or expired in Redis, defaulting to POSTGRES_DEFAULT_SCHEMA"
        )

        # Return POSTGRES_DEFAULT_SCHEMA, so non-authenticated requests are sent to the default schema
        # The CURRENT_TENANT_ID_CONTEXTVAR is initialized with POSTGRES_DEFAULT_SCHEMA,
        # so we maintain consistency by returning it here when no valid tenant is found.
        return POSTGRES_DEFAULT_SCHEMA

    except OnyxError:
        raise
    except Exception as e:
        logger.error("Unexpected error in _get_tenant_id_from_request: %s", str(e))
        raise OnyxError(OnyxErrorCode.INTERNAL_ERROR, "Internal server error")

    finally:
        # Don't `return` while an exception is propagating — it would swallow it
        # and fall back to the wrong tenant. Fall back only on the normal path.
        if sys.exc_info()[0] is None:
            return tenant_id or POSTGRES_DEFAULT_SCHEMA  # noqa: B012
