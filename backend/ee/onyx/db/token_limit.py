from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ee.onyx.db.license import acquire_advisory_xact_lock, advisory_lock_id
from ee.onyx.server.spending_limits.models import (
    GroupWithLimits,
    SpendingLimitRequest,
)
from onyx.configs.constants import (
    TokenRateLimitScope,
)
from onyx.db.models import (
    LLMProvider,
    ModelConfiguration,
    TokenRateLimit,
    TokenRateLimit__ModelConfiguration,
    TokenRateLimitUsageBaseline,
    User__UserGroup,
    UserGroup,
)
from onyx.db.token_limit import (
    card_bucket_key,
    commit_token_rate_limit,
    token_rate_limit_conflicts,
)
from onyx.db.user_usage import (
    get_usage_bucket_start,
    insert_user_usage_baselines__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cost import has_effective_price
from onyx.llm.model_capabilities import model_identity_names
from shared_configs.contextvars import get_current_tenant_id

_WORKSPACE_CARD_LOCK_NAMESPACE = "onyx_spending_limit_card"


def fetch_token_rate_limit(db_session: Session, limit_id: int) -> TokenRateLimit | None:
    return db_session.get(TokenRateLimit, limit_id)


def fetch_card_token_rate_limits(
    db_session: Session,
    scope: TokenRateLimitScope,
    user_group_id: int | None = None,
) -> Sequence[TokenRateLimit]:
    """Every row on one card, enabled or not."""
    return db_session.scalars(
        select(TokenRateLimit)
        .where(
            TokenRateLimit.scope == scope,
            TokenRateLimit.user_group_id == user_group_id,
        )
        .order_by(TokenRateLimit.id)
    ).all()


def fetch_groups_with_token_rate_limits(db_session: Session) -> list[GroupWithLimits]:
    member_count = (
        select(func.count(User__UserGroup.user_id))
        .where(User__UserGroup.user_group_id == UserGroup.id)
        .scalar_subquery()
    )
    rows = db_session.execute(
        select(UserGroup.id, UserGroup.name, member_count)
        .where(
            UserGroup.id.in_(
                select(TokenRateLimit.user_group_id).where(
                    TokenRateLimit.user_group_id.is_not(None)
                )
            )
        )
        .order_by(UserGroup.name)
    ).all()
    return [
        GroupWithLimits(id=group_id, name=name, member_count=count)
        for group_id, name, count in rows
    ]


def fetch_model_configuration_labels(
    db_session: Session, model_configuration_ids: set[int]
) -> dict[int, tuple[str, str]]:
    """Model and provider display names by model configuration ID."""
    if not model_configuration_ids:
        return {}
    rows = db_session.execute(
        select(
            ModelConfiguration.id,
            func.coalesce(
                ModelConfiguration.display_name,
                ModelConfiguration.name,
            ),
            func.coalesce(LLMProvider.name, LLMProvider.provider),
        )
        .join(LLMProvider, ModelConfiguration.llm_provider_id == LLMProvider.id)
        .where(ModelConfiguration.id.in_(model_configuration_ids))
    ).all()
    return {model_id: (model, provider) for model_id, model, provider in rows}


def _lock_card(
    db_session: Session, scope: TokenRateLimitScope, user_group_id: int | None
) -> None:
    """Group cards lock the group row; workspace cards have no row to lock and
    take an advisory lock on the scope. Released on commit or rollback."""
    if user_group_id is None:
        acquire_advisory_xact_lock(
            db_session,
            advisory_lock_id(
                f"{_WORKSPACE_CARD_LOCK_NAMESPACE}:{scope.value}",
                get_current_tenant_id(),
            ),
        )
        return
    locked_group_id = db_session.scalar(
        select(UserGroup.id).where(UserGroup.id == user_group_id).with_for_update()
    )
    if locked_group_id is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"User group {user_group_id} not found"
        )


def _unpriced_models(
    db_session: Session, model_ids: Sequence[int] | None = None
) -> list[tuple[int, str]]:
    """(id, name) of the models that usage records no cost for, so a cost
    budget on them can never be reached. Priced by the same identity usage
    is: an aliased deployment by its base model. A router records the price of
    the model it served, so it counts as priced. `model_ids` None: every
    enabled model."""
    query = select(
        ModelConfiguration.id,
        ModelConfiguration.name,
        ModelConfiguration.base_model,
        ModelConfiguration.is_router,
        LLMProvider.provider,
        LLMProvider.deployment_name,
    ).join(LLMProvider, LLMProvider.id == ModelConfiguration.llm_provider_id)
    query = query.where(
        ModelConfiguration.is_enabled.is_(True)
        if model_ids is None
        else ModelConfiguration.id.in_(model_ids)
    )
    return sorted(
        (model.id, model.name)
        for model in db_session.execute(query).all()
        if not model.is_router
        and not has_effective_price(
            model_identity_names(model.name, model.deployment_name, model.base_model)[
                0
            ],
            model.provider,
            db_session,
            model.id,
        )
    )


def fetch_unpriced_model_ids(db_session: Session) -> list[int]:
    """Enabled models Onyx has no price for: a cost budget on them is refused."""
    return [model_id for model_id, _ in _unpriced_models(db_session)]


def _check_bucket_free(
    card: Sequence[TokenRateLimit],
    request: SpendingLimitRequest,
    limit_id: int | None = None,
) -> None:
    key = card_bucket_key(request)
    if any(limit.id != limit_id and card_bucket_key(limit) == key for limit in card):
        raise OnyxError(
            OnyxErrorCode.DUPLICATE_RESOURCE,
            "A limit already uses these models and this reset period.",
        )


def _check_models(db_session: Session, request: SpendingLimitRequest) -> None:
    """The models exist, and a cost budget on them can be reached: each model
    has a price."""
    found = set(
        db_session.scalars(
            select(ModelConfiguration.id).where(
                ModelConfiguration.id.in_(request.model_ids)
            )
        )
    )
    missing = set(request.model_ids) - found
    if missing:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Unknown model configuration ids: {sorted(missing)}",
        )
    if request.cost_budget_cents is None or not request.model_ids:
        return
    unpriced = sorted(
        name for _, name in _unpriced_models(db_session, request.model_ids)
    )
    if unpriced:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Onyx has no price for {', '.join(unpriced)}, so a cost limit on "
            "them can never be reached. Set a cost override under Default "
            "Models, or use a token limit.",
        )


def _set_models(limit: TokenRateLimit, model_ids: Sequence[int]) -> None:
    """Keep the links that stay, so no link is deleted and re-added."""
    wanted = set(model_ids)
    limit.all_models = not wanted
    limit.model_links = [
        link for link in limit.model_links if link.model_configuration_id in wanted
    ] + [
        TokenRateLimit__ModelConfiguration(model_configuration_id=model_id)
        for model_id in sorted(wanted - set(limit.model_ids))
    ]


def _locked_limit(db_session: Session, limit_id: int) -> TokenRateLimit:
    """The limit, read again and row-locked after taking its card lock.
    Removing a model locks the limit row without the card lock."""
    limit = db_session.get(TokenRateLimit, limit_id)
    if limit is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, f"Spending limit {limit_id} not found")
    _lock_card(db_session, limit.scope, limit.user_group_id)
    # Read again: an edit or delete may have committed while this waited.
    db_session.expire(limit)
    locked = db_session.scalar(
        select(TokenRateLimit).where(TokenRateLimit.id == limit_id).with_for_update()
    )
    if locked is None:
        db_session.rollback()
        raise OnyxError(OnyxErrorCode.NOT_FOUND, f"Spending limit {limit_id} not found")
    return locked


def create_token_rate_limit(
    db_session: Session,
    scope: TokenRateLimitScope,
    user_group_id: int | None,
    request: SpendingLimitRequest,
) -> TokenRateLimit:
    """Add one limit to a card. It is on or off with the rest of the card."""
    _lock_card(db_session, scope, user_group_id)
    card = fetch_card_token_rate_limits(db_session, scope, user_group_id)
    _check_bucket_free(card, request)
    _check_models(db_session, request)
    limit = TokenRateLimit(
        enabled=not card or any(row.enabled for row in card),
        scope=scope,
        user_group_id=user_group_id,
        period=request.period,
        token_budget=request.token_budget,
        cost_budget_cents=request.cost_budget_cents,
        action=request.action,
        threshold_percent=request.threshold_percent,
    )
    _set_models(limit, request.model_ids)
    db_session.add(limit)
    commit_token_rate_limit(db_session)
    return limit


def update_token_rate_limit(
    db_session: Session, limit_id: int, request: SpendingLimitRequest
) -> TokenRateLimit:
    """Change one limit. A new model set or period is a new budget, so it
    counts usage from the start of its period; a new amount or action keeps a
    reset."""
    limit = _locked_limit(db_session, limit_id)
    card = fetch_card_token_rate_limits(db_session, limit.scope, limit.user_group_id)
    _check_bucket_free(card, request, limit.id)
    _check_models(db_session, request)
    if (limit.model_ids, limit.period) != (request.model_ids, request.period):
        limit.usage_reset_at = None
        db_session.execute(
            delete(TokenRateLimitUsageBaseline).where(
                TokenRateLimitUsageBaseline.token_rate_limit_id == limit.id
            )
        )
    limit.period = request.period
    limit.token_budget = request.token_budget
    limit.cost_budget_cents = request.cost_budget_cents
    limit.action = request.action
    limit.threshold_percent = request.threshold_percent
    _set_models(limit, request.model_ids)
    commit_token_rate_limit(db_session)
    return limit


def delete_token_rate_limit(db_session: Session, limit_id: int) -> None:
    db_session.delete(_locked_limit(db_session, limit_id))
    db_session.commit()


def set_card_enabled(
    db_session: Session,
    scope: TokenRateLimitScope,
    user_group_id: int | None,
    enabled: bool,
) -> None:
    """Turn every limit on one card on or off; the limits stay."""
    _lock_card(db_session, scope, user_group_id)
    with token_rate_limit_conflicts(db_session):
        db_session.execute(
            update(TokenRateLimit)
            .where(
                TokenRateLimit.scope == scope,
                TokenRateLimit.user_group_id == user_group_id,
            )
            .values(enabled=enabled)
        )
        db_session.commit()


def reset_token_rate_limit_usage(
    db_session: Session, limit_id: int, now: datetime
) -> TokenRateLimit:
    """Count the limit's usage from `now`: store each user's usage in the
    current bucket as the baseline to subtract from it. Reads the limit after
    taking the card lock, so the baselines count the models an edit that
    committed first set."""
    limit = _locked_limit(db_session, limit_id)
    limit.usage_reset_at = now
    db_session.execute(
        delete(TokenRateLimitUsageBaseline).where(
            TokenRateLimitUsageBaseline.token_rate_limit_id == limit_id
        )
    )
    insert_user_usage_baselines__no_commit(
        db_session, limit_id, get_usage_bucket_start(now), limit.model_ids or None
    )
    db_session.commit()
    return limit


def delete_group_token_rate_limits(db_session: Session, user_group_id: int) -> None:
    db_session.execute(
        delete(TokenRateLimit).where(TokenRateLimit.user_group_id == user_group_id)
    )
    db_session.commit()
