"""Spending limit resolution against real limit rows and usage: the largest
group allowance per (period, unit) with the workspace default filling gaps,
group pools that never block across groups, limits on one model, and
ALERT_ONLY rows that never block."""

from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import ee.onyx.server.query_and_chat.token_limit as ee_token_limit
import onyx.server.query_and_chat.token_limit as token_limit
from ee.onyx.db.token_limit import (
    reset_token_rate_limit_usage,
)
from onyx.configs.constants import (
    NotificationType,
    TokenRateLimitAction,
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.llm import remove_llm_provider
from onyx.db.llm_usage import LLMUsageRecord
from onyx.db.models import (
    LLMProvider,
    ModelConfiguration,
    Notification,
    TokenRateLimit,
    TokenRateLimit__ModelConfiguration,
    TokenRateLimitUsageBaseline,
    User,
    User__UserGroup,
    UserGroup,
    UserUsage,
)
from onyx.db.token_limit import (
    enforced_token_rate_limit_exists,
    fetch_enforced_token_rate_limits,
    fetch_user_group_enforced_token_rate_limits,
    lock_limit_card,
    release_models_from_limits__no_commit,
)
from onyx.db.user_usage import get_period_window_start, record_user_usage
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.usage.api import _user_cost_budget
from onyx.server.query_and_chat.token_limit import (
    BudgetUnit,
    BudgetWindow,
    _user_is_rate_limited_by_global,
    resolve_member_allowance,
)
from onyx.tracing.flows import LLMFlow
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user

pytestmark = pytest.mark.usefixtures("tenant_context")

_MODEL_NAME = "spend-limit-resolution-model"
_PROVIDER_TYPE = "spend-limit-resolution-provider"

DAILY = TokenRateLimitPeriod.DAILY
WEEKLY = TokenRateLimitPeriod.WEEKLY
MONTHLY = TokenRateLimitPeriod.MONTHLY


class _Created:
    def __init__(self) -> None:
        self.users: list[User] = []
        self.group_ids: list[int] = []
        self.provider_ids: list[int] = []
        self.limit_ids: list[int] = []


@pytest.fixture
def created(db_session: Session) -> Generator[_Created, None, None]:
    """Limits apply tenant-wide, so every row a test adds goes before the next
    suite runs."""
    created = _Created()
    yield created
    db_session.rollback()
    db_session.execute(
        delete(Notification).where(
            Notification.notif_type == NotificationType.SPENDING_LIMIT_ALERT,
            Notification.additional_data["limit_id"]
            .as_integer()
            .in_(created.limit_ids),
        )
    )
    db_session.execute(
        delete(TokenRateLimit).where(TokenRateLimit.id.in_(created.limit_ids))
    )
    db_session.execute(delete(UserUsage).where(UserUsage.model == _MODEL_NAME))
    db_session.execute(
        delete(User__UserGroup).where(
            User__UserGroup.user_group_id.in_(created.group_ids)
        )
    )
    db_session.execute(delete(UserGroup).where(UserGroup.id.in_(created.group_ids)))
    db_session.execute(
        delete(LLMProvider).where(LLMProvider.id.in_(created.provider_ids))
    )
    delete_test_user(db_session, *created.users)
    db_session.commit()


def _user(db_session: Session, created: _Created, is_admin: bool = False) -> User:
    user = create_test_user(
        db_session, f"spend-limit-{uuid4().hex[:8]}", is_admin=is_admin
    )
    created.users.append(user)
    return user


def _group(db_session: Session, created: _Created, *members: User) -> int:
    group = UserGroup(name=f"spend-limit-{uuid4().hex}", is_up_to_date=True)
    db_session.add(group)
    db_session.flush()
    created.group_ids.append(group.id)
    for member in members:
        db_session.add(User__UserGroup(user_id=member.id, user_group_id=group.id))
    db_session.commit()
    return group.id


def _model(db_session: Session, created: _Created) -> int:
    """A configuration on its own provider: two of these share (model, provider
    type) and differ only by id."""
    provider = LLMProvider(name=f"spend-limit-{uuid4().hex}", provider=_PROVIDER_TYPE)
    db_session.add(provider)
    db_session.flush()
    created.provider_ids.append(provider.id)
    model = ModelConfiguration(
        llm_provider_id=provider.id, name=_MODEL_NAME, is_enabled=True
    )
    db_session.add(model)
    db_session.commit()
    return model.id


def _limit(
    db_session: Session,
    created: _Created,
    scope: TokenRateLimitScope,
    period: TokenRateLimitPeriod,
    cost_cents: float,
    *,
    group_id: int | None = None,
    model_configuration_id: int | None = None,
    model_configuration_ids: list[int] | None = None,
    action: TokenRateLimitAction = TokenRateLimitAction.BLOCK,
) -> TokenRateLimit:
    limit = TokenRateLimit(
        enabled=True,
        cost_budget_cents=cost_cents,
        period=period,
        scope=scope,
        user_group_id=group_id,
        action=action,
    )
    model_ids = model_configuration_ids or (
        [model_configuration_id] if model_configuration_id is not None else []
    )
    limit.all_models = not model_ids
    limit.model_links = [
        TokenRateLimit__ModelConfiguration(model_configuration_id=model_id)
        for model_id in model_ids
    ]
    db_session.add(limit)
    db_session.commit()
    created.limit_ids.append(limit.id)
    return limit


def _spend(
    db_session: Session,
    user: User,
    cost_cents: float,
    model_configuration_id: int | None = None,
) -> None:
    record_user_usage(
        db_session=db_session,
        user_id=str(user.id),
        usage=LLMUsageRecord(
            model=_MODEL_NAME,
            flow=LLMFlow.CHAT_RESPONSE.value,
            provider=_PROVIDER_TYPE,
            model_configuration_id=model_configuration_id,
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cost_cents=cost_cents,
            window_start=get_period_window_start(datetime.now(timezone.utc), DAILY),
        ),
    )
    db_session.commit()


def _blocked_scope(
    user: User, model_configuration_id: int | None = None
) -> TokenRateLimitScope | None:
    """The scope that blocks the user, or None. Runs the three checks in turn
    so a test sees which one fired."""
    checks = [
        lambda: ee_token_limit._user_is_rate_limited(user.id, model_configuration_id),
        lambda: ee_token_limit._user_is_rate_limited_by_group(
            user.id, model_configuration_id
        ),
        lambda: _user_is_rate_limited_by_global(model_configuration_id),
    ]
    for check in checks:
        try:
            check()
        except OnyxError as e:
            assert e.error_code is OnyxErrorCode.RATE_LIMITED
            assert e.extra is not None
            return TokenRateLimitScope(e.extra["scope"])
    return None


def test_largest_group_allowance_wins_per_bucket(
    db_session: Session, created: _Created
) -> None:
    user = _user(db_session, created)
    group_a = _group(db_session, created, user)
    group_b = _group(db_session, created, user)
    member = TokenRateLimitScope.USER_GROUP_MEMBER
    _limit(db_session, created, member, DAILY, 10, group_id=group_a)
    _limit(db_session, created, member, MONTHLY, 200, group_id=group_a)
    _limit(db_session, created, member, MONTHLY, 300, group_id=group_b)
    _limit(db_session, created, TokenRateLimitScope.USER, DAILY, 5)
    _limit(db_session, created, TokenRateLimitScope.USER, WEEKLY, 50)

    allowance = resolve_member_allowance(
        list(fetch_enforced_token_rate_limits(db_session, TokenRateLimitScope.USER)),
        fetch_user_group_enforced_token_rate_limits(db_session, user.id, member),
    )
    budgets = {
        window.period: (window.budget, window.user_group_id)
        for window in allowance
        if window.unit == BudgetUnit.COST
    }
    assert budgets == {
        DAILY: (10, group_a),
        WEEKLY: (50, None),
        MONTHLY: (300, group_b),
    }
    usage_budget = _user_cost_budget(db_session, str(user.id))
    assert usage_budget is not None
    assert (usage_budget.period, usage_budget.budget_cents) == (DAILY, 10)

    # The group's daily 10 replaces the default's 5, up and not only down.
    _spend(db_session, user, 9)
    assert _blocked_scope(user) is None
    _spend(db_session, user, 1)
    assert _blocked_scope(user) == member


def test_group_allowance_below_the_default_still_overrides_it(
    db_session: Session, created: _Created
) -> None:
    user = _user(db_session, created)
    group = _group(db_session, created, user)
    _limit(db_session, created, TokenRateLimitScope.USER, DAILY, 100)
    member = TokenRateLimitScope.USER_GROUP_MEMBER
    _limit(db_session, created, member, DAILY, 10, group_id=group)

    _spend(db_session, user, 10)
    assert _blocked_scope(user) == member


def test_group_pools_never_block_across_groups(
    db_session: Session, created: _Created
) -> None:
    user = _user(db_session, created)
    teammate = _user(db_session, created)
    pool = TokenRateLimitScope.USER_GROUP
    exhausted = _group(db_session, created, user, teammate)
    roomy = _group(db_session, created, user)
    model_only = _group(db_session, created, user)
    model_id = _model(db_session, created)
    _limit(db_session, created, pool, DAILY, 10, group_id=exhausted)
    _limit(db_session, created, pool, DAILY, 100, group_id=roomy)
    # Has no all-models pool, so it has no say in the all-models check.
    _limit(
        db_session,
        created,
        pool,
        DAILY,
        1,
        group_id=model_only,
        model_configuration_id=model_id,
    )

    _spend(db_session, teammate, 50)
    assert _blocked_scope(user) is None

    _spend(db_session, user, 100)
    assert _blocked_scope(user) == pool


def test_model_limit_blocks_only_its_model(
    db_session: Session, created: _Created
) -> None:
    user = _user(db_session, created)
    limited = _model(db_session, created)
    twin = _model(db_session, created)
    _limit(
        db_session,
        created,
        TokenRateLimitScope.GLOBAL,
        DAILY,
        10,
        model_configuration_id=limited,
    )

    _spend(db_session, user, 50, model_configuration_id=twin)
    assert _blocked_scope(user, limited) is None

    _spend(db_session, user, 10, model_configuration_id=limited)
    with pytest.raises(OnyxError) as exc_info:
        _user_is_rate_limited_by_global(limited)
    assert exc_info.value.extra is not None
    assert exc_info.value.extra["model"] == _MODEL_NAME
    assert _blocked_scope(user, twin) is None
    assert _blocked_scope(user) is None


def test_model_usage_counts_toward_all_models_limits(
    db_session: Session, created: _Created
) -> None:
    user = _user(db_session, created)
    model_id = _model(db_session, created)
    _limit(db_session, created, TokenRateLimitScope.USER, DAILY, 10)

    _spend(db_session, user, 10, model_configuration_id=model_id)
    assert _blocked_scope(user) == TokenRateLimitScope.USER


def test_alert_only_limits_never_block_or_win(
    db_session: Session, created: _Created
) -> None:
    user = _user(db_session, created)
    group = _group(db_session, created, user)
    alert = TokenRateLimitAction.ALERT_ONLY
    member = TokenRateLimitScope.USER_GROUP_MEMBER
    _limit(db_session, created, TokenRateLimitScope.USER, DAILY, 1, action=alert)
    _limit(db_session, created, member, DAILY, 10, group_id=group)
    _limit(db_session, created, member, DAILY, 1_000, group_id=group, action=alert)

    _spend(db_session, user, 5)
    assert _blocked_scope(user) is None

    # The alert row's larger value does not lift the group's block limit.
    _spend(db_session, user, 5)
    assert _blocked_scope(user) == member


@pytest.mark.parametrize("scope", list(TokenRateLimitScope))
def test_shared_model_budget_sums_only_selected_configurations(
    db_session: Session, created: _Created, scope: TokenRateLimitScope
) -> None:
    user = _user(db_session, created)
    group_id = None
    if scope in (TokenRateLimitScope.USER_GROUP, TokenRateLimitScope.USER_GROUP_MEMBER):
        group_id = _group(db_session, created, user)
    first, second, other = [_model(db_session, created) for _ in range(3)]
    limit = _limit(
        db_session,
        created,
        scope,
        DAILY,
        100,
        group_id=group_id,
        model_configuration_ids=[first, second],
    )

    _spend(db_session, user, 500, other)
    _spend(db_session, user, 40, first)
    assert _blocked_scope(user, second) is None

    _spend(db_session, user, 60, second)
    assert _blocked_scope(user, first) == scope
    assert _blocked_scope(user, second) == scope
    assert _blocked_scope(user, other) is None

    reset_token_rate_limit_usage(db_session, limit.id, datetime.now(timezone.utc))
    _spend(db_session, user, 50, second)
    assert _blocked_scope(user, first) is None
    _spend(db_session, user, 50, first)
    assert _blocked_scope(user, second) == scope


def test_a_check_reads_usage_once_for_every_limit(
    db_session: Session, created: _Created
) -> None:
    """The group pool check reads usage once for limits on different model
    sets, periods and units."""
    user = _user(db_session, created)
    group_id = _group(db_session, created, user)
    first, second = _model(db_session, created), _model(db_session, created)
    pool = TokenRateLimitScope.USER_GROUP
    _limit(
        db_session,
        created,
        pool,
        DAILY,
        100,
        group_id=group_id,
        model_configuration_ids=[first],
    )
    _limit(
        db_session,
        created,
        pool,
        WEEKLY,
        100,
        group_id=group_id,
        model_configuration_ids=[first, second],
    )
    monthly = _limit(db_session, created, pool, MONTHLY, 100, group_id=group_id)
    monthly.token_budget = 1_000
    db_session.commit()
    _spend(db_session, user, 60, first)
    _spend(db_session, user, 60, second)

    usage_queries: list[str] = []

    def _count(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        if "FROM user_usage" in statement:
            usage_queries.append(statement)

    event.listen(Engine, "before_cursor_execute", _count)
    try:
        with pytest.raises(OnyxError):
            ee_token_limit._user_is_rate_limited_by_group(user.id, first)
    finally:
        event.remove(Engine, "before_cursor_execute", _count)
    assert len(usage_queries) == 1


def test_a_user_check_reads_usage_through_the_user_index(
    db_session: Session, created: _Created
) -> None:
    """The per-user check must reach the partial user index, or it scans the
    usage of every user in the period."""
    user = _user(db_session, created)
    _limit(db_session, created, TokenRateLimitScope.USER, MONTHLY, 100)
    _spend(db_session, user, 1)

    usage_queries: list[tuple[str, Any]] = []

    def _capture(
        _conn: object, _cursor: object, statement: str, parameters: Any, *_: object
    ) -> None:
        if "FROM user_usage" in statement:
            usage_queries.append((statement, parameters))

    event.listen(Engine, "before_cursor_execute", _capture)
    try:
        ee_token_limit._user_is_rate_limited(user.id, None)
    finally:
        event.remove(Engine, "before_cursor_execute", _capture)

    [(statement, parameters)] = usage_queries
    cursor = db_session.connection().connection.cursor()
    cursor.execute("SET LOCAL enable_seqscan = off")
    cursor.execute(f"EXPLAIN {statement}", parameters)
    plan = "\n".join(row[0] for row in cursor.fetchall())
    db_session.rollback()
    assert "uq_user_usage_dims" in plan, plan


def test_deleting_a_model_shrinks_its_limits_and_drops_a_limit_left_empty(
    db_session: Session, created: _Created
) -> None:
    group = _group(db_session, created)
    kept, deleted = _model(db_session, created), _model(db_session, created)
    shared = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        DAILY,
        100,
        group_id=group,
        model_configuration_ids=[kept, deleted],
    ).id
    solo = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        WEEKLY,
        100,
        group_id=group,
        model_configuration_id=deleted,
    ).id
    everything = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        MONTHLY,
        100,
        group_id=group,
    ).id

    model = db_session.get(ModelConfiguration, deleted)
    assert model is not None
    remove_llm_provider(db_session, model.llm_provider_id)
    db_session.expire_all()

    shared_limit = db_session.get(TokenRateLimit, shared)
    assert shared_limit is not None
    assert shared_limit.model_ids == (kept,)
    assert db_session.get(TokenRateLimit, solo) is None
    all_models_limit = db_session.get(TokenRateLimit, everything)
    assert all_models_limit is not None and all_models_limit.all_models


def test_removing_a_model_clears_resets_and_merges_limits_left_alike(
    db_session: Session, created: _Created
) -> None:
    group = _group(db_session, created)
    kept, deleted = _model(db_session, created), _model(db_session, created)
    shared = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        DAILY,
        100,
        group_id=group,
        model_configuration_ids=[kept, deleted],
    )
    solo = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        DAILY,
        50,
        group_id=group,
        model_configuration_id=kept,
    )
    solo.token_budget = 7
    shared.usage_reset_at = datetime.now(timezone.utc)
    shared_id, solo_id = shared.id, solo.id
    db_session.add(
        TokenRateLimitUsageBaseline(
            token_rate_limit_id=shared_id, user_id=None, tokens=1, cost_cents=80
        )
    )
    db_session.commit()

    model = db_session.get(ModelConfiguration, deleted)
    assert model is not None
    remove_llm_provider(db_session, model.llm_provider_id)
    db_session.expire_all()

    # The reset's baselines counted the deleted model, so the reset goes; the
    # two limits now on the same model merge, keeping the smaller budgets.
    merged = db_session.get(TokenRateLimit, shared_id)
    assert merged is not None
    assert merged.model_ids == (kept,)
    assert merged.usage_reset_at is None
    assert (merged.cost_budget_cents, merged.token_budget) == (50, 7)
    assert db_session.get(TokenRateLimit, solo_id) is None
    assert not db_session.scalars(
        select(TokenRateLimitUsageBaseline).where(
            TokenRateLimitUsageBaseline.token_rate_limit_id == shared_id
        )
    ).all()


def test_a_merge_keeps_the_enforcing_limit_and_hides_none(
    db_session: Session, created: _Created
) -> None:
    """A disabled limit that merges into an enabled one must not keep its id:
    an edit or reset still aimed at it would change the budget that enforces."""
    group = _group(db_session, created)
    kept, deleted = _model(db_session, created), _model(db_session, created)
    hidden = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        DAILY,
        10,
        group_id=group,
        model_configuration_ids=[kept, deleted],
    )
    hidden.enabled = False
    hidden_id = hidden.id
    enforcing_id = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        DAILY,
        50,
        group_id=group,
        model_configuration_id=kept,
    ).id
    db_session.commit()

    model = db_session.get(ModelConfiguration, deleted)
    assert model is not None
    remove_llm_provider(db_session, model.llm_provider_id)
    db_session.expire_all()

    assert db_session.get(TokenRateLimit, hidden_id) is None
    merged = db_session.get(TokenRateLimit, enforcing_id)
    assert merged is not None
    assert merged.enabled and merged.cost_budget_cents == 50
    with pytest.raises(OnyxError) as exc_info:
        reset_token_rate_limit_usage(db_session, hidden_id, datetime.now(timezone.utc))
    assert exc_info.value.error_code is OnyxErrorCode.NOT_FOUND


def test_a_disabled_limit_the_card_hides_cannot_change(
    db_session: Session, created: _Created
) -> None:
    """A card with enabled limits shows only those, so a disabled one on it is
    not there for an edit or a reset."""
    group = _group(db_session, created)
    hidden = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        DAILY,
        10,
        group_id=group,
    )
    hidden.enabled = False
    hidden_id = hidden.id
    db_session.commit()
    _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        WEEKLY,
        50,
        group_id=group,
    )

    with pytest.raises(OnyxError) as exc_info:
        reset_token_rate_limit_usage(db_session, hidden_id, datetime.now(timezone.utc))
    assert exc_info.value.error_code is OnyxErrorCode.NOT_FOUND
    db_session.rollback()


def test_a_model_removal_holds_the_card_lock_a_save_takes(
    db_session: Session, created: _Created
) -> None:
    """A save checks for a duplicate under the card lock. The release holds the
    same lock, so no save can add a limit while the release merges the card."""
    model = _model(db_session, created)
    _limit(
        db_session,
        created,
        TokenRateLimitScope.GLOBAL,
        DAILY,
        100,
        model_configuration_id=model,
    )
    release_models_from_limits__no_commit(db_session, [model])
    try:
        with get_session_with_current_tenant() as other:
            other.execute(text("SET LOCAL lock_timeout = '200ms'"))
            with pytest.raises(OperationalError):
                lock_limit_card(other, TokenRateLimitScope.GLOBAL, None)
            other.rollback()
    finally:
        db_session.rollback()


def test_a_save_cannot_link_a_model_while_it_is_being_removed(
    db_session: Session, created: _Created
) -> None:
    """The release locks the model rows, so a save that links a model being
    deleted waits for the delete and cannot leave a limit behind it."""
    model = _model(db_session, created)
    limit_id = _limit(db_session, created, TokenRateLimitScope.GLOBAL, DAILY, 100).id
    release_models_from_limits__no_commit(db_session, [model])
    try:
        with get_session_with_current_tenant() as other:
            other.execute(text("SET LOCAL lock_timeout = '200ms'"))
            other.add(
                TokenRateLimit__ModelConfiguration(
                    token_rate_limit_id=limit_id, model_configuration_id=model
                )
            )
            with pytest.raises(OperationalError):
                other.flush()
            other.rollback()
    finally:
        db_session.rollback()


def _alerts(db_session: Session, limit_id: int) -> dict[object, Notification]:
    """The limit's alert notifications, by recipient."""
    db_session.expire_all()
    return {
        notification.user_id: notification
        for notification in db_session.scalars(
            select(Notification).where(
                Notification.notif_type == NotificationType.SPENDING_LIMIT_ALERT,
                Notification.additional_data["limit_id"].as_integer() == limit_id,
            )
        )
    }


def test_an_alert_notifies_admins_and_managers_once_and_never_blocks(
    db_session: Session, created: _Created
) -> None:
    admin = _user(db_session, created, is_admin=True)
    manager, member = _user(db_session, created), _user(db_session, created)
    group_id = _group(db_session, created, manager, member)
    db_session.execute(
        update(User__UserGroup)
        .where(User__UserGroup.user_id == manager.id)
        .values(is_manager=True)
    )
    db_session.commit()
    alert = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        DAILY,
        100,
        group_id=group_id,
        action=TokenRateLimitAction.ALERT_ONLY,
    )

    _spend(db_session, member, 60)
    ee_token_limit._user_is_rate_limited_by_group(member.id, None)
    assert not _alerts(db_session, alert.id)

    _spend(db_session, member, 60)
    ee_token_limit._user_is_rate_limited_by_group(member.id, None)
    alerts = _alerts(db_session, alert.id)
    links = {
        user_id: (notification.additional_data or {}).get("link")
        for user_id, notification in alerts.items()
    }
    # One link for every recipient, so the unique index dedupes any send.
    assert links[admin.id] == links[manager.id] == f"/admin/groups/{group_id}"
    assert member.id not in alerts
    assert "$1.00" in (alerts[admin.id].description or "")

    # Once per period, also from a process that did not send it.
    token_limit._notified_alerts.clear()
    ee_token_limit._user_is_rate_limited_by_group(member.id, None)
    assert len(_alerts(db_session, alert.id)) == len(alerts)


def test_an_alert_reaches_a_new_admin_once_and_a_promoted_manager_never_twice(
    db_session: Session, created: _Created, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The payload does not depend on the recipient's role: a manager who
    becomes an admin gets no second alert, and an admin added later gets one."""
    admin = _user(db_session, created, is_admin=True)
    manager, newcomer = _user(db_session, created), _user(db_session, created)
    group_id = _group(db_session, created, manager)
    db_session.execute(
        update(User__UserGroup)
        .where(User__UserGroup.user_id == manager.id)
        .values(is_manager=True)
    )
    db_session.commit()
    alert = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        DAILY,
        100,
        group_id=group_id,
        action=TokenRateLimitAction.ALERT_ONLY,
    )
    _spend(db_session, manager, 120)
    ee_token_limit._user_is_rate_limited_by_group(manager.id, None)
    first = _alerts(db_session, alert.id)
    assert {admin.id, manager.id} <= set(first)
    assert newcomer.id not in first

    admin_ids = token_limit.get_active_admin_user_ids
    monkeypatch.setattr(
        token_limit,
        "get_active_admin_user_ids",
        lambda db: [*admin_ids(db), manager.id, newcomer.id],
    )
    token_limit._notified_alerts.clear()
    ee_token_limit._user_is_rate_limited_by_group(manager.id, None)
    alerts = _alerts(db_session, alert.id)
    assert set(alerts) == set(first) | {newcomer.id}
    assert (alerts[manager.id].additional_data or {}).get("link") == (
        f"/admin/groups/{group_id}"
    )
    rows = db_session.scalars(
        select(Notification).where(
            Notification.notif_type == NotificationType.SPENDING_LIMIT_ALERT,
            Notification.additional_data["limit_id"].as_integer() == alert.id,
            Notification.user_id == manager.id,
        )
    ).all()
    assert len(rows) == 1


def test_an_alert_edited_to_other_models_alerts_again_in_the_period(
    db_session: Session, created: _Created
) -> None:
    """New models are a new budget, also a narrower set or all models: its
    alert is not the old one's."""
    admin = _user(db_session, created, is_admin=True)
    first, second = _model(db_session, created), _model(db_session, created)
    alert = _limit(
        db_session,
        created,
        TokenRateLimitScope.GLOBAL,
        DAILY,
        100,
        model_configuration_id=first,
        action=TokenRateLimitAction.ALERT_ONLY,
    )
    now = datetime.now(timezone.utc)
    window = token_limit.BudgetWindow(
        period=DAILY,
        unit=BudgetUnit.COST,
        budget=100,
        model_ids=(first,),
        limit_id=alert.id,
        action=TokenRateLimitAction.ALERT_ONLY,
    )
    window = window.model_copy(update={"model_ids": (first, second)})
    token_limit.notify_reached_alerts([(window, now)], now)
    # A narrower set and all models are new budgets too, not a match of the
    # notification sent for the wider set.
    for models in ((first,), ()):
        edited = window.model_copy(update={"model_ids": models})
        token_limit.notify_reached_alerts([(edited, now)], now)
    rows = db_session.scalars(
        select(Notification).where(
            Notification.notif_type == NotificationType.SPENDING_LIMIT_ALERT,
            Notification.additional_data["limit_id"].as_integer() == alert.id,
            Notification.user_id == admin.id,
        )
    ).all()
    assert len(rows) == 3


def test_a_per_user_alert_notifies_once_for_each_user_who_reaches_it(
    db_session: Session, created: _Created
) -> None:
    admin = _user(db_session, created, is_admin=True)
    alice, bob = _user(db_session, created), _user(db_session, created)
    alert = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER,
        DAILY,
        50,
        action=TokenRateLimitAction.ALERT_ONLY,
    )
    for user in (alice, bob, alice):
        _spend(db_session, user, 60)
        assert _blocked_scope(user) is None
    rows = db_session.scalars(
        select(Notification).where(
            Notification.notif_type == NotificationType.SPENDING_LIMIT_ALERT,
            Notification.additional_data["limit_id"].as_integer() == alert.id,
            Notification.user_id == admin.id,
        )
    ).all()
    assert sorted((row.additional_data or {})["user_id"] for row in rows) == sorted(
        [str(alice.id), str(bob.id)]
    )
    assert all("Reached by" in (row.description or "") for row in rows)


def test_a_percent_alert_fires_before_its_limit_blocks(
    db_session: Session, created: _Created
) -> None:
    admin = _user(db_session, created, is_admin=True)
    user = _user(db_session, created)
    _limit(db_session, created, TokenRateLimitScope.USER, DAILY, 100)
    alert = _limit(
        db_session,
        created,
        TokenRateLimitScope.USER,
        DAILY,
        100,
        action=TokenRateLimitAction.ALERT_ONLY,
    )
    alert.cost_budget_cents = None
    alert.threshold_percent = 50
    db_session.commit()

    _spend(db_session, user, 60)
    assert _blocked_scope(user) is None
    description = _alerts(db_session, alert.id)[admin.id].description or ""
    assert "$0.50" in description
    assert user.email in description

    _spend(db_session, user, 40)
    assert _blocked_scope(user) == TokenRateLimitScope.USER


def test_a_daily_and_a_weekly_period_starting_together_each_alert(
    db_session: Session, created: _Created
) -> None:
    admin = _user(db_session, created, is_admin=True)
    alert = _limit(
        db_session,
        created,
        TokenRateLimitScope.GLOBAL,
        DAILY,
        100,
        action=TokenRateLimitAction.ALERT_ONLY,
    )
    monday = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
    token_limit._notified_alerts.clear()
    for period in (DAILY, WEEKLY):
        window = BudgetWindow(
            period=period,
            unit=BudgetUnit.COST,
            budget=100,
            limit_id=alert.id,
            action=TokenRateLimitAction.ALERT_ONLY,
        )
        token_limit.notify_reached_alerts([(window, monday)], monday)
    periods = {
        (notification.additional_data or {}).get("period")
        for notification in db_session.scalars(
            select(Notification).where(
                Notification.user_id == admin.id,
                Notification.notif_type == NotificationType.SPENDING_LIMIT_ALERT,
                Notification.additional_data["limit_id"].as_integer() == alert.id,
            )
        )
    }
    assert periods == {DAILY.value, WEEKLY.value}


def test_a_workspace_block_does_not_hide_a_model_alert(
    db_session: Session, created: _Created
) -> None:
    """The check before a request picks its model raises first, so it checks
    the model alerts too."""
    admin = _user(db_session, created, is_admin=True)
    user = _user(db_session, created)
    model = _model(db_session, created)
    _limit(db_session, created, TokenRateLimitScope.GLOBAL, DAILY, 100)
    alert = _limit(
        db_session,
        created,
        TokenRateLimitScope.GLOBAL,
        DAILY,
        50,
        model_configuration_id=model,
        action=TokenRateLimitAction.ALERT_ONLY,
    )
    token_limit._notified_alerts.clear()

    _spend(db_session, user, 120, model)
    with pytest.raises(OnyxError) as exc_info:
        _user_is_rate_limited_by_global(None)
    assert exc_info.value.error_code is OnyxErrorCode.RATE_LIMITED
    assert admin.id in _alerts(db_session, alert.id)


def test_a_model_alert_alone_turns_on_the_check_before_the_model(
    db_session: Session, created: _Created
) -> None:
    """Without it, a model alert is checked only when a request uses that
    model again."""
    model = _model(db_session, created)
    alert = _limit(
        db_session,
        created,
        TokenRateLimitScope.GLOBAL,
        DAILY,
        50,
        model_configuration_id=model,
        action=TokenRateLimitAction.ALERT_ONLY,
    )
    # Uncommitted: only this session sees the other limits turned off.
    db_session.execute(
        update(TokenRateLimit)
        .where(TokenRateLimit.id != alert.id)
        .values(enabled=False)
    )
    try:
        assert enforced_token_rate_limit_exists(db_session, is_model_limit=False)
    finally:
        db_session.rollback()


def test_deactivated_group_manager_does_not_receive_alert(
    db_session: Session, created: _Created
) -> None:
    from onyx.db.token_limit import fetch_group_manager_ids

    active_mgr = _user(db_session, created)
    inactive_mgr = _user(db_session, created)
    inactive_mgr.is_active = False
    db_session.commit()
    group_id = _group(db_session, created, active_mgr, inactive_mgr)
    db_session.execute(
        update(User__UserGroup)
        .where(User__UserGroup.user_group_id == group_id)
        .values(is_manager=True)
    )
    db_session.commit()

    managers = set(fetch_group_manager_ids(db_session, group_id))
    assert active_mgr.id in managers
    assert inactive_mgr.id not in managers


def test_reset_alert_only_limit_fires_again_in_same_period(
    db_session: Session, created: _Created
) -> None:
    admin = _user(db_session, created, is_admin=True)
    alert = _limit(
        db_session,
        created,
        TokenRateLimitScope.GLOBAL,
        DAILY,
        100,
        action=TokenRateLimitAction.ALERT_ONLY,
    )
    now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    token_limit._notified_alerts.clear()
    first_window = BudgetWindow(
        period=DAILY,
        unit=BudgetUnit.COST,
        budget=100,
        limit_id=alert.id,
        action=TokenRateLimitAction.ALERT_ONLY,
    )
    token_limit.notify_reached_alerts([(first_window, now)], now)
    reset_window = first_window.model_copy(
        update={"usage_reset_at": datetime(2026, 12, 18, 13, tzinfo=timezone.utc)}
    )
    token_limit.notify_reached_alerts([(reset_window, now)], now)

    rows = db_session.scalars(
        select(Notification).where(
            Notification.notif_type == NotificationType.SPENDING_LIMIT_ALERT,
            Notification.additional_data["limit_id"].as_integer() == alert.id,
            Notification.user_id == admin.id,
        )
    ).all()
    assert len(rows) == 2


def test_service_account_usage_budget_ignores_per_user_and_group_limits(
    db_session: Session, created: _Created
) -> None:
    from onyx.db.enums import AccountType

    service = _user(db_session, created)
    service.account_type = AccountType.SERVICE_ACCOUNT
    db_session.commit()
    group_id = _group(db_session, created, service)
    _limit(db_session, created, TokenRateLimitScope.USER, DAILY, 50)
    _limit(
        db_session,
        created,
        TokenRateLimitScope.USER_GROUP,
        DAILY,
        75,
        group_id=group_id,
    )
    _limit(db_session, created, TokenRateLimitScope.GLOBAL, DAILY, 500)

    budget = _user_cost_budget(db_session, str(service.id))
    assert budget is not None
    assert budget.budget_cents == pytest.approx(500.0)
