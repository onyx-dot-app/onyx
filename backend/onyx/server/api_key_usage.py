"""API key and PAT usage tracking for cloud usage limits."""

from fastapi import Request

from onyx.auth.api_key import get_api_key_from_request
from onyx.auth.pat import get_hashed_pat_from_request
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.usage import UsageType
from onyx.server.usage_limits import (
    check_usage_and_raise,
    is_usage_limits_enabled,
    record_usage,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


def check_api_key_usage(request: Request) -> None:
    """
    FastAPI dependency that checks and tracks API key/PAT usage limits.

    This should be added as a dependency to endpoints that accept API key
    or PAT authentication and should be usage-limited.
    """
    if not is_usage_limits_enabled():
        return

    is_api_key_request = get_api_key_from_request(request) is not None
    is_pat_request = get_hashed_pat_from_request(request) is not None

    if not is_api_key_request and not is_pat_request:
        return

    tenant_id = get_current_tenant_id()

    # A session from a dependency stays open until the response ends, and a
    # search can take minutes.
    with get_session_with_current_tenant() as db_session:
        check_usage_and_raise(
            db_session=db_session,
            usage_type=UsageType.API_CALLS,
            tenant_id=tenant_id,
            pending_amount=1,
        )

        record_usage(
            db_session=db_session,
            usage_type=UsageType.API_CALLS,
            amount=1,
            tenant_id=tenant_id,
        )
        db_session.commit()
