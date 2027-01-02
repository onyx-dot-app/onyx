"""Resetting a spending limit's usage against real rows: after a reset, a limit
counts exactly the usage recorded after it (per pool, or per user for per-user
limits), stays enforced, keeps its reset and baselines across a card replace,
and stays exact when a member leaves the pool or an admin deletes a user's
usage. The group route resets only a pool of a group the caller manages; the
route permissions themselves are pinned in route_contract_manifest.json."""

from collections.abc import Callable, Generator
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

import ee.onyx.server.query_and_chat.token_limit as ee_token_limit
from ee.onyx.db.token_limit import (
    reset_token_rate_limit_usage,
    update_token_rate_limit,
)
from ee.onyx.server.spending_limits.api import (
    _card,
    get_spending_limits,
    reset_spending_limit_usage,
)
from ee.onyx.server.spending_limits.models import SpendingLimitRequest
from onyx.auth.permissions import _TOKEN_ALLOWED
from onyx.configs.constants import (
    TokenRateLimitAction,
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.db.enums import Permission, SystemUsageAttribution
from onyx.db.llm_usage import LLMUsageRecord
from onyx.db.models import (
    TokenRateLimit,
    TokenRateLimitUsageBaseline,
    User,
    User__UserGroup,
    UserGroup,
    UserUsage,
)
from onyx.db.system_usage import record_system_usage
from onyx.db.token_limit import fetch_pool_usage_baselines
from onyx.db.user_usage import (
    get_usage_bucket_start,
    record_user_usage,
    reset_user_usage,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.usage.api import _user_cost_budget
from onyx.server.query_and_chat.token_limit import (
    budget_windows,
    check_budget_windows,
)
from onyx.tracing.flows import LLMFlow
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user

pytestmark = pytest.mark.usefixtures("tenant_context")

_MODEL_NAME = "spend-limit-usage-reset-model"
_POOL = TokenRateLimitScope.USER_GROUP
_MEMBER = TokenRateLimitScope.USER_GROUP_MEMBER
DAILY = TokenRateLimitPeriod.DAILY
WEEKLY = TokenRateLimitPeriod.WEEKLY


class _Created:
    def __init__(self) -> None:
        self.users: list[User] = []
        self.group_ids: list[int] = []
        self.limit_ids: list[int] = []


@pytest.fixture
def created(db_session: Session) -> Generator[_Created, None, None]:
    created = _Created()
    yield created
    db_session.rollback()
    db_session.execute(
        delete(TokenRateLimit).where(
            TokenRateLimit.id.in_(created.limit_ids)
            | TokenRateLimit.user_group_id.in_(created.group_ids)
        )
    )
    db_session.execute(delete(UserUsage).where(UserUsage.model == _MODEL_NAME))
    db_session.execute(
        delete(User__UserGroup).where(
            User__UserGroup.user_group_id.in_(created.group_ids)
        )
    )
    db_session.execute(delete(UserGroup).where(UserGroup.id.in_(created.group_ids)))
    delete_test_user(db_session, *created.users)
    db_session.commit()


def _user(db_session: Session, created: _Created, is_admin: bool = False) -> User:
    user = create_test_user(
        db_session, f"spend-limit-reset-{uuid4().hex[:8]}", is_admin=is_admin
    )
    created.users.append(user)
    return user


def _group(
    db_session: Session, created: _Created, manager: User, *members: User
) -> int:
    group = UserGroup(name=f"spend-limit-reset-{uuid4().hex}", is_up_to_date=True)
    db_session.add(group)
    db_session.flush()
    created.group_ids.append(group.id)
    db_session.add(
        User__UserGroup(user_id=manager.id, user_group_id=group.id, is_manager=True)
    )
    for member in members:
        db_session.add(User__UserGroup(user_id=member.id, user_group_id=group.id))
    db_session.commit()
    db_session.refresh(manager)
    return group.id


def _limit(
    db_session: Session,
    created: _Created,
    scope: TokenRateLimitScope,
    group_id: int | None,
    usage_reset_at: datetime | None = None,
) -> int:
    limit = TokenRateLimit(
        enabled=True,
        cost_budget_cents=100,
        period=DAILY,
        scope=scope,
        user_group_id=group_id,
        usage_reset_at=usage_reset_at,
    )
    db_session.add(limit)
    db_session.commit()
    created.limit_ids.append(limit.id)
    return limit.id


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
            provider="spend-limit-usage-reset-provider",
            model_configuration_id=model_configuration_id,
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cost_cents=cost_cents,
            window_start=get_usage_bucket_start(datetime.now(timezone.utc)),
        ),
    )
    db_session.commit()


def _blocked(check: Callable[[UUID, int | None], None], user_id: UUID) -> bool:
    try:
        check(user_id, None)
    except OnyxError as e:
        assert e.error_code is OnyxErrorCode.RATE_LIMITED
        return True
    return False


def _pool_used(db_session: Session, group_id: int) -> float | None:
    return _card(db_session, _POOL, group_id).limits[0].used_cost_cents


def _baselines(db_session: Session, limit_id: int) -> dict[UUID | None, float]:
    return {
        baseline.user_id: baseline.cost_cents
        for baseline in db_session.scalars(
            select(TokenRateLimitUsageBaseline).where(
                TokenRateLimitUsageBaseline.token_rate_limit_id == limit_id
            )
        )
    }


def _card_limit(
    db_session: Session, scope: TokenRateLimitScope, group_id: int
) -> dict[TokenRateLimitPeriod, TokenRateLimit]:
    db_session.expire_all()
    return {
        limit.period: limit
        for limit in db_session.scalars(
            select(TokenRateLimit).where(
                TokenRateLimit.scope == scope,
                TokenRateLimit.user_group_id == group_id,
            )
        )
    }


def test_pool_counts_only_usage_after_reset(
    db_session: Session, created: _Created
) -> None:
    manager = _user(db_session, created)
    group_id = _group(db_session, created, manager)
    limit_id = _limit(db_session, created, _POOL, group_id)
    by_group = ee_token_limit._user_is_rate_limited_by_group
    _spend(db_session, manager, 150)
    assert _blocked(by_group, manager.id)

    card = reset_spending_limit_usage(
        limit_id=limit_id, user=manager, db_session=db_session
    )
    assert card.limits[0].used_cost_cents == 0
    assert not _blocked(by_group, manager.id)

    _spend(db_session, manager, 60)
    assert _pool_used(db_session, group_id) == 60
    assert not _blocked(by_group, manager.id)

    # The daily limit stays enforced once usage after the reset fills it.
    _spend(db_session, manager, 40)
    assert _pool_used(db_session, group_id) == 100
    assert _blocked(by_group, manager.id)
    assert (
        db_session.scalar(
            select(UserUsage.cost_cents).where(UserUsage.user_id == manager.id)
        )
        == 250
    )


def test_pool_usage_on_the_card_has_the_stored_precision(
    db_session: Session, created: _Created
) -> None:
    """Per-model subtotals add as floats. The card rounds them as enforcement
    does, so a pool that blocks shows as reached."""
    manager = _user(db_session, created)
    group_id = _group(db_session, created, manager)
    _limit(db_session, created, _POOL, group_id)
    # Not foreign keys: usage keeps the id of a model that is gone.
    _spend(db_session, manager, 0.3, model_configuration_id=990_001)
    _spend(db_session, manager, 0.6, model_configuration_id=990_002)
    assert _pool_used(db_session, group_id) == 0.9


def test_the_list_reads_every_group_card_at_once(
    db_session: Session, created: _Created, executed_sql: list[str]
) -> None:
    admin = _user(db_session, created, is_admin=True)

    def add_group(cost_cents: float) -> int:
        member = _user(db_session, created)
        group_id = _group(db_session, created, member)
        _limit(db_session, created, _POOL, group_id)
        _limit(db_session, created, _MEMBER, group_id)
        if cost_cents:
            _spend(db_session, member, cost_cents)
        return group_id

    def pools_used() -> dict[int, float | None]:
        db_session.expire_all()
        _ = admin.effective_permissions
        executed_sql.clear()
        listed = get_spending_limits(admin, db_session)
        return {
            group.user_group_id: group.pool.limits[0].used_cost_cents
            for group in listed.groups
            if group.user_group_id in created.group_ids
        }

    first = add_group(30)
    # The first read fills the price override cache.
    pools_used()
    assert pools_used() == {first: 30}
    one_group = len(executed_sql)

    second, unused = add_group(45), add_group(0)

    assert pools_used() == {first: 30, second: 45, unused: 0}
    assert len(executed_sql) == one_group


def test_the_usage_tab_counts_pool_cost_as_enforcement_does(
    db_session: Session, created: _Created
) -> None:
    """0.3 cents on the reset day with a 0.2-cent baseline is 0.1 cents used.
    In float cents that is a hair under 0.1, which left room on a 0.1-cent
    budget that enforcement counts as reached."""
    user = _user(db_session, created)
    limit = TokenRateLimit(
        enabled=True,
        cost_budget_cents=0.1,
        period=DAILY,
        scope=TokenRateLimitScope.GLOBAL,
        usage_reset_at=datetime.now(timezone.utc),
    )
    db_session.add(limit)
    db_session.flush()
    created.limit_ids.append(limit.id)
    db_session.add(
        TokenRateLimitUsageBaseline(
            token_rate_limit_id=limit.id,
            user_id=user.id,
            cost_cents=0.2,
            tokens=0,
        )
    )
    db_session.commit()
    _spend(db_session, user, 0.3)
    budget = _user_cost_budget(db_session, str(user.id))
    assert budget is not None
    assert budget.remaining_cents == 0


def test_a_percent_alert_on_the_card_counts_from_its_limits_reset(
    db_session: Session, created: _Created
) -> None:
    """The card reports a percentage alert's usage as enforcement counts it:
    from its BLOCK limit's reset."""
    manager = _user(db_session, created)
    group_id = _group(db_session, created, manager)
    block_id = _limit(db_session, created, _POOL, group_id)
    alert = TokenRateLimit(
        enabled=True,
        period=DAILY,
        scope=_POOL,
        user_group_id=group_id,
        action=TokenRateLimitAction.ALERT_ONLY,
        threshold_percent=50,
    )
    db_session.add(alert)
    db_session.commit()
    created.limit_ids.append(alert.id)
    _spend(db_session, manager, 60)
    reset_token_rate_limit_usage(db_session, block_id, datetime.now(timezone.utc))
    views = {view.id: view for view in _card(db_session, _POOL, group_id).limits}
    assert views[alert.id].used_cost_cents == views[block_id].used_cost_cents == 0


def test_a_model_limit_with_no_models_is_not_a_percent_alerts_base_on_the_card(
    db_session: Session, created: _Created
) -> None:
    """A model removal can leave a model BLOCK row with no models. The card
    keeps the all-models BLOCK row as the alert's base, as enforcement does."""
    manager = _user(db_session, created)
    group_id = _group(db_session, created, manager)
    block_id = _limit(db_session, created, _POOL, group_id)
    stale = TokenRateLimit(
        enabled=True,
        cost_budget_cents=500,
        period=DAILY,
        scope=_POOL,
        user_group_id=group_id,
        all_models=False,
    )
    alert = TokenRateLimit(
        enabled=True,
        period=DAILY,
        scope=_POOL,
        user_group_id=group_id,
        action=TokenRateLimitAction.ALERT_ONLY,
        threshold_percent=50,
    )
    db_session.add_all([stale, alert])
    db_session.commit()
    created.limit_ids.extend([stale.id, alert.id])
    _spend(db_session, manager, 60)
    reset_token_rate_limit_usage(db_session, block_id, datetime.now(timezone.utc))
    views = {view.id: view for view in _card(db_session, _POOL, group_id).limits}
    assert views[alert.id].used_cost_cents == 0


def test_an_emptied_percent_alert_shows_no_usage_on_the_card(
    db_session: Session, created: _Created
) -> None:
    """A model removal can leave a percentage alert with no models. Its key
    then equals the all-models key, but it is not an all-models alert."""
    manager = _user(db_session, created)
    group_id = _group(db_session, created, manager)
    _limit(db_session, created, _POOL, group_id)
    alert = TokenRateLimit(
        enabled=True,
        period=DAILY,
        scope=_POOL,
        user_group_id=group_id,
        action=TokenRateLimitAction.ALERT_ONLY,
        threshold_percent=50,
        all_models=False,
    )
    db_session.add(alert)
    db_session.commit()
    created.limit_ids.append(alert.id)
    _spend(db_session, manager, 60)
    views = {view.id: view for view in _card(db_session, _POOL, group_id).limits}
    assert views[alert.id].used_cost_cents is None


def test_pool_still_counts_after_a_member_leaves(
    db_session: Session, created: _Created
) -> None:
    manager = _user(db_session, created)
    leaver = _user(db_session, created)
    group_id = _group(db_session, created, manager, leaver)
    limit_id = _limit(db_session, created, _POOL, group_id)
    by_group = ee_token_limit._user_is_rate_limited_by_group
    _spend(db_session, leaver, 100)
    reset_spending_limit_usage(limit_id=limit_id, user=manager, db_session=db_session)

    db_session.execute(
        delete(User__UserGroup).where(
            User__UserGroup.user_id == leaver.id,
            User__UserGroup.user_group_id == group_id,
        )
    )
    db_session.commit()
    _spend(db_session, manager, 60)
    assert _pool_used(db_session, group_id) == 60
    _spend(db_session, manager, 40)
    assert _blocked(by_group, manager.id)


def test_deleting_usage_drops_the_users_baselines(
    db_session: Session, created: _Created
) -> None:
    admin = _user(db_session, created, is_admin=True)
    member = _user(db_session, created)
    group_id = _group(db_session, created, admin, member)
    limit_id = _limit(db_session, created, _MEMBER, group_id)
    per_user = ee_token_limit._user_is_rate_limited
    _spend(db_session, member, 150)
    reset_spending_limit_usage(limit_id=limit_id, user=admin, db_session=db_session)

    reset_user_usage(
        db_session,
        str(member.id),
        get_usage_bucket_start(datetime.now(timezone.utc)),
    )
    db_session.commit()
    assert _baselines(db_session, limit_id) == {}

    _spend(db_session, member, 100)
    assert _blocked(per_user, member.id)


def test_per_member_reset_keeps_a_baseline_per_user(
    db_session: Session, created: _Created
) -> None:
    admin = _user(db_session, created, is_admin=True)
    heavy = _user(db_session, created)
    light = _user(db_session, created)
    group_id = _group(db_session, created, admin, heavy, light)
    limit_id = _limit(db_session, created, _MEMBER, group_id)
    per_user = ee_token_limit._user_is_rate_limited
    _spend(db_session, heavy, 150)
    _spend(db_session, light, 20)
    assert _blocked(per_user, heavy.id)

    reset_spending_limit_usage(limit_id=limit_id, user=admin, db_session=db_session)
    assert _baselines(db_session, limit_id) == {heavy.id: 150, light.id: 20}
    assert not _blocked(per_user, heavy.id)

    _spend(db_session, light, 90)
    assert not _blocked(per_user, light.id)
    _spend(db_session, light, 10)
    assert _blocked(per_user, light.id)
    _spend(db_session, heavy, 99)
    assert not _blocked(per_user, heavy.id)


def test_a_new_amount_keeps_the_reset_and_a_new_period_drops_it(
    db_session: Session, created: _Created
) -> None:
    admin = _user(db_session, created, is_admin=True)
    member = _user(db_session, created)
    group_id = _group(db_session, created, admin, member)
    pool_id = _limit(db_session, created, _POOL, group_id)
    member_id = _limit(db_session, created, _MEMBER, group_id)
    _spend(db_session, member, 30)
    reset_spending_limit_usage(limit_id=pool_id, user=admin, db_session=db_session)
    reset_spending_limit_usage(limit_id=member_id, user=admin, db_session=db_session)
    reset_at = _card_limit(db_session, _POOL, group_id)[DAILY].usage_reset_at
    assert reset_at is not None

    for limit_id in (pool_id, member_id):
        update_token_rate_limit(
            db_session,
            limit_id,
            SpendingLimitRequest(period=DAILY, cost_budget_cents=500),
        )
    assert _card_limit(db_session, _POOL, group_id)[DAILY].usage_reset_at == reset_at
    assert _baselines(db_session, pool_id) == {member.id: 30}
    assert _baselines(db_session, member_id) == {member.id: 30}

    for limit_id in (pool_id, member_id):
        update_token_rate_limit(
            db_session,
            limit_id,
            SpendingLimitRequest(period=WEEKLY, cost_budget_cents=500),
        )
    assert _card_limit(db_session, _POOL, group_id)[WEEKLY].usage_reset_at is None
    assert _baselines(db_session, pool_id) == {}
    assert _baselines(db_session, member_id) == {}


def test_a_workspace_reset_also_clears_usage_with_no_user(
    db_session: Session, created: _Created
) -> None:
    """System usage has no user but counts toward the workspace pool."""
    limit_id = _limit(db_session, created, TokenRateLimitScope.GLOBAL, None)
    limit = db_session.get(TokenRateLimit, limit_id)
    assert limit is not None
    limit.cost_budget_cents = 500_000
    db_session.commit()
    record_system_usage(
        db_session=db_session,
        attribution=SystemUsageAttribution.UNATTRIBUTED,
        usage=LLMUsageRecord(
            model=_MODEL_NAME,
            flow=LLMFlow.CHAT_RESPONSE.value,
            provider="spend-limit-usage-reset-provider",
            model_configuration_id=None,
            input_tokens=1,
            output_tokens=1,
            cache_read_tokens=0,
            cost_cents=1_000_000,
            window_start=get_usage_bucket_start(datetime.now(timezone.utc)),
        ),
    )
    db_session.commit()

    def exhausted() -> bool:
        db_session.expire_all()
        limits = db_session.scalars(
            select(TokenRateLimit).where(TokenRateLimit.id == limit_id)
        ).all()
        windows = budget_windows(
            limits, None, fetch_pool_usage_baselines(db_session, limits)
        )
        now = datetime.now(timezone.utc)
        return bool(check_budget_windows(db_session, windows, now))

    assert exhausted()
    reset_token_rate_limit_usage(db_session, limit_id, datetime.now(timezone.utc))
    assert not exhausted()
    assert None in _baselines(db_session, limit_id)


def test_a_manager_resets_only_their_own_pool(
    db_session: Session, created: _Created
) -> None:
    manager = _user(db_session, created)
    other_manager = _user(db_session, created)
    group_id = _group(db_session, created, manager)
    other_group_id = _group(db_session, created, other_manager)
    pool_id = _limit(db_session, created, _POOL, group_id)
    member_limit_id = _limit(db_session, created, _MEMBER, group_id)
    other_pool_id = _limit(db_session, created, _POOL, other_group_id)

    # Another group's limit is not even visible: the same 404 as a missing one.
    for limit_id, error_code in (
        (member_limit_id, OnyxErrorCode.INSUFFICIENT_PERMISSIONS),
        (other_pool_id, OnyxErrorCode.NOT_FOUND),
    ):
        with pytest.raises(OnyxError) as exc_info:
            reset_spending_limit_usage(
                limit_id=limit_id, user=manager, db_session=db_session
            )
        assert exc_info.value.error_code is error_code
        db_session.rollback()
    assert _card_limit(db_session, _POOL, other_group_id)[DAILY].usage_reset_at is None
    assert _card_limit(db_session, _MEMBER, group_id)[DAILY].usage_reset_at is None

    reset_spending_limit_usage(limit_id=pool_id, user=manager, db_session=db_session)
    assert _card_limit(db_session, _POOL, group_id)[DAILY].usage_reset_at is not None


def test_a_group_scoped_token_cannot_reset_a_workspace_limit(
    db_session: Session, created: _Created
) -> None:
    """An admin's token scoped to group management reaches the route, but a
    workspace limit needs a token that allows full admin access."""
    admin = _user(db_session, created, is_admin=True)
    limit_id = _limit(db_session, created, TokenRateLimitScope.GLOBAL, None)
    token = _TOKEN_ALLOWED.set(frozenset({Permission.MANAGE_USER_GROUPS.value}))
    try:
        with pytest.raises(OnyxError) as exc_info:
            reset_spending_limit_usage(
                limit_id=limit_id, user=admin, db_session=db_session
            )
    finally:
        _TOKEN_ALLOWED.reset(token)
    assert exc_info.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS


def test_a_percent_alert_is_reset_through_its_limit(
    db_session: Session, created: _Created
) -> None:
    """A percentage alert counts its BLOCK limit's usage from that limit's
    reset, so a reset of the alert itself would change nothing."""
    alert = TokenRateLimit(
        enabled=True,
        period=DAILY,
        scope=TokenRateLimitScope.GLOBAL,
        action=TokenRateLimitAction.ALERT_ONLY,
        threshold_percent=50,
    )
    db_session.add(alert)
    db_session.commit()
    created.limit_ids.append(alert.id)
    with pytest.raises(OnyxError) as exc_info:
        reset_token_rate_limit_usage(db_session, alert.id, datetime.now(timezone.utc))
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT
    db_session.rollback()


def test_unknown_limit_is_not_found(db_session: Session, created: _Created) -> None:
    admin = _user(db_session, created, is_admin=True)
    with pytest.raises(OnyxError) as exc_info:
        reset_spending_limit_usage(
            limit_id=2_000_000_000, user=admin, db_session=db_session
        )
    assert exc_info.value.error_code is OnyxErrorCode.NOT_FOUND


def test_percent_alert_card_display_tracks_paired_block_reset(
    db_session: Session, created: _Created
) -> None:
    admin = _user(db_session, created, is_admin=True)
    member = _user(db_session, created)
    group_id = _group(db_session, created, admin, member)
    block_id = _limit(db_session, created, _POOL, group_id)
    alert = TokenRateLimit(
        enabled=True,
        period=DAILY,
        scope=_POOL,
        user_group_id=group_id,
        action=TokenRateLimitAction.ALERT_ONLY,
        threshold_percent=50,
    )
    db_session.add(alert)
    db_session.commit()
    created.limit_ids.append(alert.id)

    _spend(db_session, member, 60)
    card_before = _card(db_session, _POOL, group_id)
    alert_before = next(lim for lim in card_before.limits if lim.id == alert.id)
    assert alert_before.used_cost_cents == pytest.approx(60.0)

    reset_spending_limit_usage(limit_id=block_id, user=admin, db_session=db_session)
    card_after = _card(db_session, _POOL, group_id)
    alert_after = next(lim for lim in card_after.limits if lim.id == alert.id)
    assert alert_after.used_cost_cents == pytest.approx(0.0)


def test_default_group_per_member_limit_writes_are_rejected(
    db_session: Session, created: _Created
) -> None:
    from onyx.db.models import UserGroup

    admin = _user(db_session, created, is_admin=True)
    default_group = UserGroup(
        name=f"default-test-{uuid4().hex[:8]}",
        is_up_to_date=True,
        is_up_for_deletion=False,
        is_default=True,
    )
    db_session.add(default_group)
    db_session.commit()
    created.group_ids.append(default_group.id)

    member_limit_id = _limit(db_session, created, _MEMBER, default_group.id)
    with pytest.raises(OnyxError) as exc_info:
        reset_spending_limit_usage(
            limit_id=member_limit_id, user=admin, db_session=db_session
        )
    assert exc_info.value.error_code is OnyxErrorCode.CONFLICT
    db_session.rollback()
