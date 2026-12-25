"""Admin API for spending limits, shaped like the admin page's cards: the
workspace pool, the workspace per-user default, and each group's pool and
per-member allowance. Limits are created, changed and deleted one at a time;
a card is only turned on or off as a whole."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import cast
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ee.onyx.db.token_limit import (
    create_token_rate_limit,
    delete_group_token_rate_limits,
    delete_token_rate_limit,
    fetch_card_token_rate_limits,
    fetch_groups_with_token_rate_limits,
    fetch_token_rate_limit,
    fetch_token_rate_limits_by_card,
    fetch_unpriced_model_ids,
    reset_token_rate_limit_usage,
    set_card_enabled,
    update_token_rate_limit,
)
from ee.onyx.server.spending_limits.models import (
    EffectiveSpendingLimit,
    EffectiveSpendingLimitsResponse,
    GroupSpendingLimits,
    GroupSpendingLimitsResponse,
    SpendingLimitCard,
    SpendingLimitCardUpdate,
    SpendingLimitExpectation,
    SpendingLimitRequest,
    SpendingLimitsResponse,
    SpendingLimitUpdate,
    SpendingLimitView,
)
from onyx.auth.permissions import (
    has_global_permission,
    request_token_allows,
    require_permission,
)
from onyx.auth.scoped_permissions import (
    assert_global,
    assert_manages_group,
    assert_within_scope,
    manages_group,
)
from onyx.configs.constants import (
    PUBLIC_API_TAGS,
    TokenRateLimitAction,
    TokenRateLimitScope,
)
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.llm import (
    can_user_access_llm_provider,
    fetch_existing_llm_providers,
    fetch_user_group_ids,
)
from onyx.db.models import TokenRateLimit, User
from onyx.db.token_limit import (
    LimitCard,
    UsageBaseline,
    fetch_model_configuration_labels,
    fetch_pool_usage_baselines,
    fetch_token_rate_limits_applying_to_user,
    usage_baseline,
)
from onyx.db.user_group import assert_group_config_is_editable
from onyx.db.user_usage import (
    COST_MICROS_PER_CENT,
    ModelUsageBucket,
    cost_micros,
    get_model_usage_buckets_since,
    get_period_window_reset,
    period_fetch_cutoff,
    sum_limit_usage,
)
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.playground import PlaygroundRestrictedFeature, restrict_in_playground
from onyx.server.query_and_chat.token_limit import (
    BudgetWindow,
    budget_windows,
    invalidate_any_rate_limit_exists_cache,
    is_shared_spend_principal,
    resolve_member_allowance,
)

router = APIRouter(
    prefix="/admin/spending-limits",
    tags=PUBLIC_API_TAGS,
    dependencies=[
        Depends(restrict_in_playground(PlaygroundRestrictedFeature.SPENDING_LIMITS))
    ],
)


def _model_labels(
    db_session: Session, limits: Sequence[TokenRateLimit]
) -> dict[int, tuple[str, str]]:
    return fetch_model_configuration_labels(
        db_session,
        {model_id for limit in limits for model_id in limit.model_ids},
    )


def _qualified_model_names(
    labels: dict[int, tuple[str, str]], model_ids: tuple[int, ...]
) -> list[str]:
    return [
        " · ".join(labels[model_id]) if model_id in labels else str(model_id)
        for model_id in model_ids
    ]


def _pool_usage(
    limit: TokenRateLimit,
    usage: Sequence[ModelUsageBucket],
    baseline: UsageBaseline,
    now: datetime,
) -> tuple[int, float]:
    """Tokens and cents that count toward the pool limit this period."""
    model_ids = limit.model_ids
    tokens: dict[datetime, float] = defaultdict(float)
    cost_cents: dict[datetime, float] = defaultdict(float)
    for bucket in usage:
        if model_ids and bucket.model_configuration_id not in model_ids:
            continue
        tokens[bucket.window_start] += bucket.tokens
        cost_cents[bucket.window_start] += cost_micros(bucket.cost_cents)
    return int(
        sum_limit_usage(
            list(tokens.items()),
            now,
            limit.period,
            limit.usage_reset_at,
            baseline.tokens,
        )
    ), (
        sum_limit_usage(
            list(cost_cents.items()),
            now,
            limit.period,
            limit.usage_reset_at,
            cost_micros(baseline.cost_cents),
        )
        / COST_MICROS_PER_CENT
    )


def _read_pool_usage(
    db_session: Session, limits: Sequence[TokenRateLimit], now: datetime
) -> dict[int, tuple[int, float]]:
    """`_pool_usage` of each pool limit, by limit id, from one usage query for
    the workspace pool and one for every group pool."""
    baselines = fetch_pool_usage_baselines(db_session, limits)
    workspace = [limit for limit in limits if limit.user_group_id is None]
    grouped = [limit for limit in limits if limit.user_group_id is not None]
    pool_group_ids = [
        group_id
        for group_id in {limit.user_group_id for limit in limits}
        if group_id is not None
    ]

    used: dict[int, tuple[int, float]] = {}
    for pools, group_ids in ((workspace, None), (grouped, pool_group_ids)):
        if not pools:
            continue
        every_model = any(not limit.model_ids for limit in pools)
        usage = get_model_usage_buckets_since(
            db_session,
            period_fetch_cutoff(now, pools),
            None
            if every_model
            else sorted({model_id for limit in pools for model_id in limit.model_ids}),
            user_group_ids=group_ids,
        )
        for limit in pools:
            used[limit.id] = _pool_usage(
                limit,
                usage.get(limit.user_group_id, []),
                usage_baseline(limit, baselines),
                now,
            )
    return used


def _shown_limits(
    all_limits: Sequence[TokenRateLimit],
) -> tuple[bool, Sequence[TokenRateLimit]]:
    """One switch per card. Any enabled row makes the card enabled and hides
    disabled leftovers; a card with no rows reads as enabled."""
    enabled_limits = [limit for limit in all_limits if limit.enabled]
    enabled = bool(enabled_limits) or not all_limits
    return enabled, enabled_limits if enabled else all_limits


def _usage_sources(limits: Sequence[TokenRateLimit]) -> dict[int, TokenRateLimit]:
    """The limit whose usage each limit of a card shows, by limit id."""

    # A model row whose last model a removal just deleted has no models; it
    # is not the all-models row, as in enforcement.
    def emptied(limit: TokenRateLimit) -> bool:
        return limit.all_models is False and not limit.model_ids

    # A percentage alert counts its BLOCK limit's usage, from that limit's
    # reset, as enforcement does.
    blocks = {
        (limit.model_ids, limit.period): limit
        for limit in limits
        if limit.action == TokenRateLimitAction.BLOCK and not emptied(limit)
    }
    sources: dict[int, TokenRateLimit] = {}
    for limit in limits:
        source = (
            limit
            if limit.threshold_percent is None
            else blocks.get((limit.model_ids, limit.period))
        )
        if source is not None and not emptied(limit):
            sources[limit.id] = source
    return sources


def _cards(
    db_session: Session, limits_by_card: Mapping[LimitCard, Sequence[TokenRateLimit]]
) -> dict[LimitCard, SpendingLimitCard]:
    """Each card from its rows. The labels and the usage are read once for all
    the cards."""
    shown = {card: _shown_limits(rows) for card, rows in limits_by_card.items()}
    names = _model_labels(
        db_session, [limit for _, limits in shown.values() for limit in limits]
    )
    now = datetime.now(timezone.utc)
    sources: dict[int, TokenRateLimit] = {}
    for (scope, _), (_, limits) in shown.items():
        if scope in (TokenRateLimitScope.GLOBAL, TokenRateLimitScope.USER_GROUP):
            sources.update(_usage_sources(limits))
    used = _read_pool_usage(
        db_session,
        list({source.id: source for source in sources.values()}.values()),
        now,
    )

    def view(limit: TokenRateLimit) -> SpendingLimitView:
        source = sources.get(limit.id)
        used_tokens, used_cost_cents = used[source.id] if source else (None, None)
        return SpendingLimitView(
            id=limit.id,
            model_configuration_ids=list(limit.model_ids),
            model_names=_qualified_model_names(names, limit.model_ids),
            period=limit.period,
            token_budget=limit.token_budget,
            cost_budget_cents=limit.cost_budget_cents,
            action=limit.action,
            threshold_percent=limit.threshold_percent,
            reset_at=get_period_window_reset(now, limit.period),
            used_tokens=used_tokens,
            used_cost_cents=used_cost_cents,
        )

    return {
        card: SpendingLimitCard(
            enabled=enabled, limits=[view(limit) for limit in limits]
        )
        for card, (enabled, limits) in shown.items()
    }


def _card(
    db_session: Session,
    scope: TokenRateLimitScope,
    user_group_id: int | None = None,
) -> SpendingLimitCard:
    card = (scope, user_group_id)
    limits = fetch_card_token_rate_limits(db_session, scope, user_group_id)
    return _cards(db_session, {card: limits})[card]


def _authorize_group_write(user: User, db_session: Session, group_id: int) -> None:
    # Spending limits have no privacy dimension, so is_non_public=True.
    assert_within_scope(
        user,
        db_session,
        permission=Permission.MANAGE_USER_GROUPS,
        current_group_ids=[group_id],
        requested_group_ids=[group_id],
        is_non_public=True,
    )
    assert_group_config_is_editable(db_session, group_id, "set spending limits on")


"""
Read
"""


@router.get("")
def get_spending_limits(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitsResponse:
    groups = fetch_groups_with_token_rate_limits(db_session)
    keys: list[LimitCard] = [
        (TokenRateLimitScope.GLOBAL, None),
        (TokenRateLimitScope.USER, None),
    ]
    for group in groups:
        keys.append((TokenRateLimitScope.USER_GROUP, group.id))
        keys.append((TokenRateLimitScope.USER_GROUP_MEMBER, group.id))
    limits = fetch_token_rate_limits_by_card(db_session)
    cards = _cards(db_session, {key: limits.get(key, []) for key in keys})
    return SpendingLimitsResponse(
        workspace_pool=cards[(TokenRateLimitScope.GLOBAL, None)],
        workspace_per_user=cards[(TokenRateLimitScope.USER, None)],
        groups=[
            GroupSpendingLimits(
                user_group_id=group.id,
                group_name=group.name,
                member_count=group.member_count,
                pool=cards[(TokenRateLimitScope.USER_GROUP, group.id)],
                per_member=cards[(TokenRateLimitScope.USER_GROUP_MEMBER, group.id)],
            )
            for group in groups
        ],
        unpriced_model_configuration_ids=fetch_unpriced_model_ids(db_session),
    )


@router.get("/groups/{group_id}")
def get_group_spending_limits(
    group_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_USER_GROUPS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> GroupSpendingLimitsResponse:
    assert_manages_group(user, db_session, group_id=group_id)
    return GroupSpendingLimitsResponse(
        pool=_card(db_session, TokenRateLimitScope.USER_GROUP, group_id),
        per_member=_card(db_session, TokenRateLimitScope.USER_GROUP_MEMBER, group_id),
        unpriced_model_configuration_ids=fetch_unpriced_model_ids(
            db_session, _visible_provider_ids(user, db_session)
        ),
    )


def _visible_provider_ids(user: User, db_session: Session) -> list[int]:
    """The providers the caller can use, as the model list the page shows:
    a group manager learns nothing about other providers' models."""
    can_manage_llms = has_global_permission(user, Permission.MANAGE_LLMS)
    group_ids = set() if can_manage_llms else fetch_user_group_ids(db_session, user)
    return [
        provider.id
        for provider in fetch_existing_llm_providers(
            db_session, [], include_model_configurations=False
        )
        if can_user_access_llm_provider(
            provider, group_ids, persona=None, can_manage_llms=can_manage_llms
        )
    ]


"""
Write: one limit at a time, by id; a card's on/off on the card.
"""


def _authorized_limit(user: User, db_session: Session, limit_id: int) -> TokenRateLimit:
    """The limit, if the caller may change it. A group manager may change
    their group's pool. Every other card needs a full admin, by user and by
    token: a per-member allowance applies to the manager too. A limit the
    caller cannot see is a 404, as a missing one is."""
    limit = fetch_token_rate_limit(db_session, limit_id)
    visible = limit is not None and (
        has_global_permission(user, Permission.FULL_ADMIN_PANEL_ACCESS)
        or (
            limit.user_group_id is not None
            and manages_group(user, db_session, group_id=limit.user_group_id)
        )
    )
    if limit is None or not visible:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, f"Spending limit {limit_id} not found")
    if limit.scope == TokenRateLimitScope.USER_GROUP and limit.user_group_id:
        _authorize_group_write(user, db_session, limit.user_group_id)
        return limit
    assert_global(user, permission=Permission.FULL_ADMIN_PANEL_ACCESS)
    if not request_token_allows(Permission.FULL_ADMIN_PANEL_ACCESS):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "This token cannot change workspace or per-member limits.",
        )
    if limit.user_group_id is not None:
        assert_group_config_is_editable(
            db_session, limit.user_group_id, "set spending limits on"
        )
    return limit


def _created(
    db_session: Session,
    scope: TokenRateLimitScope,
    user_group_id: int | None,
    request: SpendingLimitRequest,
) -> SpendingLimitCard:
    create_token_rate_limit(db_session, scope, user_group_id, request)
    invalidate_any_rate_limit_exists_cache()
    return _card(db_session, scope, user_group_id)


def _toggled(
    db_session: Session,
    scope: TokenRateLimitScope,
    user_group_id: int | None,
    update: SpendingLimitCardUpdate,
) -> SpendingLimitCard:
    set_card_enabled(db_session, scope, user_group_id, update.enabled)
    invalidate_any_rate_limit_exists_cache()
    return _card(db_session, scope, user_group_id)


@router.post("/workspace/pool/limits")
def create_workspace_pool_limit(
    request: SpendingLimitRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    return _created(db_session, TokenRateLimitScope.GLOBAL, None, request)


@router.post("/workspace/per-user/limits")
def create_workspace_per_user_limit(
    request: SpendingLimitRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    return _created(db_session, TokenRateLimitScope.USER, None, request)


@router.post("/groups/{group_id}/pool/limits")
def create_group_pool_limit(
    group_id: int,
    request: SpendingLimitRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_USER_GROUPS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    _authorize_group_write(user, db_session, group_id)
    return _created(db_session, TokenRateLimitScope.USER_GROUP, group_id, request)


@router.post("/groups/{group_id}/per-member/limits")
def create_group_per_member_limit(
    group_id: int,
    request: SpendingLimitRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    assert_group_config_is_editable(db_session, group_id, "set spending limits on")
    return _created(
        db_session, TokenRateLimitScope.USER_GROUP_MEMBER, group_id, request
    )


@router.patch("/limits/{limit_id}")
def update_spending_limit(
    limit_id: int,
    request: SpendingLimitUpdate,
    user: User = Depends(
        require_permission(Permission.MANAGE_USER_GROUPS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    limit = _authorized_limit(user, db_session, limit_id)
    limit = update_token_rate_limit(db_session, limit_id, request, request.expected)
    invalidate_any_rate_limit_exists_cache()
    return _card(db_session, limit.scope, limit.user_group_id)


@router.delete("/limits/{limit_id}")
def delete_spending_limit(
    limit_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_USER_GROUPS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    limit = _authorized_limit(user, db_session, limit_id)
    scope, group_id = limit.scope, limit.user_group_id
    delete_token_rate_limit(db_session, limit_id)
    invalidate_any_rate_limit_exists_cache()
    return _card(db_session, scope, group_id)


@router.post("/limits/{limit_id}/reset-usage")
def reset_spending_limit_usage(
    limit_id: int,
    expectation: SpendingLimitExpectation | None = None,
    user: User = Depends(
        require_permission(Permission.MANAGE_USER_GROUPS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    """Count one limit's usage from now until its next reset. Usage rows stay,
    so history and exports are unchanged. The optional body names the period
    and models the caller saw; another change since is a conflict."""
    _authorized_limit(user, db_session, limit_id)
    limit = reset_token_rate_limit_usage(
        db_session,
        limit_id,
        datetime.now(timezone.utc),
        expectation.expected if expectation else None,
    )
    return _card(db_session, limit.scope, limit.user_group_id)


@router.patch("/workspace/pool")
def update_workspace_pool(
    update: SpendingLimitCardUpdate,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    return _toggled(db_session, TokenRateLimitScope.GLOBAL, None, update)


@router.patch("/workspace/per-user")
def update_workspace_per_user(
    update: SpendingLimitCardUpdate,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    return _toggled(db_session, TokenRateLimitScope.USER, None, update)


@router.patch("/groups/{group_id}/pool")
def update_group_pool(
    group_id: int,
    update: SpendingLimitCardUpdate,
    user: User = Depends(
        require_permission(Permission.MANAGE_USER_GROUPS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    _authorize_group_write(user, db_session, group_id)
    return _toggled(db_session, TokenRateLimitScope.USER_GROUP, group_id, update)


@router.patch("/groups/{group_id}/per-member")
def update_group_per_member(
    group_id: int,
    update: SpendingLimitCardUpdate,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    assert_group_config_is_editable(db_session, group_id, "set spending limits on")
    return _toggled(db_session, TokenRateLimitScope.USER_GROUP_MEMBER, group_id, update)


# Full admin only: it also removes per-member allowances.
@router.delete("/groups/{group_id}")
def delete_group_spending_limits(
    group_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    assert_group_config_is_editable(db_session, group_id, "set spending limits on")
    delete_group_token_rate_limits(db_session, group_id)
    invalidate_any_rate_limit_exists_cache()


"""
Effective limits
"""


@router.get("/users/{user_id}/effective")
def get_effective_spending_limits(
    user_id: UUID,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> EffectiveSpendingLimitsResponse:
    """The budgets one user is held to and where each comes from: the per-user
    allowance resolved per (model, period, unit), and the pools that apply."""
    target = fetch_user_by_id(db_session, user_id)
    if target is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "User not found")

    # Shared principals answer only to the workspace pool, as in enforcement.
    shared = is_shared_spend_principal(target)
    limits = [
        limit
        for limit in fetch_token_rate_limits_applying_to_user(db_session, user_id)
        if limit.action == TokenRateLimitAction.BLOCK
        and (not shared or limit.scope == TokenRateLimitScope.GLOBAL)
    ]
    labels = _model_labels(db_session, limits)
    groups = {
        group.id: group.name
        for group in fetch_groups_with_token_rate_limits(db_session)
    }

    def effective(
        window: BudgetWindow, scope: TokenRateLimitScope
    ) -> EffectiveSpendingLimit:
        ids = window.model_ids
        group_id = window.user_group_id
        return EffectiveSpendingLimit(
            model_configuration_ids=list(ids),
            model_names=_qualified_model_names(labels, ids),
            period=window.period,
            unit=window.unit,
            budget=window.budget,
            scope=scope,
            user_group_id=group_id,
            group_name=groups.get(group_id) if group_id is not None else None,
        )

    defaults = []
    members: dict[int, list[TokenRateLimit]] = defaultdict(list)
    pools = []
    for limit in limits:
        if limit.scope == TokenRateLimitScope.USER:
            defaults.append(limit)
        elif limit.scope == TokenRateLimitScope.USER_GROUP_MEMBER:
            members[cast(int, limit.user_group_id)].append(limit)
        else:
            pools.extend(
                effective(window, limit.scope)
                for window in budget_windows([limit], limit.user_group_id)
            )

    allowances = [
        effective(
            window,
            TokenRateLimitScope.USER_GROUP_MEMBER
            if window.user_group_id is not None
            else TokenRateLimitScope.USER,
        )
        for window in resolve_member_allowance(defaults, members)
    ]
    return EffectiveSpendingLimitsResponse(
        user_id=str(user_id), allowances=allowances, pools=pools
    )
