"""Admin API for spending limits, shaped like the admin page's cards: the
workspace pool, the workspace per-user default, and each group's pool and
per-member allowance. A PUT replaces every limit on one card."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import cast
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ee.onyx.db.token_limit import (
    delete_group_token_rate_limits,
    fetch_card_token_rate_limits,
    fetch_groups_with_token_rate_limits,
    fetch_model_configuration_labels,
    fetch_token_rate_limit,
    replace_card_token_rate_limits,
    reset_token_rate_limit_usage,
)
from ee.onyx.server.query_and_chat.token_limit import is_shared_spend_principal
from ee.onyx.server.spending_limits.models import (
    EffectiveSpendingLimit,
    EffectiveSpendingLimitsResponse,
    GroupSpendingLimitCards,
    GroupSpendingLimits,
    SpendingLimitCard,
    SpendingLimitCardRequest,
    SpendingLimitsResponse,
    SpendingLimitView,
)
from onyx.auth.permissions import require_permission
from onyx.auth.scoped_permissions import (
    assert_manages_group,
    assert_within_scope,
)
from onyx.configs.constants import (
    PUBLIC_API_TAGS,
    TokenRateLimitAction,
    TokenRateLimitScope,
)
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import TokenRateLimit, User
from onyx.db.token_limit import (
    fetch_pool_usage_baselines,
    fetch_token_rate_limits_applying_to_user,
    usage_baseline,
)
from onyx.db.user_group import assert_group_config_is_editable
from onyx.db.user_usage import (
    get_limit_usage_start,
    get_period_window_reset,
    get_pool_usage_buckets_since,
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
    db_session: Session, limit: TokenRateLimit, now: datetime
) -> tuple[int, float]:
    """Tokens and cents that count toward the pool limit this period."""
    usage = get_pool_usage_buckets_since(
        db_session,
        get_limit_usage_start(now, limit.period, limit.usage_reset_at),
        limit.model_ids or None,
        limit.user_group_id,
    )
    baseline = usage_baseline(limit, fetch_pool_usage_baselines(db_session, [limit]))
    tokens = sum_limit_usage(
        usage.tokens, now, limit.period, limit.usage_reset_at, baseline.tokens
    )
    cost_cents = sum_limit_usage(
        usage.cost_cents, now, limit.period, limit.usage_reset_at, baseline.cost_cents
    )
    return int(tokens), cost_cents


def _card(
    db_session: Session,
    scope: TokenRateLimitScope,
    user_group_id: int | None = None,
) -> SpendingLimitCard:
    all_limits = fetch_card_token_rate_limits(db_session, scope, user_group_id)
    # One switch per card. Any enabled row makes the card enabled and hides
    # disabled leftovers; a card with no rows reads as enabled.
    enabled_limits = [limit for limit in all_limits if limit.enabled]
    enabled = bool(enabled_limits) or not all_limits
    limits = enabled_limits if enabled else all_limits
    names = _model_labels(db_session, limits)
    now = datetime.now(timezone.utc)
    is_pool = scope in (TokenRateLimitScope.GLOBAL, TokenRateLimitScope.USER_GROUP)
    views: list[SpendingLimitView] = []
    for limit in limits:
        view = SpendingLimitView(
            id=limit.id,
            model_configuration_ids=list(limit.model_ids),
            model_names=_qualified_model_names(names, limit.model_ids),
            period=limit.period,
            model_configuration_id=limit.model_configuration_id,
            model_name=(
                names[limit.model_configuration_id][0]
                if limit.model_configuration_id is not None
                and limit.model_configuration_id in names
                else None
            ),
            token_budget=limit.token_budget,
            cost_budget_cents=limit.cost_budget_cents,
            action=limit.action,
            threshold_percent=limit.threshold_percent,
            reset_at=get_period_window_reset(now, limit.period),
        )
        if is_pool:
            view.used_tokens, view.used_cost_cents = _pool_usage(db_session, limit, now)
        views.append(view)
    return SpendingLimitCard(enabled=enabled, limits=views)


def _replace_card(
    db_session: Session,
    scope: TokenRateLimitScope,
    user_group_id: int | None,
    card: SpendingLimitCardRequest,
) -> SpendingLimitCard:
    replace_card_token_rate_limits(
        db_session, scope, user_group_id, card.enabled, card.limits
    )
    invalidate_any_rate_limit_exists_cache()
    return _card(db_session, scope, user_group_id)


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
    return SpendingLimitsResponse(
        workspace_pool=_card(db_session, TokenRateLimitScope.GLOBAL),
        workspace_per_user=_card(db_session, TokenRateLimitScope.USER),
        # TODO(evan-onyx): each group card runs its own row and usage queries;
        # batch them across groups if group counts grow.
        groups=[
            GroupSpendingLimits(
                user_group_id=group.id,
                group_name=group.name,
                member_count=group.member_count,
                pool=_card(db_session, TokenRateLimitScope.USER_GROUP, group.id),
                per_member=_card(
                    db_session, TokenRateLimitScope.USER_GROUP_MEMBER, group.id
                ),
            )
            for group in fetch_groups_with_token_rate_limits(db_session)
        ],
    )


@router.get("/groups/{group_id}")
def get_group_spending_limits(
    group_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_USER_GROUPS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> GroupSpendingLimitCards:
    assert_manages_group(user, db_session, group_id=group_id)
    return GroupSpendingLimitCards(
        pool=_card(db_session, TokenRateLimitScope.USER_GROUP, group_id),
        per_member=_card(db_session, TokenRateLimitScope.USER_GROUP_MEMBER, group_id),
    )


"""
Write
"""


@router.put("/workspace/pool")
def put_workspace_pool(
    card: SpendingLimitCardRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    return _replace_card(db_session, TokenRateLimitScope.GLOBAL, None, card)


@router.put("/workspace/per-user")
def put_workspace_per_user(
    card: SpendingLimitCardRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    return _replace_card(db_session, TokenRateLimitScope.USER, None, card)


@router.put("/groups/{group_id}/pool")
def put_group_pool(
    group_id: int,
    card: SpendingLimitCardRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_USER_GROUPS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    _authorize_group_write(user, db_session, group_id)
    return _replace_card(db_session, TokenRateLimitScope.USER_GROUP, group_id, card)


# Full admin only: a group allowance beats the workspace per-user default in
# both directions, so a scoped manager could lift their own limit with it.
@router.put("/groups/{group_id}/per-member")
def put_group_per_member(
    group_id: int,
    card: SpendingLimitCardRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    assert_group_config_is_editable(db_session, group_id, "set spending limits on")
    return _replace_card(
        db_session, TokenRateLimitScope.USER_GROUP_MEMBER, group_id, card
    )


# Full admin only: it also removes per-member allowances (see above). A scoped
# manager clears their group's pool with an empty pool PUT.
@router.delete("/groups/{group_id}")
def delete_group_spending_limits(
    group_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    assert_group_config_is_editable(db_session, group_id, "set spending limits on")
    delete_group_token_rate_limits(db_session, group_id)
    invalidate_any_rate_limit_exists_cache()


def _reset_usage(db_session: Session, limit: TokenRateLimit) -> SpendingLimitCard:
    scope, group_id = limit.scope, limit.user_group_id
    reset_token_rate_limit_usage(db_session, limit, datetime.now(timezone.utc))
    return _card(db_session, scope, group_id)


@router.post("/groups/{group_id}/pool/limits/{limit_id}/reset-usage")
def reset_group_pool_limit_usage(
    group_id: int,
    limit_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_USER_GROUPS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    """Count one group pool limit's usage from now until its next reset.
    Usage rows stay, so history and exports are unchanged."""
    _authorize_group_write(user, db_session, group_id)
    limit = fetch_token_rate_limit(db_session, limit_id)
    if (
        limit is None
        or limit.scope != TokenRateLimitScope.USER_GROUP
        or limit.user_group_id != group_id
    ):
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND,
            f"Spending limit {limit_id} not found in group {group_id}'s pool",
        )
    return _reset_usage(db_session, limit)


@router.post("/limits/{limit_id}/reset-usage")
def reset_spending_limit_usage(
    limit_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SpendingLimitCard:
    """Count any limit's usage from now until its next reset. Group managers
    use the group pool route."""
    limit = fetch_token_rate_limit(db_session, limit_id)
    if limit is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, f"Spending limit {limit_id} not found")
    return _reset_usage(db_session, limit)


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
        model_id = ids[0] if len(ids) == 1 else None
        group_id = window.user_group_id
        return EffectiveSpendingLimit(
            model_configuration_ids=list(ids),
            model_names=_qualified_model_names(labels, ids),
            model_configuration_id=model_id,
            model_name=labels[model_id][0]
            if model_id is not None and model_id in labels
            else None,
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
