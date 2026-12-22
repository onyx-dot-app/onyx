"""The spending limits admin API end to end: limits are added, changed and
removed one at a time, invalid limits are rejected, a group's per-member limit on one model blocks only that model in a
chat turn, and the effective-limits view names where each budget comes from."""

import os
import time
from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import select

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ModelConfiguration, UserUsage
from onyx.llm.override_models import LLMOverride
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.managers.mock_llm import MOCK_LLM_MODEL_NAME
from tests.integration.common_utils.managers.spending_limits import (
    SpendingLimitsManager,
)
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.managers.user_group import UserGroupManager
from tests.integration.common_utils.test_models import DATestUser

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_EE_TESTS", "").lower() != "true",
    reason="Spending limits are an enterprise feature",
)

# Drain thread flushes usage on a ~2s interval; give it generous headroom.
_USAGE_TIMEOUT_SECONDS = 45
_TINY_COST_CENTS = 0.001
_SECOND_MODEL = "mock-model-second"


@pytest.fixture
def clear_workspace_cards(admin_user: DATestUser) -> Generator[None, None, None]:
    yield
    everything = SpendingLimitsManager.get_all(admin_user)
    for card in (everything.workspace_pool, everything.workspace_per_user):
        for limit in card.limits:
            SpendingLimitsManager.delete_limit(limit.id, admin_user).raise_for_status()


def _model_configuration_id(provider_id: int, name: str) -> int:
    with get_session_with_current_tenant() as db_session:
        return db_session.execute(
            select(ModelConfiguration.id).where(
                ModelConfiguration.llm_provider_id == provider_id,
                ModelConfiguration.name == name,
            )
        ).scalar_one()


def _wait_for_model_usage(model_configuration_id: int) -> None:
    deadline = time.monotonic() + _USAGE_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        with get_session_with_current_tenant() as db_session:
            if db_session.scalar(
                select(UserUsage.id).where(
                    UserUsage.model_configuration_id == model_configuration_id
                )
            ):
                return
        time.sleep(1)
    raise AssertionError("the usage recorder never landed a row for the model")


def test_limits_round_trip_and_reject_invalid_limits(
    admin_user: DATestUser,
    clear_workspace_cards: None,  # noqa: ARG001
) -> None:
    provider = LLMProviderManager.create(user_performing_action=admin_user)
    model_id = provider.model_configuration_ids[0]
    path = "workspace/per-user"

    SpendingLimitsManager.add_limit(
        path, {"period": "DAILY", "cost_budget_cents": 500}, admin_user
    )
    SpendingLimitsManager.add_limit(
        path,
        {
            "period": "MONTHLY",
            "token_budget": 2_000,
            "model_configuration_ids": [model_id],
        },
        admin_user,
    )
    card = SpendingLimitsManager.add_limit(
        path,
        {"period": "MONTHLY", "action": "ALERT_ONLY", "threshold_percent": 80},
        admin_user,
    )
    assert card.enabled
    assert sorted(
        (limit.period, tuple(limit.model_configuration_ids)) for limit in card.limits
    ) == [("DAILY", ()), ("MONTHLY", ()), ("MONTHLY", (model_id,))]
    model_limit = next(limit for limit in card.limits if limit.model_names)
    daily = next(limit for limit in card.limits if limit.period == "DAILY")

    changed = SpendingLimitsManager.patch_limit(
        daily.id, {"period": "WEEKLY", "token_budget": 900}, admin_user
    )
    changed.raise_for_status()
    weekly = next(
        limit for limit in changed.json()["limits"] if limit["id"] == daily.id
    )
    assert weekly["period"] == "WEEKLY"
    assert weekly["cost_budget_cents"] is None
    assert weekly["token_budget"] == 900

    card = SpendingLimitsManager.set_card_enabled(path, False, admin_user)
    assert not card.enabled
    assert len(card.limits) == 3
    assert SpendingLimitsManager.set_card_enabled(path, True, admin_user).enabled

    SpendingLimitsManager.delete_limit(model_limit.id, admin_user).raise_for_status()
    everything = SpendingLimitsManager.get_all(admin_user)
    assert len(everything.workspace_per_user.limits) == 2

    duplicate = SpendingLimitsManager.post_limit(
        path, {"period": "WEEKLY", "cost_budget_cents": 10}, admin_user
    )
    assert duplicate.status_code == 409

    unknown_model = SpendingLimitsManager.post_limit(
        "workspace/pool",
        {"period": "DAILY", "token_budget": 500, "model_configuration_ids": [-1]},
        admin_user,
    )
    assert unknown_model.status_code == 400

    # The mock model has no catalog price, so a cost budget on it can never trip.
    assert model_id in everything.unpriced_model_configuration_ids
    unpriced = SpendingLimitsManager.post_limit(
        "workspace/pool",
        {
            "period": "DAILY",
            "cost_budget_cents": 500,
            "model_configuration_ids": [model_id],
        },
        admin_user,
    )
    assert unpriced.status_code == 400
    assert "cost override" in unpriced.json()["detail"]

    percentage_block = SpendingLimitsManager.post_limit(
        "workspace/pool", {"period": "DAILY", "threshold_percent": 50}, admin_user
    )
    assert percentage_block.status_code == 422


def test_group_member_model_limit_blocks_only_that_model(
    admin_user: DATestUser,
) -> None:
    provider = LLMProviderManager.create(
        user_performing_action=admin_user, model_names=[_SECOND_MODEL]
    )
    limited_model = _model_configuration_id(provider.id, MOCK_LLM_MODEL_NAME)
    # The mock model has no catalog price, so an admin price gives it a cost.
    client.post(
        f"{API_SERVER_URL}/admin/cost-overrides",
        json={
            "model_configuration_id": limited_model,
            "input_cost_per_mtok": 1.0,
            "output_cost_per_mtok": 1.0,
        },
        headers=admin_user.headers,
    ).raise_for_status()
    member = UserManager.create(name=f"spending_limit_member_{uuid4().hex[:8]}")
    group = UserGroupManager.create(
        user_performing_action=admin_user, user_ids=[member.id]
    )
    UserGroupManager.wait_for_sync(
        user_performing_action=admin_user, user_groups_to_check=[group]
    )
    SpendingLimitsManager.add_limit(
        f"groups/{group.id}/per-member",
        {
            "period": "DAILY",
            "cost_budget_cents": _TINY_COST_CENTS,
            "model_configuration_ids": [limited_model],
        },
        admin_user,
    )

    session = ChatSessionManager.create(user_performing_action=member)
    first = ChatSessionManager.send_message(
        chat_session_id=session.id,
        message="Reply with a single word.",
        user_performing_action=member,
    )
    assert first.error is None, first.error
    _wait_for_model_usage(limited_model)

    blocked = ChatSessionManager.send_message(
        chat_session_id=session.id,
        message="Again.",
        user_performing_action=member,
        parent_message_id=first.assistant_message_id,
    )
    assert blocked.error is not None
    assert blocked.error.error_code == "RATE_LIMITED"
    assert blocked.error.details["scope"] == "user_group_member"
    assert blocked.error.details["model"]

    other_session = ChatSessionManager.create(user_performing_action=member)
    other_model = ChatSessionManager.send_message(
        chat_session_id=other_session.id,
        message="Reply with a single word.",
        user_performing_action=member,
        llm_override=LLMOverride(
            model_provider=provider.name, model_version=_SECOND_MODEL
        ),
    )
    assert other_model.error is None, other_model.error

    effective = SpendingLimitsManager.get_effective(member.id, admin_user)
    assert [
        (limit.model_configuration_ids, limit.scope, limit.user_group_id)
        for limit in effective.allowances
    ] == [([limited_model], "user_group_member", group.id)]
