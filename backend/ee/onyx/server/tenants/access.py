import secrets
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


async def control_plane_dep(request: Request) -> None:
    if not EXPECTED_API_KEY or not DATA_PLANE_SECRET:
        logger.error("EXPECTED_API_KEY or DATA_PLANE_SECRET is not set")
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid API key")

    api_key = request.headers.get("X-API-KEY")
    # Compare bytes: compare_digest raises on non-ASCII str, and Starlette
    # decodes header values as latin-1.
    if api_key is None or not secrets.compare_digest(
        api_key.encode("latin-1"), EXPECTED_API_KEY.encode("utf-8")
    ):
        logger.warning("Invalid API key")
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid API key")

    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        logger.warning("Invalid authorization header")
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid authorization header")

    token = auth_header.split(" ")[1]
    try:
        payload = jwt.decode(token, DATA_PLANE_SECRET, algorithms=[JWT_ALGORITHM])
        if payload.get("scope") != "tenant:create":
            logger.warning("Insufficient permissions")
            raise OnyxError(OnyxErrorCode.UNAUTHORIZED, "Insufficient permissions")
    except jwt.ExpiredSignatureError:
        logger.warning("Token has expired")
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Token has expired")
    except jwt.InvalidTokenError:
        logger.warning("Invalid token")
        raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid token")
