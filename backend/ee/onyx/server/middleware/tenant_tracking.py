import asyncio
import logging
from collections.abc import Callable
from contextvars import Token

import jwt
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
# so tenant resolution is skipped for them. The unsubscribe link's signed token
# names its workspace, so the browser's session must not matter.
TENANT_RESOLUTION_SKIP_PATHS = frozenset(
    {
        *SCIM_DISCOVERY_PATHS,
        "/email/unsubscribe",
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
            if not MULTI_TENANT:
                tenant_id = POSTGRES_DEFAULT_SCHEMA
            elif skip_resolution:
                tenant_id = None
            else:
                tenant_id = await _get_tenant_id_from_request(request, logger)
            token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)

            if (
                MULTI_TENANT
                and tenant_id is not None
                and not _is_path_allowed(request.url.path)
            ):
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
                MULTI_TENANT
                and tenant_id is not None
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
                    await _recheck_workspace_after_missing_table(tenant_id, logger)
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


async def _recheck_workspace_after_missing_table(
    tenant_id: str, logger: logging.LoggerAdapter
) -> None:
    # Only a confirmed deletion should replace the database error.
    try:
        async with asyncio.timeout(2):
            await require_live_workspace(tenant_id)
    except OnyxError as lookup_error:
        if lookup_error.error_code == OnyxErrorCode.UNAUTHENTICATED:
            raise
    except Exception:
        logger.warning("Workspace recheck failed", exc_info=True)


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
) -> str | None:
    """Select a workspace for credential verification. Public requests have none."""
    mcp_tenant = await oauth_provider_tenant_from_request(request)
    if mcp_tenant is not None:
        return _workspace_id(mcp_tenant)

    tenant_id = extract_tenant_from_auth_header(request)
    if tenant_id is not None:
        # A token can outlive a deleted workspace. A missing table in an
        # existing schema is a database fault and must still surface.
        tenant_id = _workspace_id(tenant_id)
        await require_live_workspace(tenant_id, request)
        return tenant_id

    try:
        token_data = await retrieve_auth_token_data_from_redis(request)
        if token_data is None:
            token_data = await retrieve_auth_token_data_from_bearer(request)
    except OnyxError:
        raise
    except Exception as exc:
        logger.exception("Session lookup failed")
        raise OnyxError(OnyxErrorCode.INTERNAL_ERROR, "Internal server error") from exc

    anonymous_cookie = request.cookies.get(ANONYMOUS_USER_COOKIE_NAME)
    if anonymous_cookie:
        try:
            anonymous_data = decode_anonymous_user_jwt_token(anonymous_cookie)
        except jwt.InvalidTokenError:
            logger.warning("Could not decode anonymous user cookie")
        else:
            return _workspace_id(anonymous_data.get("tenant_id"))

    if token_data is not None:
        return _workspace_id(token_data.get("tenant_id"))
    # An opaque session token can start with a workspace token prefix.
    if workspace_token_from_auth_header(request) is not None:
        raise OnyxError(
            OnyxErrorCode.UNAUTHENTICATED, "This token does not name a workspace."
        )
    return None
