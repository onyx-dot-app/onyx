from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.background.celery.tasks.memory_dreaming import tasks
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

MODULE = "onyx.background.celery.tasks.memory_dreaming.tasks"


@contextmanager
def _session() -> Iterator[MagicMock]:
    yield MagicMock()


@pytest.fixture()
def dream(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    monkeypatch.setattr(f"{MODULE}.get_default_utility_llm", MagicMock())
    monkeypatch.setattr(f"{MODULE}.load_settings", MagicMock())
    monkeypatch.setattr(f"{MODULE}.get_session_with_current_tenant", _session)
    monkeypatch.setattr(f"{MODULE}.fetch_user_by_id", MagicMock())
    for check in (
        "check_token_rate_limits",
        "check_model_spend_limits",
        "check_llm_cost_limit_for_provider",
    ):
        monkeypatch.setattr(f"{MODULE}.{check}", MagicMock())
    dream = MagicMock()
    dream.return_value.applied = []
    dream.return_value.skipped = []
    monkeypatch.setattr(f"{MODULE}.dream_user_memory", dream)
    return dream


@pytest.mark.parametrize(
    "check",
    [
        None,
        "check_token_rate_limits",
        "check_model_spend_limits",
        "check_llm_cost_limit_for_provider",
    ],
)
def test_only_a_user_within_every_budget_is_dreamed(
    dream: MagicMock, monkeypatch: pytest.MonkeyPatch, check: str | None
) -> None:
    if check is not None:
        monkeypatch.setattr(
            f"{MODULE}.{check}",
            MagicMock(side_effect=OnyxError(OnyxErrorCode.RATE_LIMITED, "over")),
        )
    tasks.dream_user_memory_task(tenant_id="public", user_id=str(uuid4()))
    assert dream.call_count == (1 if check is None else 0)


def test_dreaming_turned_off_by_the_admin(
    dream: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        f"{MODULE}.load_settings",
        MagicMock(return_value=MagicMock(memory_dreaming_enabled=False)),
    )
    find_users = MagicMock()
    monkeypatch.setattr(f"{MODULE}.users_with_recent_chats", find_users)
    # The stubs read a bound task's `self` as an argument.
    tasks.check_for_memory_dreaming.run(tenant_id="public")  # ty: ignore[invalid-argument-type]
    find_users.assert_not_called()
    # Dreams queued before the admin turned it off do not run either.
    tasks.dream_user_memory_task(tenant_id="public", user_id=str(uuid4()))
    dream.assert_not_called()


def test_without_a_dreaming_model_the_chat_model_dreams(
    dream: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat_llm = MagicMock()
    monkeypatch.setattr(
        f"{MODULE}.get_default_utility_llm", MagicMock(return_value=None)
    )
    monkeypatch.setattr(f"{MODULE}.get_default_llm", MagicMock(return_value=chat_llm))
    tasks.dream_user_memory_task(tenant_id="public", user_id=str(uuid4()))
    assert dream.call_args.args[1] is chat_llm
