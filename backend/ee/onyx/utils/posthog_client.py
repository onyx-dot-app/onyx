import json
from typing import Any
from urllib.parse import unquote

from posthog import Posthog

from ee.onyx.configs.app_configs import (
    MARKETING_POSTHOG_API_KEY,
    POSTHOG_API_KEY,
    POSTHOG_DEBUG_LOGS_ENABLED,
    POSTHOG_HOST,
)
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()


def posthog_on_error(error: Any, items: Any) -> None:
    """Log any PostHog delivery errors."""
    logger.error("PostHog error: %s, items: %s", error, items)


posthog: Posthog | None = None
if POSTHOG_API_KEY:
    posthog = Posthog(
        project_api_key=POSTHOG_API_KEY,
        host=POSTHOG_HOST,
        debug=POSTHOG_DEBUG_LOGS_ENABLED,
        on_error=posthog_on_error,
    )
elif MULTI_TENANT:
    logger.warning(
        "POSTHOG_API_KEY is not set but MULTI_TENANT is enabled — "
        "PostHog telemetry and feature flags will be disabled"
    )

# For cross referencing between cloud and www Onyx sites
# NOTE: These clients are separate because they are separate posthog projects.
# We should eventually unify them into a single posthog project,
# which would no longer require this workaround
marketing_posthog = None
if MARKETING_POSTHOG_API_KEY:
    marketing_posthog = Posthog(
        project_api_key=MARKETING_POSTHOG_API_KEY,
        host=POSTHOG_HOST,
        debug=POSTHOG_DEBUG_LOGS_ENABLED,
        on_error=posthog_on_error,
    )


def capture_and_sync_with_alternate_posthog(
    alternate_distinct_id: str,
    event: str,
    properties: dict[str, Any],
    session_id: str | None = None,
) -> None:
    """
    Identify in both PostHog projects and capture the event in marketing.
    - Marketing keeps the marketing distinct_id (for feature flags).
    - Cloud identify uses the cloud distinct_id.
    - ``session_id`` (if provided) is attached as ``$session_id`` on the
      marketing capture event only, not as a person property.
    """
    if not marketing_posthog:
        return

    person_props = properties.copy()
    explicit_session_id = person_props.pop("$session_id", None)
    resolved_session_id = session_id or (
        explicit_session_id if isinstance(explicit_session_id, str) else None
    )
    capture_props = person_props.copy()
    if resolved_session_id:
        capture_props["$session_id"] = resolved_session_id

    try:
        marketing_posthog.set(
            distinct_id=alternate_distinct_id, properties=person_props
        )
        marketing_posthog.capture(
            event, distinct_id=alternate_distinct_id, properties=capture_props
        )
        marketing_posthog.flush()
    except Exception as e:
        logger.error("Error capturing marketing posthog event: %s", e)

    try:
        if posthog and (cloud_user_id := person_props.get("onyx_cloud_user_id")):
            cloud_props = person_props.copy()
            cloud_props.pop("onyx_cloud_user_id", None)

            posthog.set(distinct_id=cloud_user_id, properties=cloud_props)
    except Exception as e:
        logger.error("Error identifying cloud posthog user: %s", e)


def alias_user(distinct_id: str, anonymous_id: str) -> None:
    """Link an anonymous distinct_id to an identified user, merging person profiles.

    No-ops when the IDs match (e.g. returning users whose PostHog cookie
    already contains their identified user ID).
    """
    if not posthog or anonymous_id == distinct_id:
        return

    try:
        posthog.alias(previous_id=anonymous_id, distinct_id=distinct_id)
        posthog.flush()
    except Exception as e:
        logger.error("Error aliasing PostHog user: %s", e)


def get_anon_id_from_request(request: Any) -> str | None:
    """Extract the anonymous distinct_id from the app PostHog cookie on a request."""
    if not POSTHOG_API_KEY:
        return None

    cookie_name = f"ph_{POSTHOG_API_KEY}_posthog"
    if (cookie_value := request.cookies.get(cookie_name)) and (
        parsed := parse_posthog_cookie(cookie_value)
    ):
        return parsed.get("distinct_id")

    return None


def extract_session_id_from_posthog_cookie(
    parsed_cookie: dict[str, Any] | None,
) -> str | None:
    """Extract the active PostHog session ID from a parsed SDK cookie.

    ``posthog-js`` stores ``$sesid`` as
    ``[last_activity_ms, session_id, session_start_ms]``.
    """
    if not parsed_cookie:
        return None

    sesid = parsed_cookie.get("$sesid")
    if (
        isinstance(sesid, list)
        and len(sesid) >= 2
        and isinstance(sesid[1], str)
        and sesid[1].strip()
    ):
        return sesid[1].strip()

    return None


def get_session_id_from_request(request: Any) -> str | None:
    """Extract the active PostHog session ID from the app PostHog cookie."""
    if not POSTHOG_API_KEY:
        return None

    cookie_name = f"ph_{POSTHOG_API_KEY}_posthog"
    if (cookie_value := request.cookies.get(cookie_name)) and (
        parsed := parse_posthog_cookie(cookie_value)
    ):
        return extract_session_id_from_posthog_cookie(parsed)

    return None


def get_marketing_posthog_cookie_name() -> str | None:
    if not MARKETING_POSTHOG_API_KEY:
        return None
    return f"onyx_custom_ph_{MARKETING_POSTHOG_API_KEY}_posthog"


def get_marketing_posthog_sdk_cookie_name() -> str | None:
    if not MARKETING_POSTHOG_API_KEY:
        return None
    return f"ph_{MARKETING_POSTHOG_API_KEY}_posthog"


def parse_posthog_cookie(cookie_value: str) -> dict[str, Any] | None:
    """
    Parse a URL-encoded JSON PostHog cookie

    Expected format (URL-encoded):
    {"distinct_id":"...", "featureFlags":{"landing_page_variant":"..."}, ...}

    Returns:
        Dict with 'distinct_id' explicitly required and all other cookie values
        passed through as-is, or None if parsing fails or distinct_id is missing.
    """
    try:
        decoded_cookie = unquote(cookie_value)
        cookie_data = json.loads(decoded_cookie)

        distinct_id = cookie_data.get("distinct_id")
        if not distinct_id or not isinstance(distinct_id, str):
            return None

        return cookie_data
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as e:
        logger.warning("Failed to parse cookie: %s", e)
        return None
