"""Spending limit cards against real rows: limits are created, changed and
deleted one at a time; a card is turned on or off as a whole; a cost budget on
a model needs a price."""

from collections.abc import Callable, Generator
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ee.onyx.db.token_limit import (
    create_token_rate_limit,
    delete_token_rate_limit,
    fetch_card_token_rate_limits,
    fetch_unpriced_model_ids,
    reset_token_rate_limit_usage,
    set_card_enabled,
    update_token_rate_limit,
)
from ee.onyx.server.spending_limits.api import (
    _card,
    get_group_spending_limits,
    get_spending_limits,
)
from ee.onyx.server.spending_limits.models import (
    MAX_COST_BUDGET_CENTS,
    MIN_COST_BUDGET_CENTS,
    SpendingLimitCardUpdate,
    SpendingLimitExpectation,
    SpendingLimitRequest,
)
from onyx.configs.constants import (
    TokenRateLimitAction,
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.db.enums import LLMModelFlowType
from onyx.db.models import (
    LLMModelFlow,
    LLMProvider,
    ModelConfiguration,
    ModelCostOverride,
    TokenRateLimit,
    TokenRateLimit__ModelConfiguration,
    User__UserGroup,
    UserGroup,
    UserUsage,
)
from onyx.db.user_usage import get_period_window_start, get_usage_bucket_start
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm import cost
from onyx.llm.cost_overrides import get_override, invalidate_override_cache
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user

pytestmark = pytest.mark.usefixtures("tenant_context")

_MEMBER = TokenRateLimitScope.USER_GROUP_MEMBER
DAILY = TokenRateLimitPeriod.DAILY
WEEKLY = TokenRateLimitPeriod.WEEKLY
MONTHLY = TokenRateLimitPeriod.MONTHLY


@pytest.fixture
def group_id(db_session: Session) -> Generator[int, None, None]:
    group = UserGroup(name=f"spending-limit-card-{uuid4().hex}", is_up_to_date=True)
    db_session.add(group)
    db_session.commit()
    yield group.id
    db_session.rollback()
    db_session.execute(
        delete(TokenRateLimit).where(TokenRateLimit.user_group_id == group.id)
    )
    db_session.execute(delete(UserGroup).where(UserGroup.id == group.id))
    db_session.commit()


@pytest.fixture
def unpriced_models(db_session: Session) -> Generator[list[int], None, None]:
    """Two models no catalog prices: a made-up provider type and model name."""
    provider = LLMProvider(
        name=f"spending-limit-card-{uuid4().hex}", provider="unpriced-test-provider"
    )
    db_session.add(provider)
    db_session.flush()
    models = [
        ModelConfiguration(
            llm_provider_id=provider.id,
            name=f"unpriced-test-model-{index}",
            is_enabled=True,
        )
        for index in range(2)
    ]
    db_session.add_all(models)
    db_session.commit()
    yield [model.id for model in models]
    db_session.rollback()
    db_session.execute(delete(LLMProvider).where(LLMProvider.id == provider.id))
    db_session.commit()


def _request(
    period: TokenRateLimitPeriod = DAILY,
    model_ids: list[int] | None = None,
    *,
    cost: float | None = None,
    tokens: int | None = None,
) -> SpendingLimitRequest:
    return SpendingLimitRequest(
        period=period,
        model_configuration_ids=model_ids or [],
        cost_budget_cents=cost,
        token_budget=tokens,
    )


def _error(call: Callable[[], object]) -> OnyxErrorCode:
    with pytest.raises(OnyxError) as exc_info:
        call()
    return exc_info.value.error_code


def test_a_limit_on_a_missing_group_is_not_found(
    db_session: Session, group_id: int
) -> None:
    code = _error(
        lambda: create_token_rate_limit(
            db_session, _MEMBER, group_id + 1_000_000, _request(cost=100)
        )
    )
    assert code is OnyxErrorCode.NOT_FOUND


def test_a_card_holds_one_limit_per_model_set_and_period(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    first, second = unpriced_models
    shared = create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(DAILY, [first, second], tokens=5)
    )
    weekly = create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(WEEKLY, [second, first], tokens=5)
    )

    duplicate = _request(DAILY, [second, first], tokens=9)
    code = _error(
        lambda: create_token_rate_limit(db_session, _MEMBER, group_id, duplicate)
    )
    assert code is OnyxErrorCode.DUPLICATE_RESOURCE
    db_session.rollback()
    code = _error(lambda: update_token_rate_limit(db_session, weekly.id, duplicate))
    assert code is OnyxErrorCode.DUPLICATE_RESOURCE
    db_session.rollback()

    edited = update_token_rate_limit(
        db_session, shared.id, _request(DAILY, [first], tokens=7)
    )
    assert edited.id == shared.id
    assert edited.model_ids == (first,)
    assert edited.token_budget == 7


def test_the_list_counts_each_pool_limits_own_models_and_period(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    """The usage is read once for every pool limit, from the earliest period
    start, and for every model. Each limit counts only its own part."""
    first, second = unpriced_models
    pool = TokenRateLimitScope.USER_GROUP
    admin = create_test_user(db_session, "spending-limit-list", is_admin=True)
    db_session.add(User__UserGroup(user_id=admin.id, user_group_id=group_id))
    today = get_usage_bucket_start(datetime.now(timezone.utc))
    yesterday = today - timedelta(days=1)
    db_session.add_all(
        UserUsage(
            user_id=admin.id,
            window_start=window_start,
            model="spending-limit-list",
            flow="chat_response",
            provider="unpriced-test-provider",
            model_configuration_id=model_id,
            input_tokens=tokens,
            output_tokens=0,
        )
        for window_start, model_id, tokens in (
            (today, first, 1),
            (today, second, 10),
            (today, None, 100),
            (yesterday, first, 1000),
            (yesterday, second, 10000),
        )
    )
    db_session.commit()
    in_month = yesterday >= get_period_window_start(today, MONTHLY)
    expected = {
        create_token_rate_limit(
            db_session, pool, group_id, _request(period, model_ids, tokens=5)
        ).id: used
        for period, model_ids, used in (
            (DAILY, None, 111),
            (DAILY, [first], 1),
            (MONTHLY, [first], 1001 if in_month else 1),
            (MONTHLY, [first, second], 11011 if in_month else 11),
        )
    }

    try:
        listed = get_spending_limits(admin, db_session)
        (group,) = (g for g in listed.groups if g.user_group_id == group_id)
        assert {view.id: view.used_tokens for view in group.pool.limits} == expected
        assert group.per_member.limits == []
    finally:
        db_session.execute(delete(UserUsage).where(UserUsage.user_id == admin.id))
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id == group_id)
        )
        db_session.commit()
        delete_test_user(db_session, admin)


def test_a_card_turns_on_and_off_as_a_whole(db_session: Session, group_id: int) -> None:
    create_token_rate_limit(db_session, _MEMBER, group_id, _request(DAILY, cost=100))
    set_card_enabled(db_session, _MEMBER, group_id, False)
    added = create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(WEEKLY, cost=100)
    )
    assert not added.enabled
    card = _card(db_session, _MEMBER, group_id)
    assert not card.enabled and len(card.limits) == 2

    set_card_enabled(db_session, _MEMBER, group_id, True)
    assert _card(db_session, _MEMBER, group_id).enabled

    delete_token_rate_limit(db_session, added.id)
    assert [
        limit.period
        for limit in fetch_card_token_rate_limits(db_session, _MEMBER, group_id)
    ] == [DAILY]


def test_a_cost_budget_on_a_model_needs_a_price(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    model = unpriced_models[0]
    code = _error(
        lambda: create_token_rate_limit(
            db_session, _MEMBER, group_id, _request(DAILY, [model], cost=100)
        )
    )
    assert code is OnyxErrorCode.INVALID_INPUT
    db_session.rollback()

    # A token budget, or a cost budget on all models, does not need a price.
    create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(DAILY, [model], tokens=5)
    )
    create_token_rate_limit(db_session, _MEMBER, group_id, _request(DAILY, cost=100))

    db_session.add(
        ModelCostOverride(
            model_configuration_id=model,
            input_cost_per_mtok=1.0,
            output_cost_per_mtok=2.0,
        )
    )
    db_session.commit()
    invalidate_override_cache()
    create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(WEEKLY, [model], cost=100)
    )


def test_an_override_that_prices_only_cached_tokens_is_a_price(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    """Cached prompt tokens bill at the cache rate, so usage reaches a cost
    budget on a model priced only for them."""
    model = unpriced_models[0]
    db_session.add(
        ModelCostOverride(
            model_configuration_id=model,
            input_cost_per_mtok=0.0,
            output_cost_per_mtok=0.0,
            cache_read_cost_per_mtok=1.0,
        )
    )
    db_session.commit()
    invalidate_override_cache()
    create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(DAILY, [model], cost=100)
    )


def test_a_disabled_model_a_limit_holds_is_listed_as_unpriced(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    """The modal warns before a save the API would refuse: a cost budget on a
    limit that still holds a disabled unpriced model."""
    model = unpriced_models[0]
    create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(DAILY, [model], tokens=5)
    )
    disabled = db_session.get(ModelConfiguration, model)
    assert disabled is not None
    disabled.is_enabled = False
    db_session.commit()
    assert model in fetch_unpriced_model_ids(db_session)
    assert unpriced_models[1] in fetch_unpriced_model_ids(db_session)


def test_an_image_model_is_priced_by_its_image_calls(
    db_session: Session,
    group_id: int,
    unpriced_models: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Usage prices an image call per image, with no token rates."""
    model = unpriced_models[0]
    db_session.add(
        LLMModelFlow(
            model_configuration_id=model,
            llm_model_flow_type=LLMModelFlowType.IMAGE_GENERATION,
        )
    )
    db_session.commit()
    monkeypatch.setattr(cost, "DEFAULT_IMAGE_COST_CENTS", 4.0)
    assert model not in fetch_unpriced_model_ids(db_session)
    create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(DAILY, [model], cost=100)
    )
    # An image model whose image calls record no cost stays unpriced.
    monkeypatch.setattr(cost, "DEFAULT_IMAGE_COST_CENTS", 0.0)
    assert model in fetch_unpriced_model_ids(db_session)


def test_a_deployment_or_router_is_priced_like_its_usage(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    """Usage prices an aliased deployment by its base model, and a router by
    the model it served."""
    deployment_id, router_id = unpriced_models
    deployment = db_session.get(ModelConfiguration, deployment_id)
    router = db_session.get(ModelConfiguration, router_id)
    assert deployment is not None and router is not None
    deployment.base_model = "gpt-6-luna"
    db_session.query(LLMProvider).filter(
        LLMProvider.id == deployment.llm_provider_id
    ).update({LLMProvider.provider: "openai"})
    router.is_router = True
    db_session.commit()

    assert not set(unpriced_models) & set(fetch_unpriced_model_ids(db_session))
    create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(DAILY, unpriced_models, cost=100)
    )


def test_an_action_change_keeps_a_reset_and_a_new_period_drops_it(
    db_session: Session, group_id: int
) -> None:
    limit = create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(DAILY, cost=100)
    )
    limit.usage_reset_at = datetime.now(timezone.utc)
    db_session.commit()

    alert = _request(DAILY, cost=100)
    alert.action = TokenRateLimitAction.ALERT_ONLY
    assert update_token_rate_limit(db_session, limit.id, alert).usage_reset_at
    weekly = _request(WEEKLY, cost=100)
    assert update_token_rate_limit(db_session, limit.id, weekly).usage_reset_at is None


def test_turning_on_a_card_with_two_limits_alike_is_a_conflict(
    db_session: Session, group_id: int
) -> None:
    """Disabled rows are outside the unique index, so old data can hold two
    all-models limits for one period."""
    db_session.add_all(
        TokenRateLimit(
            enabled=False,
            scope=_MEMBER,
            user_group_id=group_id,
            period=DAILY,
            cost_budget_cents=cost,
        )
        for cost in (100, 200)
    )
    db_session.commit()
    code = _error(lambda: set_card_enabled(db_session, _MEMBER, group_id, True))
    assert code is OnyxErrorCode.DUPLICATE_RESOURCE


def test_turning_on_a_card_with_two_model_limits_alike_is_a_conflict(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    """The unique index covers only all-models limits, so the card switch
    compares model limits itself, before it turns any row on."""
    db_session.add_all(
        TokenRateLimit(
            enabled=False,
            scope=_MEMBER,
            user_group_id=group_id,
            period=DAILY,
            token_budget=tokens,
            all_models=False,
            model_links=[
                TokenRateLimit__ModelConfiguration(
                    model_configuration_id=unpriced_models[0]
                )
            ],
        )
        for tokens in (5, 6)
    )
    db_session.commit()
    code = _error(lambda: set_card_enabled(db_session, _MEMBER, group_id, True))
    assert code is OnyxErrorCode.DUPLICATE_RESOURCE
    db_session.rollback()
    assert not any(
        limit.enabled
        for limit in db_session.scalars(
            select(TokenRateLimit).where(TokenRateLimit.user_group_id == group_id)
        )
    )


def test_a_stale_edit_of_a_changed_limit_is_a_conflict(
    db_session: Session, group_id: int
) -> None:
    """An admin edits a limit another admin moved to another period since:
    the edit names the period it saw and is refused."""
    limit = create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(DAILY, cost=100)
    )
    update_token_rate_limit(db_session, limit.id, _request(WEEKLY, cost=100))
    code = _error(
        lambda: update_token_rate_limit(
            db_session, limit.id, _request(DAILY, cost=50), (DAILY, ())
        )
    )
    assert code is OnyxErrorCode.CONFLICT
    db_session.rollback()
    update_token_rate_limit(
        db_session, limit.id, _request(WEEKLY, cost=50), (WEEKLY, ())
    )


def test_a_token_change_keeps_a_cost_budget_on_a_model_that_lost_its_price(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    model = unpriced_models[0]
    db_session.add(
        ModelCostOverride(
            model_configuration_id=model,
            input_cost_per_mtok=1.0,
            output_cost_per_mtok=2.0,
        )
    )
    db_session.commit()
    invalidate_override_cache()
    limit = create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(DAILY, [model], cost=100, tokens=5)
    )
    db_session.execute(
        delete(ModelCostOverride).where(
            ModelCostOverride.model_configuration_id == model
        )
    )
    db_session.commit()
    invalidate_override_cache()

    update_token_rate_limit(
        db_session, limit.id, _request(DAILY, [model], cost=100, tokens=3)
    )
    code = _error(
        lambda: update_token_rate_limit(
            db_session, limit.id, _request(DAILY, [model], cost=50, tokens=3)
        )
    )
    assert code is OnyxErrorCode.INVALID_INPUT


def test_a_stale_reset_of_a_changed_limit_is_a_conflict(
    db_session: Session, group_id: int
) -> None:
    limit = create_token_rate_limit(
        db_session, _MEMBER, group_id, _request(DAILY, cost=100)
    )
    update_token_rate_limit(db_session, limit.id, _request(WEEKLY, cost=100))
    now = datetime.now(timezone.utc)
    code = _error(
        lambda: reset_token_rate_limit_usage(db_session, limit.id, now, (DAILY, ()))
    )
    assert code is OnyxErrorCode.CONFLICT
    db_session.rollback()
    reset_token_rate_limit_usage(db_session, limit.id, now, (WEEKLY, ()))


def test_turning_on_a_card_keeps_its_token_limits_when_a_model_lost_its_price(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    """A model limit with a token budget turns on although its model lost its
    price while the card was off: its token budget still works."""
    db_session.add_all(
        [
            TokenRateLimit(
                enabled=False,
                scope=_MEMBER,
                user_group_id=group_id,
                period=DAILY,
                cost_budget_cents=100,
                token_budget=5,
                all_models=False,
                model_links=[
                    TokenRateLimit__ModelConfiguration(
                        model_configuration_id=unpriced_models[0]
                    )
                ],
            ),
            TokenRateLimit(
                enabled=False,
                scope=_MEMBER,
                user_group_id=group_id,
                period=WEEKLY,
                token_budget=5,
            ),
        ]
    )
    db_session.commit()
    set_card_enabled(db_session, _MEMBER, group_id, True)
    rows = fetch_card_token_rate_limits(db_session, _MEMBER, group_id)
    assert all(row.enabled for row in rows)


def test_turning_on_a_card_refuses_a_cost_only_limit_that_lost_its_price(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    """A cost-only limit with no price never fills. In a group pool it would
    give members room that another group's full pool denies."""
    db_session.add(
        TokenRateLimit(
            enabled=False,
            scope=_MEMBER,
            user_group_id=group_id,
            period=DAILY,
            cost_budget_cents=100,
            all_models=False,
            model_links=[
                TokenRateLimit__ModelConfiguration(
                    model_configuration_id=unpriced_models[0]
                )
            ],
        )
    )
    db_session.commit()
    code = _error(lambda: set_card_enabled(db_session, _MEMBER, group_id, True))
    assert code is OnyxErrorCode.INVALID_INPUT


def test_turning_on_a_card_reads_prices_past_a_stale_snapshot(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    """Another process can delete a price this process still has cached; the
    card switch must not turn on an unpriced cost-only limit from the cache."""
    model = unpriced_models[0]
    db_session.add(
        ModelCostOverride(
            model_configuration_id=model,
            input_cost_per_mtok=1.0,
            output_cost_per_mtok=1.0,
        )
    )
    db_session.add(
        TokenRateLimit(
            enabled=False,
            scope=_MEMBER,
            user_group_id=group_id,
            period=DAILY,
            cost_budget_cents=100,
            all_models=False,
            model_links=[
                TokenRateLimit__ModelConfiguration(model_configuration_id=model)
            ],
        )
    )
    db_session.commit()
    invalidate_override_cache()
    assert get_override(db_session, model) is not None
    db_session.execute(
        delete(ModelCostOverride).where(
            ModelCostOverride.model_configuration_id == model
        )
    )
    db_session.commit()
    code = _error(lambda: set_card_enabled(db_session, _MEMBER, group_id, True))
    assert code is OnyxErrorCode.INVALID_INPUT
    # The check reads the database without dropping the snapshot: usage
    # costing keeps its last-known rates until the snapshot expires.
    assert get_override(db_session, model) is not None
    invalidate_override_cache()


def test_an_image_only_model_is_priced_only_by_its_image_calls(
    db_session: Session,
    unpriced_models: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Image calls never read token rates, so a token override does not
    price a model that serves no chat."""
    model = unpriced_models[0]
    db_session.add(
        LLMModelFlow(
            model_configuration_id=model,
            llm_model_flow_type=LLMModelFlowType.IMAGE_GENERATION,
        )
    )
    db_session.add(
        ModelCostOverride(
            model_configuration_id=model,
            input_cost_per_mtok=1.0,
            output_cost_per_mtok=1.0,
        )
    )
    db_session.commit()
    invalidate_override_cache()
    monkeypatch.setattr(cost, "DEFAULT_IMAGE_COST_CENTS", 0.0)
    assert model in fetch_unpriced_model_ids(db_session)


def test_turning_on_a_card_again_drops_the_disabled_rows_it_hid(
    db_session: Session, group_id: int
) -> None:
    for period, enabled in ((DAILY, False), (MONTHLY, True)):
        db_session.add(
            TokenRateLimit(
                enabled=enabled,
                cost_budget_cents=100,
                period=period,
                scope=_MEMBER,
                user_group_id=group_id,
            )
        )
    db_session.commit()
    set_card_enabled(db_session, _MEMBER, group_id, True)
    rows = fetch_card_token_rate_limits(db_session, _MEMBER, group_id)
    assert [(row.period, row.enabled) for row in rows] == [(MONTHLY, True)]


def test_a_group_manager_sees_only_unpriced_models_they_can_use(
    db_session: Session, group_id: int, unpriced_models: list[int]
) -> None:
    model = db_session.get(ModelConfiguration, unpriced_models[0])
    assert model is not None
    db_session.query(LLMProvider).filter(
        LLMProvider.id == model.llm_provider_id
    ).update({LLMProvider.is_public: False})
    manager = create_test_user(db_session, f"spending-limit-card-{uuid4().hex[:8]}")
    admin = create_test_user(
        db_session, f"spending-limit-card-{uuid4().hex[:8]}", is_admin=True
    )
    db_session.add(
        User__UserGroup(user_id=manager.id, user_group_id=group_id, is_manager=True)
    )
    db_session.commit()
    try:
        seen = get_group_spending_limits(
            group_id=group_id, user=manager, db_session=db_session
        ).unpriced_model_configuration_ids
        assert unpriced_models[0] not in seen
        seen = get_group_spending_limits(
            group_id=group_id, user=admin, db_session=db_session
        ).unpriced_model_configuration_ids
        assert unpriced_models[0] in seen
    finally:
        db_session.rollback()
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id == group_id)
        )
        delete_test_user(db_session, manager, admin)
        db_session.commit()


def test_card_switch_and_reset_bodies_refuse_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        SpendingLimitExpectation.model_validate({"expected_periods": "DAILY"})
    with pytest.raises(ValidationError):
        SpendingLimitCardUpdate.model_validate({"enabled": True, "extra": 1})


def test_a_router_priced_at_zero_by_its_own_override_is_unpriced(
    db_session: Session, unpriced_models: list[int]
) -> None:
    router_id = unpriced_models[0]
    router = db_session.get(ModelConfiguration, router_id)
    assert router is not None
    router.is_router = True
    db_session.commit()
    assert router_id not in fetch_unpriced_model_ids(db_session)

    db_session.add(
        ModelCostOverride(
            model_configuration_id=router_id,
            input_cost_per_mtok=0.0,
            output_cost_per_mtok=0.0,
        )
    )
    db_session.commit()
    invalidate_override_cache()
    assert router_id in fetch_unpriced_model_ids(db_session)


def test_turning_a_card_off_drops_the_disabled_rows_it_hid(
    db_session: Session, group_id: int
) -> None:
    """Turning the card on again enables only the rows the admin saw."""
    for period, enabled in ((DAILY, False), (MONTHLY, True)):
        db_session.add(
            TokenRateLimit(
                enabled=enabled,
                cost_budget_cents=100,
                period=period,
                scope=_MEMBER,
                user_group_id=group_id,
            )
        )
    db_session.commit()
    set_card_enabled(db_session, _MEMBER, group_id, False)
    set_card_enabled(db_session, _MEMBER, group_id, True)
    rows = fetch_card_token_rate_limits(db_session, _MEMBER, group_id)
    assert [(row.period, row.enabled) for row in rows] == [(MONTHLY, True)]


def test_the_retired_single_model_field_is_refused() -> None:
    with pytest.raises(ValidationError):
        SpendingLimitRequest.model_validate(
            {"period": "DAILY", "model_configuration_id": 1, "cost_budget_cents": 1}
        )


def test_card_with_any_enabled_row_lists_only_enabled_rows(
    db_session: Session, group_id: int
) -> None:
    for period in (DAILY, WEEKLY):
        db_session.add(
            TokenRateLimit(
                enabled=False,
                cost_budget_cents=100,
                period=period,
                scope=_MEMBER,
                user_group_id=group_id,
            )
        )
    db_session.commit()
    card = _card(db_session, _MEMBER, group_id)
    assert not card.enabled
    assert len(card.limits) == 2

    db_session.add(
        TokenRateLimit(
            enabled=True,
            cost_budget_cents=100,
            period=MONTHLY,
            scope=_MEMBER,
            user_group_id=group_id,
        )
    )
    db_session.commit()
    card = _card(db_session, _MEMBER, group_id)
    assert card.enabled
    assert [limit.period for limit in card.limits] == [MONTHLY]


@pytest.mark.parametrize(
    "cost_budget_cents", [MIN_COST_BUDGET_CENTS / 2, MAX_COST_BUDGET_CENTS * 2]
)
def test_cost_budget_outside_stored_range_is_rejected(
    cost_budget_cents: float,
) -> None:
    with pytest.raises(ValidationError):
        SpendingLimitRequest(period=DAILY, cost_budget_cents=cost_budget_cents)


def test_hidden_disabled_leftover_does_not_block_writes(
    db_session: Session, group_id: int
) -> None:
    db_session.add(
        TokenRateLimit(
            enabled=False,
            cost_budget_cents=100,
            period=DAILY,
            scope=_MEMBER,
            user_group_id=group_id,
        )
    )
    active = TokenRateLimit(
        enabled=True,
        cost_budget_cents=200,
        period=MONTHLY,
        scope=_MEMBER,
        user_group_id=group_id,
    )
    db_session.add(active)
    db_session.commit()

    created = create_token_rate_limit(
        db_session,
        _MEMBER,
        group_id,
        SpendingLimitRequest(period=DAILY, cost_budget_cents=300),
    )
    assert created.enabled
    rows = fetch_card_token_rate_limits(db_session, _MEMBER, group_id)
    assert {(row.period, row.enabled) for row in rows} == {
        (DAILY, True),
        (MONTHLY, True),
    }
