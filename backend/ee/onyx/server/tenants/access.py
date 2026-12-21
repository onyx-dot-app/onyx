from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Request

from onyx.configs.app_configs import DATA_PLANE_SECRET, EXPECTED_API_KEY, JWT_ALGORITHM
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger

logger = setup_logger()


def generate_data_plane_token() -> str:
    if not DATA_PLANE_SECRET:
        raise ValueError("DATA_PLANE_SECRET is not set")

    payload = {
        "iss": "data_plane",
        "exp": datetime.now(tz=timezone.utc) + timedelta(minutes=5),
        "iat": datetime.now(tz=timezone.utc),
        "scope": "api_access",
    }

    token = jwt.encode(payload, DATA_PLANE_SECRET, algorithm=JWT_ALGORITHM)
    return token


CONTROL_PLANE_SCOPE_TENANT_CREATE = "tenant:create"
CONTROL_PLANE_SCOPE_TENANT_DECOMMISSION = "tenant:decommission"
# Sending email is its own grant, so a token for the tenant routes cannot send
# Onyx-branded email.
CONTROL_PLANE_SCOPE_EMAIL_SEND = "email:send"


def verify_control_plane_request(request: Request, required_scope: str) -> None:
    """Check the control plane's API key and a JWT that grants `required_scope`."""
    api_key = request.headers.get("X-API-KEY")
    # An unset key must not let an empty header match.
    if not EXPECTED_API_KEY or api_key != EXPECTED_API_KEY:
        logger.warning("Invalid API key")
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid API key")

    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        logger.warning("Invalid authorization header")
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid authorization header")

    token = auth_header.split(" ")[1]
    try:
        payload = jwt.decode(token, DATA_PLANE_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        logger.warning("Token has expired")
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Token has expired")
    except jwt.InvalidTokenError:
        logger.warning("Invalid token")
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid token")

    if payload.get("scope") != required_scope:
        logger.warning("Insufficient permissions")
        raise OnyxError(OnyxErrorCode.UNAUTHORIZED, "Insufficient permissions")


async def control_plane_dep(request: Request) -> None:
    verify_control_plane_request(request, CONTROL_PLANE_SCOPE_TENANT_CREATE)


async def control_plane_decommission_dep(request: Request) -> None:
    verify_control_plane_request(request, CONTROL_PLANE_SCOPE_TENANT_DECOMMISSION)


async def control_plane_email_dep(request: Request) -> None:
    verify_control_plane_request(request, CONTROL_PLANE_SCOPE_EMAIL_SEND)
