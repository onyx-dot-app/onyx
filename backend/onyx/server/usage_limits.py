"""Usage limits for tenants that use Onyx's own LLM keys.

Each plan has a policy. A policy has one allowance per limit: how much is
allowed, and over what period. Cloud has two plans, trial and paid. The
playground has one plan for every tenant.

``check_usage_and_raise`` checks a limit. ``record_usage`` adds usage.

Limit values:
- -1 (``NO_LIMIT``) means no limit.
- 0 means nothing is allowed.
- A limit that a plan does not list is not limited on that plan.

A tenant override replaces the plan's value. It is not added to it.
"""

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from math import ceil
from typing import Any, NoReturn
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.auth.free_mail_email_validator import is_free_mail_email
from onyx.auth.invited_users import get_invited_users
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS, CacheLock
from onyx.configs.app_configs import (
    ANTHROPIC_DEFAULT_API_KEY,
    COHERE_DEFAULT_API_KEY,
    OPENAI_DEFAULT_API_KEY,
    OPENROUTER_DEFAULT_API_KEY,
    VERTEXAI_DEFAULT_CREDENTIALS,
)
from onyx.configs.constants import (
    DANSWER_API_KEY_DUMMY_EMAIL_DOMAIN,
    DocumentSource,
    MilestoneRecordType,
)
from onyx.db import usage as tenant_usage_db
from onyx.db.auth import get_live_user_emails
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ProcessingMode
from onyx.db.models import User
from onyx.db.usage import (
    UsageLimitExceededError,
    UsagePeriod,
    UsageType,
    check_usage_limit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.well_known_providers.constants import (
    VERTEX_CREDENTIALS_FILE_KWARG,
    VERTEXAI_PROVIDER_NAME,
)
from onyx.server.models import (
    Allowance,
    LimitMeasure,
    LimitPolicy,
    LimitPolicyName,
    LimitScope,
    LimitWindow,
    WindowAnchor,
)
from onyx.server.tenant_usage_limits import (
    TenantUsageLimitKeys,
    TenantUsageLimitOverrides,
)
from onyx.utils.datetime import get_window_start
from onyx.utils.logger import setup_logger
from onyx.utils.telemetry import mt_cloud_telemetry
from onyx.utils.variable_functionality import (
    fetch_ee_implementation_or_noop,
    fetch_versioned_implementation,
)
from shared_configs.configs import (
    IS_PLAYGROUND,
    MULTI_TENANT,
    USAGE_LIMIT_API_CALLS_PAID,
    USAGE_LIMIT_API_CALLS_TRIAL,
    USAGE_LIMIT_CHUNKS_INDEXED_PAID,
    USAGE_LIMIT_CHUNKS_INDEXED_PLAYGROUND,
    USAGE_LIMIT_CHUNKS_INDEXED_TRIAL,
    USAGE_LIMIT_CONNECTORS_PLAYGROUND,
    USAGE_LIMIT_CUSTOM_APIS_PLAYGROUND,
    USAGE_LIMIT_DEEP_RESEARCH_RUNS_PER_USER_PLAYGROUND,
    USAGE_LIMIT_IMAGE_GENERATIONS_PER_USER_PLAYGROUND,
    USAGE_LIMIT_LLM_COST_CENTS_PAID,
    USAGE_LIMIT_LLM_COST_CENTS_PLAYGROUND,
    USAGE_LIMIT_LLM_COST_CENTS_TRIAL,
    USAGE_LIMIT_MCP_SERVERS_PLAYGROUND,
    USAGE_LIMIT_MESSAGES_PER_USER_PLAYGROUND,
    USAGE_LIMIT_NON_STREAMING_CALLS_PAID,
    USAGE_LIMIT_NON_STREAMING_CALLS_TRIAL,
    USAGE_LIMIT_STORAGE_MB_PLAYGROUND,
    USAGE_LIMIT_USERS_PLAYGROUND,
    USAGE_LIMIT_WINDOW_SECONDS,
    USAGE_LIMITS_ENABLED,
)
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_BYTES_PER_MB = 1024 * 1024
_BYTES_PER_GB = 1024 * _BYTES_PER_MB

# Special value meaning "no limit" (unlimited)
NO_LIMIT = -1


def _megabytes_as_bytes(megabytes: int) -> int:
    """A limit set in MB, in bytes; NO_LIMIT stays NO_LIMIT."""
    return NO_LIMIT if megabytes == NO_LIMIT else megabytes * _BYTES_PER_MB


# Collect all Onyx-managed default API keys for comparison
_ONYX_MANAGED_API_KEYS: set[str] = set()
for key in [
    OPENAI_DEFAULT_API_KEY,
    ANTHROPIC_DEFAULT_API_KEY,
    COHERE_DEFAULT_API_KEY,
    OPENROUTER_DEFAULT_API_KEY,
]:
    if key:
        _ONYX_MANAGED_API_KEYS.add(key)


# Calendar week, Monday 00:00 UTC. The same for all tenants. Used by cloud.
CALENDAR_WEEK = LimitWindow(
    anchor=WindowAnchor.CALENDAR, length_seconds=USAGE_LIMIT_WINDOW_SECONDS
)
# 7 days at a time, starting from the tenant's trial start.
TENANT_WEEK = LimitWindow(anchor=WindowAnchor.TENANT_START, length_seconds=7 * 86400)
# The whole trial. Never resets.
WHOLE_TRIAL = LimitWindow(anchor=WindowAnchor.TENANT_START)


def _weekly_tenant_counter(
    limit: int, override_field: TenantUsageLimitKeys
) -> Allowance:
    return Allowance(
        limit=limit,
        scope=LimitScope.TENANT,
        measure=LimitMeasure.COUNTER,
        window=CALENDAR_WEEK,
        override_field=override_field,
    )


def _tenant_counter(limit: int, window: LimitWindow) -> Allowance:
    return Allowance(
        limit=limit,
        scope=LimitScope.TENANT,
        measure=LimitMeasure.COUNTER,
        window=window,
    )


# One line per limit. To add a limit to a plan, add a line. To remove it,
# delete the line.
CLOUD_TRIAL = LimitPolicy(
    name=LimitPolicyName.CLOUD_TRIAL,
    allowances={
        UsageType.LLM_COST: _weekly_tenant_counter(
            USAGE_LIMIT_LLM_COST_CENTS_TRIAL, TenantUsageLimitKeys.LLM_COST_CENTS_TRIAL
        ),
        UsageType.CHUNKS_INDEXED: _weekly_tenant_counter(
            USAGE_LIMIT_CHUNKS_INDEXED_TRIAL, TenantUsageLimitKeys.CHUNKS_INDEXED_TRIAL
        ),
        UsageType.API_CALLS: _weekly_tenant_counter(
            USAGE_LIMIT_API_CALLS_TRIAL, TenantUsageLimitKeys.API_CALLS_TRIAL
        ),
        UsageType.NON_STREAMING_API_CALLS: _weekly_tenant_counter(
            USAGE_LIMIT_NON_STREAMING_CALLS_TRIAL,
            TenantUsageLimitKeys.NON_STREAMING_CALLS_TRIAL,
        ),
    },
)

CLOUD_PAID = LimitPolicy(
    name=LimitPolicyName.CLOUD_PAID,
    allowances={
        UsageType.LLM_COST: _weekly_tenant_counter(
            USAGE_LIMIT_LLM_COST_CENTS_PAID, TenantUsageLimitKeys.LLM_COST_CENTS_PAID
        ),
        UsageType.CHUNKS_INDEXED: _weekly_tenant_counter(
            USAGE_LIMIT_CHUNKS_INDEXED_PAID, TenantUsageLimitKeys.CHUNKS_INDEXED_PAID
        ),
        UsageType.API_CALLS: _weekly_tenant_counter(
            USAGE_LIMIT_API_CALLS_PAID, TenantUsageLimitKeys.API_CALLS_PAID
        ),
        UsageType.NON_STREAMING_API_CALLS: _weekly_tenant_counter(
            USAGE_LIMIT_NON_STREAMING_CALLS_PAID,
            TenantUsageLimitKeys.NON_STREAMING_CALLS_PAID,
        ),
    },
)


# Every playground tenant gets this plan. API calls are not limited here,
# because messages sent with personal tokens count as messages.
PLAYGROUND = LimitPolicy(
    name=LimitPolicyName.PLAYGROUND,
    allowances={
        UsageType.LLM_COST: _tenant_counter(
            USAGE_LIMIT_LLM_COST_CENTS_PLAYGROUND, TENANT_WEEK
        ),
        UsageType.CHUNKS_INDEXED: _tenant_counter(
            USAGE_LIMIT_CHUNKS_INDEXED_PLAYGROUND, WHOLE_TRIAL
        ),
        # Per user, for the whole trial: a derived count has no window, and a
        # playground tenant exists only for its trial.
        UsageType.IMAGE_GENERATIONS: Allowance(
            limit=USAGE_LIMIT_IMAGE_GENERATIONS_PER_USER_PLAYGROUND,
            scope=LimitScope.USER,
            measure=LimitMeasure.DERIVED,
        ),
        # Every chat message a user sends, for the whole trial (plan, L10).
        UsageType.MESSAGES: Allowance(
            limit=USAGE_LIMIT_MESSAGES_PER_USER_PLAYGROUND,
            scope=LimitScope.USER,
            measure=LimitMeasure.DERIVED,
        ),
        UsageType.DEEP_RESEARCH_RUNS: Allowance(
            limit=USAGE_LIMIT_DEEP_RESEARCH_RUNS_PER_USER_PLAYGROUND,
            scope=LimitScope.USER,
            measure=LimitMeasure.DERIVED,
        ),
        # What the tenant has set up, counted from the rows that exist.
        UsageType.CONNECTORS: Allowance(
            limit=USAGE_LIMIT_CONNECTORS_PLAYGROUND, measure=LimitMeasure.DERIVED
        ),
        UsageType.MCP_SERVERS: Allowance(
            limit=USAGE_LIMIT_MCP_SERVERS_PLAYGROUND, measure=LimitMeasure.DERIVED
        ),
        UsageType.CUSTOM_APIS: Allowance(
            limit=USAGE_LIMIT_CUSTOM_APIS_PLAYGROUND, measure=LimitMeasure.DERIVED
        ),
        UsageType.STORAGE_BYTES: Allowance(
            limit=_megabytes_as_bytes(USAGE_LIMIT_STORAGE_MB_PLAYGROUND),
            measure=LimitMeasure.DERIVED,
        ),
        UsageType.USERS: Allowance(
            limit=USAGE_LIMIT_USERS_PLAYGROUND, measure=LimitMeasure.DERIVED
        ),
    },
)


# Usage types cloud limits. Any other type is not checked on cloud at all.
_CLOUD_LIMITED_USAGE_TYPES = frozenset(CLOUD_TRIAL.allowances) | frozenset(
    CLOUD_PAID.allowances
)


def is_usage_type_limited(usage_type: UsageType) -> bool:
    """Whether any plan in force limits this usage type. Needs no lookup, so a
    caller can skip opening a session for a type nothing limits."""
    if not is_usage_limits_enabled():
        return False
    if IS_PLAYGROUND:
        return usage_type in PLAYGROUND.allowances
    return usage_type in _CLOUD_LIMITED_USAGE_TYPES


def _require_cloud_plans_share_windows() -> None:
    """``record_usage`` does not know if a cloud tenant is on trial or paid, so
    it uses the trial plan's periods. This is only correct if both cloud plans
    use the same period for each limit. Stop at startup if they do not."""
    for usage_type in set(CLOUD_TRIAL.allowances) | set(CLOUD_PAID.allowances):
        trial = CLOUD_TRIAL.allowances.get(usage_type)
        paid = CLOUD_PAID.allowances.get(usage_type)
        if (trial and trial.window) != (paid and paid.window):
            raise ValueError(
                f"Cloud trial and paid must use the same period for {usage_type.value}"
            )


_require_cloud_plans_share_windows()


def policy_for_plan(is_trial: bool) -> LimitPolicy:
    """The plan for a tenant. On the playground, always ``PLAYGROUND``."""
    if IS_PLAYGROUND:
        return PLAYGROUND
    return CLOUD_TRIAL if is_trial else CLOUD_PAID


# The plan whose periods ``record_usage`` uses. On cloud, the trial plan: trial
# and paid use the same periods, so we do not need to look up which one the
# tenant is on.
_INCREMENT_POLICY = PLAYGROUND if IS_PLAYGROUND else CLOUD_TRIAL


def tenant_trial_start(tenant_id: str) -> datetime | None:  # noqa: ARG001
    """When the tenant's trial started. Periods that count from the trial start
    begin here. The EE version reads it from the control plane; without EE
    there is no trial start."""
    return None


def tenant_trial_start_fn(tenant_id: str) -> datetime | None:
    fn: Callable[[str], datetime | None] = fetch_versioned_implementation(
        "onyx.server.usage_limits", "tenant_trial_start"
    )
    return fn(tenant_id)


def tenant_trial_end(tenant_id: str) -> datetime | None:  # noqa: ARG001
    """When the tenant's trial ends. The EE version reads it from the control
    plane; without EE there is no trial end."""
    return None


def tenant_trial_end_fn(tenant_id: str) -> datetime | None:
    fn: Callable[[str], datetime | None] = fetch_versioned_implementation(
        "onyx.server.usage_limits", "tenant_trial_end"
    )
    return fn(tenant_id)


def tenant_limit_override(
    tenant_id: str,  # noqa: ARG001
    usage_type: UsageType,  # noqa: ARG001
) -> int | None:
    """A playground tenant's override for one usage type. The EE version reads
    it from the control plane; without EE there are none."""
    return None


def tenant_limit_override_fn(tenant_id: str, usage_type: UsageType) -> int | None:
    fn: Callable[[str, UsageType], int | None] = fetch_versioned_implementation(
        "onyx.server.usage_limits", "tenant_limit_override"
    )
    return fn(tenant_id, usage_type)


# When each tenant was last warned about a missing trial start, so the warning
# appears at most once an hour per tenant in each process. Kept in memory on
# purpose: a few duplicate log lines across processes cost less than a shared
# cache write on every period lookup.
_TRIAL_START_WARNING_INTERVAL_SECONDS = 3600
_trial_start_warned_at: dict[str, float] = {}


def _warn_missing_trial_start(tenant_id: str) -> None:
    now = time.monotonic()
    last = _trial_start_warned_at.get(tenant_id)
    if last is not None and now - last < _TRIAL_START_WARNING_INTERVAL_SECONDS:
        return
    _trial_start_warned_at[tenant_id] = now
    logger.warning(
        "Tenant %s has no valid trial start. Limits that count from the trial "
        "start use calendar periods of the same length, or one period that "
        "never ends for a whole-trial limit.",
        tenant_id,
    )


# Where a whole-trial limit counts while the tenant's trial start is unknown.
_NO_TRIAL_START_WHOLE_TRIAL = UsagePeriod(
    anchor=WindowAnchor.CALENDAR, start=datetime(1970, 1, 1, tzinfo=timezone.utc)
)


def _calendar_period(now: datetime, length_seconds: int) -> UsagePeriod:
    start = get_window_start(now, length_seconds)
    return UsagePeriod(
        anchor=WindowAnchor.CALENDAR,
        start=start,
        end=start + timedelta(seconds=length_seconds),
    )


def period_for(
    window: LimitWindow, tenant_id: str, now: datetime | None = None
) -> UsagePeriod:
    """The current period for this window. Checking and adding usage both use
    this, so they always read and write the same row."""
    now = now or datetime.now(timezone.utc)
    if window.anchor == WindowAnchor.CALENDAR:
        if window.length_seconds is None:
            raise RuntimeError("A calendar period needs a length")
        return _calendar_period(now, window.length_seconds)

    trial_start = tenant_trial_start_fn(tenant_id)
    if trial_start is None or trial_start.utcoffset() is None or trial_start > now:
        # No usable trial start. The tenant stays limited: a limit with a length
        # uses calendar periods of that length (the calendar week for 7 days),
        # and a whole-trial limit counts in one period that never ends, so it
        # cannot reset every week.
        _warn_missing_trial_start(tenant_id)
        if window.length_seconds is None:
            return _NO_TRIAL_START_WHOLE_TRIAL
        return _calendar_period(now, window.length_seconds)
    if window.length_seconds is None:
        return UsagePeriod(anchor=WindowAnchor.TENANT_START, start=trial_start)
    period_length = timedelta(seconds=window.length_seconds)
    full_periods_passed = (now - trial_start) // period_length
    start = trial_start + full_periods_passed * period_length
    return UsagePeriod(
        anchor=WindowAnchor.TENANT_START, start=start, end=start + period_length
    )


def record_usage(
    db_session: Session,
    usage_type: UsageType,
    amount: float | int,
    tenant_id: str,
) -> None:
    """Add usage to the row for the current period. The caller commits."""
    allowance = _INCREMENT_POLICY.allowances.get(usage_type)
    if allowance is not None and allowance.measure == LimitMeasure.DERIVED:
        # A derived count reads rows that already exist; nothing to add.
        return
    period = None
    if (
        allowance is not None
        and allowance.measure == LimitMeasure.COUNTER
        and allowance.window is not None
    ):
        period = period_for(allowance.window, tenant_id)
    tenant_usage_db.increment_usage(db_session, usage_type, amount, period)


"""
Enforcement
"""


def check_connector_cap(
    db_session: Session,
    tenant_id: str,
    source: DocumentSource,
    processing_mode: ProcessingMode,
) -> None:
    """On the playground, refuse a connector an admin is about to create when
    the tenant is at its cap, before any row is written. A kind the count
    leaves out (the ingestion API's source, a processing mode other than
    REGULAR) is not an admin's to create there and is refused outright: the
    count excludes them for the pairs Onyx creates itself, such as Craft's."""
    if not IS_PLAYGROUND:
        return
    if not tenant_usage_db.counts_as_connector(source, processing_mode):
        raise OnyxError(
            OnyxErrorCode.PLAYGROUND_RESTRICTED,
            "This kind of connector is not available on the playground.",
        )
    check_usage_and_raise(
        db_session=db_session,
        usage_type=UsageType.CONNECTORS,
        tenant_id=tenant_id,
        pending_amount=1,
    )


def playground_cap(usage_type: UsageType, tenant_id: str) -> int | None:
    """The playground's limit for a usage type as it applies to this tenant,
    overrides included, so an admin page can show it. None off the playground,
    for a type the playground does not limit, or when the tenant is unlimited."""
    if not IS_PLAYGROUND or not is_usage_limits_enabled():
        return None
    if usage_type not in PLAYGROUND.allowances:
        return None
    limit = get_limit_for_usage_type(usage_type, True, tenant_id)
    return None if limit == NO_LIMIT else limit


def limited_user_id(user: User) -> UUID | None:
    """The user a per-user limit counts for, or None when nobody should be:
    a service account (an API key, the Discord bot) and the anonymous user,
    the one row the Slack bot uses for a Slack user with no Onyx account.
    Their usage falls under the tenant's limits only."""
    if user.is_anonymous or user.email.endswith(DANSWER_API_KEY_DUMMY_EMAIL_DOMAIN):
        return None
    return user.id


def is_onyx_managed_api_key(api_key: str | None) -> bool:
    """Check if the given API key is one of Onyx's managed default keys."""
    return bool(api_key) and api_key in _ONYX_MANAGED_API_KEYS


def is_onyx_managed_provider(
    provider: str | None,
    api_key: str | None,
    custom_config: dict[str, str] | None,
) -> bool:
    """Whether a provider runs on Onyx's own credentials, so its spend counts
    toward the LLM cost limit and the playground's model rule applies to it.
    Most providers carry one of Onyx's API keys. Vertex AI carries Onyx's
    service account in ``custom_config`` instead; it counts on the playground
    only. On cloud a Vertex provider is never Onyx-managed."""
    if is_onyx_managed_api_key(api_key):
        return True
    if (
        not IS_PLAYGROUND
        or provider != VERTEXAI_PROVIDER_NAME
        or not VERTEXAI_DEFAULT_CREDENTIALS
    ):
        return False
    credentials = (custom_config or {}).get(VERTEX_CREDENTIALS_FILE_KWARG)
    return credentials == VERTEXAI_DEFAULT_CREDENTIALS


def record_managed_llm_cost(
    *,
    key_provider: str,
    api_key: str | None,
    custom_config: dict[str, str] | None,
    cost_provider: str,
    model: str,
    served_model: str | None,
    model_configuration_id: int | None,
    prompt_tokens: int,
    completion_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> None:
    """Charge a model call on an Onyx-managed key to the tenant's LLM cost
    allowance. LLM and decision calls both report here. Tracking never fails
    the call."""
    if not is_usage_limits_enabled() or not is_onyx_managed_provider(
        key_provider, api_key, custom_config
    ):
        return
    # Imported here: onyx.llm.cost imports the model catalog, which is heavy.
    from onyx.llm.cost import compute_cost_cents

    try:
        with get_session_with_current_tenant() as db_session:
            input_cents, output_cents = compute_cost_cents(
                model=model,
                served_model=served_model,
                provider=cost_provider,
                model_configuration_id=model_configuration_id,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_creation_tokens=cache_creation_tokens,
                db_session=db_session,
            )
            cost_cents = input_cents + output_cents
            if cost_cents <= 0:
                return
            record_usage(
                db_session, UsageType.LLM_COST, cost_cents, get_current_tenant_id()
            )
            db_session.commit()
    except Exception as e:
        logger.warning("Failed to track LLM cost: %s", e)


def is_usage_limits_enabled() -> bool:
    """Check if usage limits are enabled for this deployment."""
    return USAGE_LIMITS_ENABLED


def is_tenant_on_trial(tenant_id: str) -> bool:  # noqa: ARG001
    """
    Determine if a tenant is currently on a trial subscription.

    Non-EE version always returns False. EE version fetches billing information
    from the control plane to determine if the tenant has an active trial.
    """
    return False


def is_tenant_on_trial_fn(tenant_id: str) -> bool:
    """
    Get the versioned implementation of is_tenant_on_trial and call it.

    Uses fetch_versioned_implementation to get the EE version if available,
    otherwise falls back to the non-EE version that returns False.
    """
    fn: Callable[[str], bool] = fetch_versioned_implementation(
        "onyx.server.usage_limits", "is_tenant_on_trial"
    )
    return fn(tenant_id)


def _get_tenant_override(tenant_id: str, field_name: str) -> int | None:
    """
    Get a tenant-specific usage limit override if available.

    Uses fetch_versioned_implementation to get EE version if available.

    Returns:
        - Positive int: Use this specific limit
        - -1 (NO_LIMIT): No limit (unlimited)
        - None: No override specified, use the policy's amount
    """
    try:
        # Try to get EE version that has tenant overrides
        get_overrides_fn = fetch_versioned_implementation(
            "onyx.server.tenant_usage_limits", "get_tenant_usage_limit_overrides"
        )
        overrides: TenantUsageLimitOverrides | None = get_overrides_fn(tenant_id)

        if overrides is not None:
            # Get the field value - None means not set, use default
            return getattr(overrides, field_name, None)  # ods: ignore[getattr]
    except Exception:
        logger.exception(
            "Error getting tenant override for %s.%s falling back to defaults",
            tenant_id,
            field_name,
        )
    return None


def get_limit_for_usage_type(
    usage_type: UsageType, is_trial: bool, tenant_id: str | None
) -> int:
    """
    The allowed value for one limit: the tenant's override if it has one, else
    the amount from the policy its plan selects.

    Returns:
        - Positive int: The usage limit
        - NO_LIMIT (-1): No limit (unlimited) for this tenant
    """
    policy = policy_for_plan(is_trial)
    allowance = policy.allowances.get(usage_type)
    if allowance is None:
        return NO_LIMIT
    # A playground override comes from the control plane through the cache.
    if policy.name == LimitPolicyName.PLAYGROUND:
        override = (
            tenant_limit_override_fn(tenant_id, usage_type) if tenant_id else None
        )
        if override is not None:
            logger.debug(
                "Using playground override for %s.%s: %s",
                tenant_id,
                usage_type,
                override,
            )
            return override
        return allowance.limit
    if tenant_id and allowance.override_field is not None:
        field_name = allowance.override_field.value
        override = _get_tenant_override(tenant_id, field_name)
        if override is not None:
            logger.debug(
                "Using tenant override for %s.%s: %s", tenant_id, field_name, override
            )
            return override
    logger.debug(
        "Using %s value for %s: %s", policy.name.value, usage_type, allowance.limit
    )
    return allowance.limit


def check_llm_cost_limit_for_provider(
    db_session: Session,
    tenant_id: str,
    llm_provider_api_key: str | None,
    provider: str | None = None,
    custom_config: dict[str, str] | None = None,
) -> None:
    """
    Check if the LLM cost limit would be exceeded for a provider on Onyx's
    credentials (``is_onyx_managed_provider``). A tenant on its own key or
    credentials is not subject to the LLM cost limit.

    Args:
        db_session: Database session for the tenant
        tenant_id: The tenant ID for trial detection
        llm_provider_api_key: The API key of the LLM provider that will be used
        provider: The provider type, such as ``vertex_ai``
        custom_config: The provider's extra settings, which hold Vertex's credentials

    Raises:
        OnyxError: RATE_LIMITED (429) if the limit is exceeded
    """
    if not is_usage_limits_enabled():
        return

    if not is_onyx_managed_provider(provider, llm_provider_api_key, custom_config):
        return

    check_usage_and_raise(
        db_session=db_session,
        usage_type=UsageType.LLM_COST,
        tenant_id=tenant_id,
        pending_amount=0,  # We check current usage, not pending
    )


def _measure_and_check(
    db_session: Session,
    usage_type: UsageType,
    allowance: Allowance,
    limit: int,
    pending_amount: float | int,
    tenant_id: str,
    user_id: UUID | None,
) -> None:
    """Read the current usage. Raise ``UsageLimitExceededError`` if usage plus
    ``pending_amount`` is more than ``limit``."""
    if allowance.measure == LimitMeasure.DERIVED:
        used = _derived_usage(db_session, usage_type, user_id)
        if used + pending_amount > limit:
            raise UsageLimitExceededError(
                usage_type=usage_type,
                current=used + pending_amount,
                limit=float(limit),
            )
        return
    if allowance.measure == LimitMeasure.COUNTER:
        if allowance.window is None:
            raise RuntimeError(f"The {usage_type.value} counter has no period set")
        check_usage_limit(
            db_session=db_session,
            usage_type=usage_type,
            limit=limit,
            pending_amount=pending_amount,
            period=period_for(allowance.window, tenant_id),
        )
        return
    raise NotImplementedError(f"No measurement for {allowance.measure}")


def _derived_usage(
    db_session: Session, usage_type: UsageType, user_id: UUID | None
) -> int:
    """The current usage of a derived limit, counted from existing rows."""
    if usage_type == UsageType.IMAGE_GENERATIONS:
        if user_id is None:
            raise RuntimeError("A per-user image count needs the user")
        return tenant_usage_db.count_generated_images(db_session, user_id)
    if usage_type == UsageType.MESSAGES:
        if user_id is None:
            raise RuntimeError("A per-user message count needs the user")
        return tenant_usage_db.count_user_messages(db_session, user_id)
    if usage_type == UsageType.DEEP_RESEARCH_RUNS:
        if user_id is None:
            raise RuntimeError("A per-user deep research count needs the user")
        return tenant_usage_db.count_deep_research_runs(db_session, user_id)
    if usage_type == UsageType.CONNECTORS:
        return tenant_usage_db.count_connectors(db_session)
    if usage_type == UsageType.STORAGE_BYTES:
        return tenant_usage_db.count_stored_upload_bytes(db_session)
    if usage_type == UsageType.MCP_SERVERS:
        return tenant_usage_db.count_mcp_servers(db_session)
    if usage_type == UsageType.CUSTOM_APIS:
        return tenant_usage_db.count_custom_apis(db_session)
    if usage_type == UsageType.USERS:
        return len(_team_people(db_session, get_current_tenant_id()))
    raise NotImplementedError(f"No derived count for {usage_type.value}")


def _team_people(db_session: Session, tenant_id: str) -> set[str]:
    """Everyone who takes a place on the team: users, pending invites, and
    (on multi-tenant) members who have not signed in yet."""
    users = {email.lower() for email in get_live_user_emails(db_session)}
    invited = {email.lower() for email in get_invited_users()}
    mapped: set[str] = (
        fetch_ee_implementation_or_noop(
            "onyx.db.user_tenant_mapping", "get_tenant_mapping_emails", set()
        )(tenant_id)
        if MULTI_TENANT
        else set()
    )
    return users | invited | mapped


def _refusal_detail(
    usage_type: UsageType, policy: LimitPolicy, e: UsageLimitExceededError
) -> str:
    """The sentence the user reads. It is the same on every surface: the chat
    and Craft banners, a connector run stopped by the chunk cap, a Slack
    thread and API clients. It names no date and shows no number: it says in
    words when the limit opens again."""
    if policy.name is LimitPolicyName.PLAYGROUND:
        return _playground_refusal_detail(usage_type, e)
    user_type = "trial" if policy.name is LimitPolicyName.CLOUD_TRIAL else "paid"
    if usage_type == UsageType.LLM_COST:
        return (
            f"LLM usage limit exceeded for {user_type} account. "
            f"Current cost: ${e.current / 100:.2f}, "
            f"Limit: ${e.limit / 100:.2f} per week. "
            "Please use your own LLM API key, upgrade your plan,"
            " or wait for the next billing period (1 week)."
        )
    if usage_type == UsageType.CHUNKS_INDEXED:
        return (
            f"Document indexing limit exceeded for {user_type} account. "
            f"Indexed: {int(e.current)} chunks, Limit: {int(e.limit)} per week. "
            "Please upgrade your plan or wait for the next billing period."
        )
    if usage_type == UsageType.API_CALLS:
        if user_type == "trial" and e.limit == 0:
            return "API access is not available on trial accounts. Please upgrade to a paid plan to use the API and chat widget."
        return (
            f"API call limit exceeded for {user_type} account. "
            f"Calls: {int(e.current)}, Limit: {int(e.limit)} per week. "
            "Please upgrade your plan or wait for the next billing period."
        )
    return (
        f"Non-streaming API call limit exceeded for {user_type} account. "
        f"Calls: {int(e.current)}, Limit: {int(e.limit)} per week. "
        "Please upgrade your plan or wait for the next billing period."
    )


def _playground_refusal_detail(
    usage_type: UsageType, e: UsageLimitExceededError
) -> str:
    """Playground plan, section 13, "The messages when a limit fires". Each
    carries "talk to sales"; the chat banner adds that it is a playground limit
    and that the user's own Onyx has none. The chat limits show no numbers;
    the data caps do, since those are shown before they are hit and their
    refusals appear as plain toasts."""
    if usage_type == UsageType.LLM_COST:
        return (
            "Your team has used this trial week's allowance. Your messages are "
            "not lost: chat opens again when the next trial week starts, or "
            "talk to sales to lift it now."
        )
    if usage_type == UsageType.CHUNKS_INDEXED:
        return (
            "Your team has used the playground's indexing allowance for this "
            "trial. What is already indexed stays searchable. Talk to sales to "
            "raise it."
        )
    if usage_type == UsageType.IMAGE_GENERATIONS:
        return (
            "You have used your image allowance for this trial. "
            "Talk to sales to raise the limit."
        )
    if usage_type == UsageType.MESSAGES:
        return (
            "You've reached the playground's message limit for this trial. "
            "Talk to sales to raise it."
        )
    if usage_type == UsageType.DEEP_RESEARCH_RUNS:
        return (
            "You've reached the playground's deep research limit for this "
            "trial. Talk to sales to raise it."
        )
    if usage_type == UsageType.CONNECTORS:
        return (
            f"Your team has reached the playground's limit of {int(e.limit)} "
            "connectors. Remove one, or talk to sales to raise it."
        )
    if usage_type == UsageType.MCP_SERVERS:
        return (
            f"Your team has reached the playground's limit of {int(e.limit)} "
            "MCP servers. Your own Onyx has no such limit. Remove one, or talk to "
            "sales to raise it."
        )
    if usage_type == UsageType.CUSTOM_APIS:
        return (
            f"Your team has reached the playground's limit of {int(e.limit)} "
            "custom APIs. Your own Onyx has no such limit. Remove one, or talk to "
            "sales to raise it."
        )
    if usage_type == UsageType.STORAGE_BYTES:
        return (
            f"Your team has used the playground's {e.limit / _BYTES_PER_GB:g} GB "
            "of file storage. Delete files, or talk to sales to raise it."
        )
    if usage_type == UsageType.USERS:
        return (
            f"Your team has reached the playground's limit of {int(e.limit)} "
            "people, pending invites included. Your own Onyx has no such limit. "
            "Remove a user or cancel an invite, or talk to sales to raise it."
        )
    return (
        f"You have reached the playground's {usage_type.value.replace('_', ' ')} "
        "limit for this trial. Talk to sales to raise it."
    )


def _refusal_fields(
    usage_type: UsageType,
    allowance: Allowance,
    policy: LimitPolicy,
    reset_at: datetime | None,
) -> dict[str, object]:
    """The machine-readable part of the 429 body, next to ``detail``. The chat
    banner adds the sales link when ``policy`` is the playground's; ``reset_at``
    is for API clients, with the Retry-After header. The token budget 429
    (query_and_chat/token_limit.py) uses the same keys."""
    fields: dict[str, object] = {
        "limit_type": usage_type.value,
        "scope": allowance.scope.value,
        "policy": policy.name.value,
    }
    if reset_at is not None:
        fields["reset_at"] = reset_at.isoformat()
        fields["retry_after_seconds"] = _seconds_until(reset_at)
    return fields


def _seconds_until(moment: datetime) -> int:
    return max(1, ceil((moment - datetime.now(timezone.utc)).total_seconds()))


# A first refusal is remembered until its period ends. A whole-trial limit has
# no end, so its key outlives any trial (14 days, plus the read-only week).
_LIMIT_ENTERED_KEY_PREFIX = "usage_limit_entered"
_WHOLE_TRIAL_ENTERED_TTL_SECONDS = 30 * 24 * 3600


def _record_refusal(
    usage_type: UsageType,
    allowance: Allowance,
    policy: LimitPolicy,
    tenant_id: str,
    user_id: UUID | None,
    e: UsageLimitExceededError,
    reset_at: datetime | None,
) -> None:
    """Playground only: one analytics event per refusal, and one more the first
    time this tenant, or this user for a per-user limit, is refused in the
    period. The second counts who hit a limit without counting retries, which
    the watch and tune work (ENG-4756) reads. The 429 itself is logged by the
    error handler, so there is no log line here. The events are sent on the
    request, like every other product event."""
    if policy.name is not LimitPolicyName.PLAYGROUND:
        return
    properties: dict[str, Any] = {
        "policy": policy.name.value,
        "limit_type": usage_type.value,
        "scope": allowance.scope.value,
        "used": e.current,
        "allowed": e.limit,
        "reset_at": reset_at.isoformat() if reset_at is not None else None,
    }
    distinct_id = str(user_id) if user_id is not None else tenant_id
    mt_cloud_telemetry(
        tenant_id, distinct_id, MilestoneRecordType.USAGE_LIMIT_REFUSED, properties
    )
    if _first_refusal_in_period(tenant_id, usage_type, allowance, user_id, e.period):
        mt_cloud_telemetry(
            tenant_id,
            distinct_id,
            MilestoneRecordType.USAGE_LIMIT_ENTERED,
            properties,
        )


def _first_refusal_in_period(
    tenant_id: str,
    usage_type: UsageType,
    allowance: Allowance,
    user_id: UUID | None,
    period: UsagePeriod | None,
) -> bool:
    """Set-if-missing on a key that lives until the period ends, so only the
    first refusal in a period returns True. A cache outage is logged and
    counts as not the first: the refusal itself is never held up."""
    subject = (
        str(user_id)
        if allowance.scope == LimitScope.USER and user_id is not None
        else "tenant"
    )
    start = period.start.isoformat() if period is not None else "trial"
    key = f"{_LIMIT_ENTERED_KEY_PREFIX}:{usage_type.value}:{subject}:{start}"
    ttl = _WHOLE_TRIAL_ENTERED_TTL_SECONDS
    if period is not None and period.end is not None:
        ttl = _seconds_until(period.end)
    try:
        return get_cache_backend(tenant_id=tenant_id).set_if_absent(key, "1", ex=ttl)
    except Exception:
        logger.warning(
            "Could not record the first refusal of %s for tenant %s",
            usage_type.value,
            tenant_id,
            exc_info=True,
        )
        return False


def check_usage_and_raise(
    db_session: Session,
    usage_type: UsageType,
    tenant_id: str,
    pending_amount: float | int = 0,
    user_id: UUID | None = None,
) -> None:
    """
    The one enforcement path. Resolves the limit's allowed value, reads its
    usage the way its policy's allowance says, and raises a 429 when usage plus
    ``pending_amount`` is over the line.

    Args:
        db_session: Database session for the tenant
        usage_type: Type of usage to check
        tenant_id: The tenant ID for trial detection
        pending_amount: Amount about to be used
        user_id: The user, for a limit that counts each user's own usage

    Raises:
        OnyxError: RATE_LIMITED (429) if the limit is exceeded
    """
    # A type no plan in force limits needs no billing lookup or query.
    if not is_usage_type_limited(usage_type):
        return

    # Playground tenants have no billing plan, so do not look it up.
    is_trial = True if IS_PLAYGROUND else is_tenant_on_trial_fn(tenant_id)
    policy = policy_for_plan(is_trial)
    allowance = policy.allowances.get(usage_type)
    if allowance is None:
        return
    if allowance.scope == LimitScope.USER and user_id is None:
        # Nobody to count for, such as a bot with no Onyx user. The tenant's
        # spend limit still applies.
        return
    limit = get_limit_for_usage_type(usage_type, is_trial, tenant_id)
    logger.debug("Checking usage limit for %s.%s: %s", usage_type, is_trial, limit)

    # NO_LIMIT means this tenant has unlimited usage for this type
    if limit == NO_LIMIT:
        return

    try:
        _measure_and_check(
            db_session,
            usage_type,
            allowance,
            limit,
            pending_amount,
            tenant_id,
            user_id,
        )
    except UsageLimitExceededError as e:
        _raise_refusal(usage_type, allowance, policy, tenant_id, user_id, e)


def _raise_refusal(
    usage_type: UsageType,
    allowance: Allowance,
    policy: LimitPolicy,
    tenant_id: str,
    user_id: UUID | None,
    e: UsageLimitExceededError,
) -> NoReturn:
    reset_at = e.period.end if e.period is not None else None
    _record_refusal(usage_type, allowance, policy, tenant_id, user_id, e, reset_at)
    raise OnyxError(
        OnyxErrorCode.RATE_LIMITED,
        _refusal_detail(usage_type, policy, e),
        extra=_refusal_fields(usage_type, allowance, policy, reset_at),
        headers=(
            {"Retry-After": str(_seconds_until(reset_at))}
            if reset_at is not None
            else None
        ),
    )


def refuse_usage(
    usage_type: UsageType,
    e: UsageLimitExceededError,
    tenant_id: str,
    user_id: UUID | None = None,
) -> NoReturn:
    """Turn a limit error raised inside a write into the same 429 that
    ``check_usage_and_raise`` gives, with the plan's sentence, the body
    fields and the playground's events."""
    is_trial = True if IS_PLAYGROUND else is_tenant_on_trial_fn(tenant_id)
    policy = policy_for_plan(is_trial)
    allowance = policy.allowances.get(usage_type)
    if allowance is None:
        raise RuntimeError(f"{policy.name.value} does not limit {usage_type.value}")
    _raise_refusal(usage_type, allowance, policy, tenant_id, user_id, e)


def check_storage_limit(tenant_id: str, pending_bytes: int) -> None:
    """On the playground, refuse an upload that would take the tenant's stored
    uploads past its storage limit, before anything is saved. The check takes
    no lock, so an upload never waits for another: uploads at the same moment
    can each pass and together end over the limit by up to the sum of their
    sizes, which the limit accepts."""
    if not IS_PLAYGROUND:
        return
    with get_session_with_current_tenant() as db_session:
        check_usage_and_raise(
            db_session=db_session,
            usage_type=UsageType.STORAGE_BYTES,
            tenant_id=tenant_id,
            pending_amount=pending_bytes,
        )


def check_integration_cap(
    db_session: Session, tenant_id: str, usage_type: UsageType
) -> None:
    """On the playground, refuse the MCP server or custom API an admin has
    just added, flushed but not committed, when it takes the tenant past its
    cap. Takes the tenant's integration lock in ``db_session``'s transaction
    and counts there, the new row included, so the caller must commit in the
    same transaction: two admins adding the last one at once count one after
    the other."""
    if not IS_PLAYGROUND:
        return
    tenant_usage_db.lock_tenant_integrations(db_session, tenant_id)
    check_usage_and_raise(
        db_session=db_session,
        usage_type=usage_type,
        tenant_id=tenant_id,
    )


def _email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower()


def check_team_invites(
    db_session: Session, tenant_id: str, inviter_email: str, emails: list[str]
) -> None:
    """On the playground, refuse the invites if any address is personal or
    on another domain than the inviter's, or if the team would go over its
    cap. Either all the invites pass or none do."""
    if not IS_PLAYGROUND or not emails:
        return
    team_domain = _email_domain(inviter_email)
    for email in emails:
        if is_free_mail_email(email):
            raise OnyxError(
                OnyxErrorCode.PLAYGROUND_RESTRICTED,
                f"{email} is a personal address. On the playground, invites go "
                f"only to work addresses on {team_domain}. Your own Onyx has no "
                "such limit. Talk to sales to invite anyone.",
            )
        if _email_domain(email) != team_domain:
            raise OnyxError(
                OnyxErrorCode.PLAYGROUND_RESTRICTED,
                f"{email} is not on {team_domain}. On the playground, a team is "
                f"one company, so invites go only to {team_domain}. Your own Onyx "
                "has no such limit. Talk to sales to invite anyone.",
            )
    new_people = {email.lower() for email in emails} - _team_people(
        db_session, tenant_id
    )
    if not new_people:
        return
    check_usage_and_raise(
        db_session=db_session,
        usage_type=UsageType.USERS,
        tenant_id=tenant_id,
        pending_amount=len(new_people),
    )


_TEAM_ADMISSION_LOCK_KEY = "usage_limits:team_admission:lock"
# Long enough for one invite batch to finish.
_TEAM_ADMISSION_LEASE_SECONDS = 120
_TEAM_ADMISSION_WAIT_SECONDS = 30


@contextmanager
def team_admission(tenant_id: str) -> Iterator[None]:
    """On the playground, let only one invite, approval, accept or cancel
    change a team at a time, so two of them cannot both take the last place.

    If the lock stays busy, the request is refused. If the cache is down,
    the request runs without the lock."""
    if not IS_PLAYGROUND:
        yield
        return
    lock: CacheLock | None
    try:
        lock = get_cache_backend(tenant_id=tenant_id).lock(
            _TEAM_ADMISSION_LOCK_KEY, timeout=_TEAM_ADMISSION_LEASE_SECONDS
        )
        if not lock.acquire(
            blocking=True, blocking_timeout=_TEAM_ADMISSION_WAIT_SECONDS
        ):
            raise OnyxError(
                OnyxErrorCode.CONFLICT,
                "Another invite for your team is still being saved. Try again "
                "in a moment.",
            )
    except CACHE_TRANSIENT_ERRORS as e:
        logger.warning(
            "Team admission lock unavailable for tenant %s, admitting unlocked: %s",
            tenant_id,
            e,
        )
        lock = None
    try:
        yield
    finally:
        if lock is not None:
            try:
                if lock.owned():
                    lock.release()
            except CACHE_TRANSIENT_ERRORS as e:
                logger.warning(
                    "Team admission lock release failed for tenant %s: %s",
                    tenant_id,
                    e,
                )
