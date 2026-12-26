from collections.abc import Generator
from datetime import datetime, timezone

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

import ee.onyx.server.query_and_chat.token_limit as ee_token_limit
import onyx.server.query_and_chat.token_limit as token_limit
from onyx.configs.constants import TokenRateLimitPeriod, TokenRateLimitScope
from onyx.db.enums import AccountType
from onyx.db.llm_usage import LLMUsageRecord
from onyx.db.models import TokenRateLimit, User, UserUsage
from onyx.db.user_usage import get_period_window_start, record_user_usage
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.tracing.flows import LLMFlow
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user

pytestmark = pytest.mark.usefixtures("tenant_context")


def _token_limit(scope: TokenRateLimitScope) -> TokenRateLimit:
    return TokenRateLimit(
        enabled=True,
        token_budget=1,
        cost_budget_cents=None,
        period=TokenRateLimitPeriod.DAILY,
        scope=scope,
    )


def _record_over_budget_usage(db_session: Session, user: User) -> None:
    record_user_usage(
        db_session=db_session,
        user_id=str(user.id),
        usage=LLMUsageRecord(
            model="service-account-budget-test-model",
            flow=LLMFlow.CHAT_RESPONSE.value,
            provider=None,
            model_configuration_id=None,
            input_tokens=1_500,
            output_tokens=500,
            cache_read_tokens=0,
            cost_cents=0.0,
            window_start=get_period_window_start(
                datetime.now(timezone.utc), TokenRateLimitPeriod.DAILY
            ),
        ),
    )
    db_session.commit()


@pytest.fixture
def users_over_a_per_user_budget(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[User, User], None, None]:
    standard = create_test_user(db_session, "budget-scope-standard")
    service = create_test_user(
        db_session, "budget-scope-service", account_type=AccountType.SERVICE_ACCOUNT
    )
    for user in (standard, service):
        _record_over_budget_usage(db_session, user)

    monkeypatch.setattr(
        ee_token_limit,
        "fetch_member_allowance",
        lambda *_, **__: token_limit.budget_windows(
            [_token_limit(TokenRateLimitScope.USER)]
        ),
    )
    monkeypatch.setattr(
        ee_token_limit, "_user_is_rate_limited_by_group", lambda *_, **__: None
    )
    monkeypatch.setattr(
        token_limit, "fetch_enforced_token_rate_limits", lambda *_, **__: []
    )

    yield standard, service

    db_session.rollback()
    db_session.execute(
        delete(UserUsage).where(UserUsage.user_id.in_([standard.id, service.id]))
    )
    delete_test_user(db_session, standard, service)
    db_session.commit()


def test_standard_user_over_per_user_budget_is_limited(
    users_over_a_per_user_budget: tuple[User, User],
) -> None:
    standard, _ = users_over_a_per_user_budget

    with pytest.raises(OnyxError) as exc_info:
        ee_token_limit._check_spend_limits(standard, None)

    assert exc_info.value.error_code is OnyxErrorCode.RATE_LIMITED
    assert exc_info.value.extra is not None
    assert exc_info.value.extra["scope"] == TokenRateLimitScope.USER.value


def test_service_account_is_not_held_to_per_user_budget(
    users_over_a_per_user_budget: tuple[User, User],
) -> None:
    _, service = users_over_a_per_user_budget

    ee_token_limit._check_spend_limits(service, None)


def test_service_account_is_still_held_to_global_budget(
    users_over_a_per_user_budget: tuple[User, User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, service = users_over_a_per_user_budget
    monkeypatch.setattr(
        token_limit,
        "fetch_enforced_token_rate_limits",
        lambda *_, **__: [_token_limit(TokenRateLimitScope.GLOBAL)],
    )

    with pytest.raises(OnyxError) as exc_info:
        ee_token_limit._check_spend_limits(service, None)

    assert exc_info.value.error_code is OnyxErrorCode.RATE_LIMITED
    assert exc_info.value.extra is not None
    assert exc_info.value.extra["scope"] == TokenRateLimitScope.GLOBAL.value
