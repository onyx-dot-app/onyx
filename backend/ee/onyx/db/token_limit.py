from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.orm import Session

from ee.onyx.server.spending_limits.models import (
    GroupWithLimits,
    SpendingLimitRequest,
)
from onyx.configs.constants import (
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.db.enums import LLMModelFlowType
from onyx.db.models import (
    LLMModelFlow,
    LLMProvider,
    ModelConfiguration,
    TokenRateLimit,
    TokenRateLimit__ModelConfiguration,
    TokenRateLimitUsageBaseline,
    User__UserGroup,
    UserGroup,
)
from onyx.db.token_limit import (
    LimitCard,
    card_bucket_key,
    commit_token_rate_limit,
    lock_limit_card,
    token_rate_limit_conflicts,
)
from onyx.db.user_usage import (
    get_usage_bucket_start,
    insert_user_usage_baselines__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cost import has_effective_image_price, has_effective_price
from onyx.llm.cost_overrides import (
    CostOverrideRates,
    get_override,
    read_cost_overrides,
)
from onyx.llm.model_capabilities import model_identity_names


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


def fetch_token_rate_limits_by_card(
    db_session: Session,
) -> dict[LimitCard, list[TokenRateLimit]]:
    """Every row of every card, enabled or not, keyed by scope and group id.
    A card with no rows is absent."""
    cards: dict[LimitCard, list[TokenRateLimit]] = defaultdict(list)
    for limit in db_session.scalars(select(TokenRateLimit).order_by(TokenRateLimit.id)):
        cards[(limit.scope, limit.user_group_id)].append(limit)
    return dict(cards)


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


def _lock_card(
    db_session: Session, scope: TokenRateLimitScope, user_group_id: int | None
) -> None:
    if not lock_limit_card(db_session, scope, user_group_id):
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"User group {user_group_id} not found"
        )


def _unpriced_models(
    db_session: Session,
    model_ids: Collection[int] | None = None,
    provider_ids: Collection[int] | None = None,
    overrides: Mapping[int, CostOverrideRates] | None = None,
) -> list[tuple[int, str]]:
    """(id, name) of the models that usage records no cost for, so a cost
    budget on them can never be reached. Priced by the same identity usage
    is: an aliased deployment by its base model. A router records the price of
    the model it served, so it counts as priced unless its own override
    prices it. An image model is priced when its image calls are; one that
    serves no chat is priced only by them, as its token rates are never read.
    `model_ids` None: every enabled model, and every model a limit still
    holds. `provider_ids`: only these providers' models."""

    def has_flow(flow: LLMModelFlowType) -> ColumnElement[bool]:
        return (
            select(LLMModelFlow.model_configuration_id)
            .where(
                LLMModelFlow.model_configuration_id == ModelConfiguration.id,
                LLMModelFlow.llm_model_flow_type == flow,
            )
            .exists()
        )

    query = select(
        ModelConfiguration.id,
        ModelConfiguration.name,
        ModelConfiguration.base_model,
        ModelConfiguration.is_router,
        LLMProvider.provider,
        LLMProvider.deployment_name,
        has_flow(LLMModelFlowType.IMAGE_GENERATION).label("generates_images"),
        has_flow(LLMModelFlowType.CHAT).label("serves_chat"),
    ).join(LLMProvider, LLMProvider.id == ModelConfiguration.llm_provider_id)
    query = query.where(
        or_(
            ModelConfiguration.is_enabled.is_(True),
            ModelConfiguration.id.in_(
                select(TokenRateLimit__ModelConfiguration.model_configuration_id)
            ),
        )
        if model_ids is None
        else ModelConfiguration.id.in_(model_ids)
    )
    if provider_ids is not None:
        query = query.where(LLMProvider.id.in_(provider_ids))
    unpriced: list[tuple[int, str]] = []
    for model in db_session.execute(query).all():
        # A router records the price of the model it served, unless an admin
        # override on the router itself sets the price.
        router_override = (
            overrides.get(model.id)
            if overrides is not None
            else get_override(db_session, model.id)
        )
        if model.is_router and router_override is None:
            continue
        name = model_identity_names(
            model.name, model.deployment_name, model.base_model
        )[0]
        tokens_priced = model.serves_chat or not model.generates_images
        if tokens_priced and has_effective_price(
            name, model.provider, db_session, model.id, overrides
        ):
            continue
        if model.generates_images and has_effective_image_price(name, model.provider):
            continue
        unpriced.append((model.id, model.name))
    return sorted(unpriced)


def fetch_unpriced_model_ids(
    db_session: Session, provider_ids: Collection[int] | None = None
) -> list[int]:
    """Models Onyx has no price for, enabled or held by a limit: a cost budget
    on them is refused. `provider_ids`: only these providers' models."""
    return [
        model_id
        for model_id, _ in _unpriced_models(db_session, provider_ids=provider_ids)
    ]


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


def _check_models(
    db_session: Session, request: SpendingLimitRequest, *, check_price: bool = True
) -> None:
    """The models exist, and a cost budget on them can be reached: each model
    has a price. `check_price` False skips the price, for a change that keeps
    a saved cost budget and its models."""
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
    if not check_price or request.cost_budget_cents is None or not request.model_ids:
        return
    _check_prices(db_session, request.model_ids)


def _check_prices(db_session: Session, model_ids: Collection[int]) -> None:
    """A cost budget on these models can be reached: each has a price. Reads
    the cost overrides from the database, not this process's snapshot, which
    can still hold one that another process deleted; a save stays after the
    snapshot expires."""
    if not model_ids:
        return
    unpriced = sorted(
        name
        for _, name in _unpriced_models(
            db_session, model_ids, overrides=read_cost_overrides(db_session)
        )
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


def _check_shown(db_session: Session, limit: TokenRateLimit) -> None:
    """A card with enabled rows shows only those. A disabled row it hides is
    not there for an edit or a reset: changing it would act on a budget the
    caller never saw, and the next card write deletes it."""
    if limit.enabled:
        return
    card = fetch_card_token_rate_limits(db_session, limit.scope, limit.user_group_id)
    if any(row.enabled for row in card):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, f"Spending limit {limit.id} not found")


def _visible_card(
    db_session: Session,
    card: Sequence[TokenRateLimit],
    keep_id: int | None = None,
) -> list[TokenRateLimit]:
    """Enabled cards hide disabled leftovers; drop them so they cannot block
    writes on the visible card."""
    if not any(row.enabled for row in card):
        return list(card)
    visible: list[TokenRateLimit] = []
    for row in card:
        if row.enabled or row.id == keep_id:
            visible.append(row)
        else:
            db_session.delete(row)
    if len(visible) < len(card):
        db_session.flush()
    return visible


def create_token_rate_limit(
    db_session: Session,
    scope: TokenRateLimitScope,
    user_group_id: int | None,
    request: SpendingLimitRequest,
) -> TokenRateLimit:
    """Add one limit to a card. It is on or off with the rest of the card."""
    _lock_card(db_session, scope, user_group_id)
    card = _visible_card(
        db_session, fetch_card_token_rate_limits(db_session, scope, user_group_id)
    )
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


def _check_expected(
    limit: TokenRateLimit,
    expected: tuple[TokenRateLimitPeriod, tuple[int, ...]] | None,
) -> None:
    if expected is not None and expected != (limit.period, limit.model_ids):
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "This limit changed since you opened it. Reload and try again.",
        )


def update_token_rate_limit(
    db_session: Session,
    limit_id: int,
    request: SpendingLimitRequest,
    expected: tuple[TokenRateLimitPeriod, tuple[int, ...]] | None = None,
) -> TokenRateLimit:
    """Change one limit. A new model set or period is a new budget, so it
    counts usage from the start of its period; a new amount or action keeps a
    reset. `expected`: the period and models the caller last saw; another
    change since is a conflict."""
    limit = _locked_limit(db_session, limit_id)
    _check_shown(db_session, limit)
    _check_expected(limit, expected)
    card = _visible_card(
        db_session,
        fetch_card_token_rate_limits(db_session, limit.scope, limit.user_group_id),
        keep_id=limit.id,
    )
    _check_bucket_free(card, request, limit.id)
    keeps_cost = (request.cost_budget_cents, request.model_ids) == (
        limit.cost_budget_cents,
        limit.model_ids,
    )
    _check_models(db_session, request, check_price=not keeps_cost)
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
    """Turn every limit on one card on or off; the limits stay. A card with
    enabled rows shows only those, so the disabled rows it hides are deleted
    first: turning it on, again or after off, enables only what the admin saw.
    Turning on refuses two limits on the same key, which the database checks
    only for all-models limits. It also refuses a cost-only model limit whose
    models lost their price: that limit never fills, so for a group pool it
    would give a member room that another group's full pool denies. A limit
    with a token budget still turns on; its token budget keeps working."""
    _lock_card(db_session, scope, user_group_id)
    card = list(fetch_card_token_rate_limits(db_session, scope, user_group_id))
    if any(limit.enabled for limit in card):
        for limit in [limit for limit in card if not limit.enabled]:
            db_session.delete(limit)
            card.remove(limit)
        db_session.flush()
    if enabled:
        keys = [card_bucket_key(limit) for limit in card]
        if len(set(keys)) < len(keys):
            raise OnyxError(
                OnyxErrorCode.DUPLICATE_RESOURCE,
                "Two limits on this card use the same models and reset period. "
                "Delete one before you turn the card on.",
            )
        _check_prices(
            db_session,
            {
                model_id
                for limit in card
                if limit.cost_budget_cents is not None
                and limit.token_budget is None
                and limit.threshold_percent is None
                for model_id in limit.model_ids
            },
        )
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
    db_session: Session,
    limit_id: int,
    now: datetime,
    expected: tuple[TokenRateLimitPeriod, tuple[int, ...]] | None = None,
) -> TokenRateLimit:
    """Count the limit's usage from `now`: store each user's usage in the
    current bucket as the baseline to subtract from it. Reads the limit after
    taking the card lock, so the baselines count the models an edit that
    committed first set."""
    limit = _locked_limit(db_session, limit_id)
    _check_shown(db_session, limit)
    _check_expected(limit, expected)
    if limit.threshold_percent is not None:
        # It counts the usage of its BLOCK limit, from that limit's reset.
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "A percentage alert counts its limit's usage. Reset that limit.",
        )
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
