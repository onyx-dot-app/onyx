from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    delete,
    exists,
    func,
    or_,
    select,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from onyx.configs.constants import (
    TokenRateLimitAction,
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.db.models import (
    LLMProvider,
    ModelConfiguration,
    TokenRateLimit,
    TokenRateLimit__ModelConfiguration,
    TokenRateLimitUsageBaseline,
    User,
    User__UserGroup,
    UserGroup,
)
from onyx.db.utils import is_unique_violation
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from shared_configs.contextvars import get_current_tenant_id

TOKEN_RATE_LIMIT_BUCKET_INDEX = "uq_token_rate_limit_bucket"
_WORKSPACE_CARD_LOCK_NAMESPACE = "onyx_spending_limit_card"


class UsageBaseline(BaseModel):
    """Usage the reset day's bucket held when a limit was reset."""

    tokens: float = 0.0
    cost_cents: float = 0.0


def usage_baseline(
    limit: TokenRateLimit, baselines: Mapping[int, UsageBaseline]
) -> UsageBaseline:
    if limit.usage_reset_at is None:
        return UsageBaseline()
    return baselines.get(limit.id, UsageBaseline())


def fetch_user_usage_baselines(
    db_session: Session, user_id: UUID, limit_ids: Collection[int]
) -> dict[int, UsageBaseline]:
    if not limit_ids:
        return {}
    rows = db_session.execute(
        select(
            TokenRateLimitUsageBaseline.token_rate_limit_id,
            TokenRateLimitUsageBaseline.tokens,
            TokenRateLimitUsageBaseline.cost_cents,
        ).where(
            TokenRateLimitUsageBaseline.user_id == user_id,
            TokenRateLimitUsageBaseline.token_rate_limit_id.in_(limit_ids),
        )
    ).all()
    return {
        limit_id: UsageBaseline(tokens=tokens, cost_cents=cost_cents)
        for limit_id, tokens, cost_cents in rows
    }


def fetch_pool_usage_baselines(
    db_session: Session, limits: Sequence[TokenRateLimit]
) -> dict[int, UsageBaseline]:
    """Each reset pool limit's baseline: the sum of the baselines of the users
    the pool covers now, so it always matches the pool's usage query. The
    workspace pool covers every user; a group pool its current members."""
    limit_ids = [limit.id for limit in limits if limit.usage_reset_at is not None]
    if not limit_ids:
        return {}
    baseline = TokenRateLimitUsageBaseline
    is_member = exists().where(
        User__UserGroup.user_id == baseline.user_id,
        User__UserGroup.user_group_id == TokenRateLimit.user_group_id,
    )
    rows = db_session.execute(
        select(
            baseline.token_rate_limit_id,
            func.sum(baseline.tokens),
            func.sum(baseline.cost_cents),
        )
        .join(TokenRateLimit, TokenRateLimit.id == baseline.token_rate_limit_id)
        .where(
            baseline.token_rate_limit_id.in_(limit_ids),
            or_(TokenRateLimit.user_group_id.is_(None), is_member),
        )
        .group_by(baseline.token_rate_limit_id)
    ).all()
    return {
        limit_id: UsageBaseline(tokens=float(tokens), cost_cents=float(cost_cents))
        for limit_id, tokens, cost_cents in rows
    }


@contextmanager
def token_rate_limit_conflicts(db_session: Session) -> Iterator[None]:
    """Turn a second enabled limit for the same bucket, written inside the
    block, into a 409."""
    try:
        yield
    except IntegrityError as e:
        db_session.rollback()
        if not is_unique_violation(e, TOKEN_RATE_LIMIT_BUCKET_INDEX):
            raise
        raise OnyxError(
            OnyxErrorCode.DUPLICATE_RESOURCE,
            "An enabled limit for this model and period already exists.",
        ) from e


def commit_token_rate_limit(db_session: Session) -> None:
    with token_rate_limit_conflicts(db_session):
        db_session.commit()


_ALL_MODELS = TokenRateLimit.all_models.is_(True)


def covers_model(model_configuration_id: int) -> ColumnElement[bool]:
    """A limit whose model set includes the model."""
    return TokenRateLimit.model_links.any(
        TokenRateLimit__ModelConfiguration.model_configuration_id
        == model_configuration_id
    )


class LimitBucket(Protocol):
    @property
    def model_ids(self) -> tuple[int, ...]: ...
    @property
    def period(self) -> TokenRateLimitPeriod: ...
    @property
    def action(self) -> TokenRateLimitAction: ...
    @property
    def threshold_percent(self) -> int | None: ...


CardBucketKey = tuple[
    tuple[int, ...], TokenRateLimitPeriod, TokenRateLimitAction, int | None
]


def card_bucket_key(limit: LimitBucket) -> CardBucketKey:
    """One card holds at most one limit per key."""
    return limit.model_ids, limit.period, limit.action, limit.threshold_percent


def _smallest(values: Iterable[float | None]) -> float | None:
    return min((value for value in values if value is not None), default=None)


def lock_limit_card(
    db_session: Session, scope: TokenRateLimitScope, user_group_id: int | None
) -> bool:
    """Serialize writes to one card's limits until commit or rollback. A group
    card locks its group row; a workspace card has no row and takes an
    advisory lock on its scope. False when the group no longer exists."""
    if user_group_id is None:
        key = (
            f"{_WORKSPACE_CARD_LOCK_NAMESPACE}:{get_current_tenant_id()}:{scope.value}"
        )
        db_session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0)))
        )
        return True
    locked = db_session.scalar(
        select(UserGroup.id).where(UserGroup.id == user_group_id).with_for_update()
    )
    return locked is not None


LimitCard = tuple[TokenRateLimitScope, int | None]


def _cards_with_models(
    db_session: Session, model_ids: Collection[int]
) -> set[LimitCard]:
    return set(
        db_session.execute(
            select(TokenRateLimit.scope, TokenRateLimit.user_group_id)
            .where(
                TokenRateLimit.all_models.is_(False),
                TokenRateLimit.model_links.any(
                    TokenRateLimit__ModelConfiguration.model_configuration_id.in_(
                        model_ids
                    )
                ),
            )
            .distinct()
        ).tuples()
    )


def _lock_cards(db_session: Session, cards: Iterable[LimitCard]) -> None:
    """In one order, so two removals cannot deadlock on each other's cards."""
    for scope, user_group_id in sorted(
        cards, key=lambda card: (card[0].value, card[1] or 0)
    ):
        lock_limit_card(db_session, scope, user_group_id)


def release_models_from_limits__no_commit(
    db_session: Session, model_ids: Collection[int]
) -> None:
    """Run before deleting models. A limit that loses every model is deleted.
    A limit that keeps some counts from the start of its period again, because
    its reset baselines include the removed models. Limits on one card that
    are left with the same key merge into the lowest id among the enabled ones
    (else the lowest id), with the smallest of the enabled budgets, so no
    budget that enforces gets looser."""
    if not model_ids:
        return
    removed = set(model_ids)
    # Take the card locks a save takes first, so a save cannot add a limit
    # that this cleanup does not see and merge. Then lock the models: a save
    # on another card links a model under a key-share lock on its row, so one
    # that committed first is found below, and a later one waits for the
    # delete and fails on the missing model.
    cards = _cards_with_models(db_session, removed)
    _lock_cards(db_session, cards)
    db_session.execute(
        select(ModelConfiguration.id)
        .where(ModelConfiguration.id.in_(removed))
        .order_by(ModelConfiguration.id)
        .with_for_update()
    )
    late = _cards_with_models(db_session, removed) - cards
    _lock_cards(db_session, late)
    cards |= late
    if not cards:
        return
    # Lock every row a change or merge can write, in one query ordered by id,
    # so two removals take their locks in the same order and an edit or reset
    # of one of these limits waits. Re-read, so no stale budget is merged.
    rows = db_session.scalars(
        select(TokenRateLimit)
        .where(
            TokenRateLimit.all_models.is_(False),
            or_(
                *(
                    and_(
                        TokenRateLimit.scope == scope,
                        TokenRateLimit.user_group_id.is_(None)
                        if user_group_id is None
                        else TokenRateLimit.user_group_id == user_group_id,
                    )
                    for scope, user_group_id in cards
                )
            ),
        )
        .order_by(TokenRateLimit.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    changed: list[int] = []
    kept_rows: list[TokenRateLimit] = []
    for limit in rows:
        if not removed & set(limit.model_ids):
            kept_rows.append(limit)
            continue
        limit.model_links = [
            link
            for link in limit.model_links
            if link.model_configuration_id not in removed
        ]
        if not limit.model_links:
            db_session.delete(limit)
            continue
        limit.usage_reset_at = None
        changed.append(limit.id)
        kept_rows.append(limit)
    same_key: dict[
        tuple[TokenRateLimitScope, int | None, CardBucketKey], list[TokenRateLimit]
    ] = defaultdict(list)
    for limit in kept_rows:
        same_key[(limit.scope, limit.user_group_id, card_bucket_key(limit))].append(
            limit
        )
    shrunk = set(changed)
    for group in same_key.values():
        if len(group) < 2 or not shrunk & {row.id for row in group}:
            continue
        active = [row for row in group if row.enabled]
        source = active or group
        # Keep an enforcing row's id: an edit or reset still aimed at a
        # disabled row that merged into it then finds no row, instead of
        # changing the budget that now enforces.
        kept = source[0]
        duplicates = [row for row in group if row is not kept]
        token_budget = _smallest(row.token_budget for row in source)
        kept.token_budget = None if token_budget is None else int(token_budget)
        kept.cost_budget_cents = _smallest(row.cost_budget_cents for row in source)
        kept.enabled = bool(active)
        kept.usage_reset_at = None
        changed.append(kept.id)
        for duplicate in duplicates:
            db_session.delete(duplicate)
    db_session.execute(
        delete(TokenRateLimitUsageBaseline).where(
            TokenRateLimitUsageBaseline.token_rate_limit_id.in_(changed)
        )
    )
    db_session.flush()


def _enforced_limits_query(
    scope: TokenRateLimitScope, model_configuration_id: int | None, any_model: bool
) -> Select[tuple[TokenRateLimit]]:
    query = select(TokenRateLimit).where(
        TokenRateLimit.scope == scope, TokenRateLimit.enabled.is_(True)
    )
    if any_model:
        return query
    return query.where(
        _ALL_MODELS
        if model_configuration_id is None
        else covers_model(model_configuration_id)
    )


def fetch_enforced_token_rate_limits(
    db_session: Session,
    scope: TokenRateLimitScope,
    model_configuration_id: int | None = None,
    *,
    any_model: bool = False,
) -> Sequence[TokenRateLimit]:
    """Enabled limits of a workspace scope, BLOCK and ALERT_ONLY, on one model
    or, for None, on all models. `any_model`: every enabled limit."""
    return db_session.scalars(
        _enforced_limits_query(scope, model_configuration_id, any_model)
    ).all()


def fetch_user_group_enforced_token_rate_limits(
    db_session: Session,
    user_id: UUID,
    scope: TokenRateLimitScope,
    model_configuration_id: int | None = None,
    *,
    any_model: bool = False,
) -> dict[int, list[TokenRateLimit]]:
    """Enabled limits of a group scope, BLOCK and ALERT_ONLY, for every group
    the user is in, keyed by group id."""
    query = (
        _enforced_limits_query(scope, model_configuration_id, any_model)
        .add_columns(User__UserGroup.user_group_id)
        .join(
            User__UserGroup,
            User__UserGroup.user_group_id == TokenRateLimit.user_group_id,
        )
        .where(User__UserGroup.user_id == user_id)
    )
    result: dict[int, list[TokenRateLimit]] = defaultdict(list)
    for limit, group_id in db_session.execute(query).all():
        result[group_id].append(limit)
    return dict(result)


def fetch_token_rate_limits_applying_to_user(
    db_session: Session, user_id: UUID
) -> Sequence[TokenRateLimit]:
    """Every enabled limit whose usage includes this user's: workspace limits
    and the limits of the user's groups, on any model."""
    user_group_ids = select(User__UserGroup.user_group_id).where(
        User__UserGroup.user_id == user_id
    )
    return db_session.scalars(
        select(TokenRateLimit).where(
            TokenRateLimit.enabled.is_(True),
            or_(
                TokenRateLimit.user_group_id.is_(None),
                TokenRateLimit.user_group_id.in_(user_group_ids),
            ),
        )
    ).all()


def enforced_token_rate_limit_exists(db_session: Session, is_model_limit: bool) -> bool:
    """True when an enabled limit exists in any scope: on a model, or for
    False, one the check before a request picks its model reads: an
    all-models limit or a model alert."""
    checked_first = or_(
        _ALL_MODELS, TokenRateLimit.action == TokenRateLimitAction.ALERT_ONLY
    )
    return bool(
        db_session.scalar(
            select(
                exists().where(
                    TokenRateLimit.enabled.is_(True),
                    ~_ALL_MODELS if is_model_limit else checked_first,
                )
            )
        )
    )


def fetch_group_manager_ids(db_session: Session, user_group_id: int) -> list[UUID]:
    rows = db_session.scalars(
        select(User__UserGroup.user_id)
        .join(User, User.__table__.c.id == User__UserGroup.user_id)
        .where(
            User__UserGroup.user_group_id == user_group_id,
            User__UserGroup.is_manager.is_(True),
            User.__table__.c.is_active.is_(True),
        )
    )
    return [user_id for user_id in rows if user_id is not None]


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


def fetch_user_group_name(db_session: Session, user_group_id: int) -> str | None:
    return db_session.scalar(
        select(UserGroup.name).where(UserGroup.id == user_group_id)
    )


def fetch_user_email(db_session: Session, user_id: UUID) -> str | None:
    return db_session.scalar(
        select(User.email).where(  # ty: ignore[no-matching-overload]
            User.id == user_id
        )
    )
