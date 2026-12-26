import threading
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.background.celery.tasks.memory_dreaming import tasks
from onyx.background.periodic_poller import _build_periodic_tasks
from onyx.db.api_key import ApiKeyChatScope
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

MODULE = "onyx.background.celery.tasks.memory_dreaming.tasks"


@contextmanager
def _session() -> Iterator[MagicMock]:
    yield MagicMock()


@pytest.fixture()
def dream(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    monkeypatch.setattr(f"{MODULE}.get_default_utility_llm", MagicMock())
    monkeypatch.setattr(f"{MODULE}.load_memory_enabled", lambda: True)
    monkeypatch.setattr(f"{MODULE}.get_session_with_current_tenant", _session)
    monkeypatch.setattr(f"{MODULE}.get_cache_backend", MagicMock())
    monkeypatch.setattr(f"{MODULE}.fetch_user_by_id", MagicMock())
    monkeypatch.setattr(
        f"{MODULE}.fetch_user_preferences",
        MagicMock(return_value=MagicMock(enable_memory_tool=True)),
    )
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
    tasks.dream_user_memory_task(
        tenant_id="public", user_id=str(uuid4()), now="2026-12-07T00:00:00+00:00"
    )
    assert dream.call_count == (1 if check is None else 0)


def test_memory_turned_off_by_the_admin_stops_dreams(
    dream: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{MODULE}.load_memory_enabled", lambda: False)
    find_users = MagicMock()
    monkeypatch.setattr(f"{MODULE}.users_with_recent_chats", find_users)
    # The stubs read a bound task's `self` as an argument.
    tasks.check_for_memory_dreaming.run(tenant_id="public")  # ty: ignore[invalid-argument-type]
    find_users.assert_not_called()
    # Dreams queued before the admin turned it off do not run either.
    tasks.dream_user_memory_task(
        tenant_id="public", user_id=str(uuid4()), now="2026-12-07T00:00:00+00:00"
    )
    dream.assert_not_called()


def test_without_a_dreaming_model_the_chat_model_dreams(
    dream: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat_llm = MagicMock()
    monkeypatch.setattr(
        f"{MODULE}.get_default_utility_llm", MagicMock(return_value=None)
    )
    monkeypatch.setattr(f"{MODULE}.get_default_llm", MagicMock(return_value=chat_llm))
    tasks.dream_user_memory_task(
        tenant_id="public", user_id=str(uuid4()), now="2026-12-07T00:00:00+00:00"
    )
    assert dream.call_args.args[1] is chat_llm


def test_a_user_who_turned_off_the_memory_tool_after_queueing_is_not_dreamed(
    dream: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        f"{MODULE}.fetch_user_preferences",
        MagicMock(return_value=MagicMock(enable_memory_tool=False)),
    )
    tasks.dream_user_memory_task(
        tenant_id="public", user_id=str(uuid4()), now="2026-12-07T00:00:00+00:00"
    )
    dream.assert_not_called()


@pytest.mark.parametrize(
    ("allowed_persona_ids", "can_read_chat_history", "dreamed"),
    [(None, True, True), (None, False, False), ([1], True, False)],
)
def test_a_key_whose_history_became_private_after_queueing_is_not_dreamed(
    dream: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    allowed_persona_ids: list[int] | None,
    can_read_chat_history: bool,
    dreamed: bool,
) -> None:
    monkeypatch.setattr(
        f"{MODULE}.fetch_api_key_chat_scope",
        MagicMock(
            return_value=ApiKeyChatScope(
                allowed_persona_ids=allowed_persona_ids,
                can_read_chat_history=can_read_chat_history,
            )
        ),
    )
    tasks.dream_user_memory_task(
        tenant_id="public", user_id=str(uuid4()), now="2026-12-07T00:00:00+00:00"
    )
    assert dream.called == dreamed


def test_lite_runs_each_dream_without_celery(
    dream: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    users = [uuid4(), uuid4()]
    monkeypatch.setattr(
        f"{MODULE}.users_with_recent_chats", MagicMock(return_value=users)
    )
    tasks.run_memory_dreaming_inline("public")
    assert [call.args[0] for call in dream.call_args_list] == users


def test_the_lite_poller_runs_dreaming() -> None:
    assert "memory-dreaming" in [task.name for task in _build_periodic_tasks()]


def test_both_schedulers_dream_once_a_day(
    dream: MagicMock,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Beat runs the checker hourly (cloud stretches that); a cache key with a
    day's expiry lets only the first run of the day queue dreams."""
    started: set[str] = set()

    def set_if_absent(key: str, _value: int, ex: int) -> bool:  # noqa: ARG001
        if key in started:
            return False
        started.add(key)
        return True

    monkeypatch.setattr(
        f"{MODULE}.get_cache_backend",
        MagicMock(return_value=MagicMock(set_if_absent=set_if_absent)),
    )
    find_users = MagicMock(return_value=[])
    monkeypatch.setattr(f"{MODULE}.users_with_recent_chats", find_users)
    for _ in range(3):
        tasks.check_for_memory_dreaming.run(tenant_id="public")  # ty: ignore[invalid-argument-type]
    assert find_users.call_count == 1
    # A Lite deployment that also runs Celery: the inline run sees the claim.
    tasks.run_memory_dreaming_inline("public")
    assert find_users.call_count == 1


def test_the_lite_poller_dreams_off_its_own_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from onyx.background import periodic_poller

    release = threading.Event()
    calls: list[str] = []

    def slow_dreams(tenant_id: str) -> None:
        calls.append(tenant_id)
        release.wait(5)

    monkeypatch.setattr(f"{MODULE}.run_memory_dreaming_inline", slow_dreams)
    # Its own registry, so the threads this test starts do not outlive it.
    monkeypatch.setattr(periodic_poller, "_DREAMING_THREADS", [])
    periodic_poller._run_memory_dreaming()
    # The poller returns at once, and a second start waits for the first.
    try:
        periodic_poller._run_memory_dreaming()
    finally:
        release.set()
        for thread in periodic_poller._DREAMING_THREADS:
            thread.join(5)
    assert len(calls) == 1


def test_a_failed_queueing_lets_the_next_check_retry(
    dream: MagicMock,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = MagicMock()
    cache.set_if_absent.return_value = True
    monkeypatch.setattr(f"{MODULE}.get_cache_backend", MagicMock(return_value=cache))
    monkeypatch.setattr(
        f"{MODULE}.users_with_recent_chats",
        MagicMock(side_effect=RuntimeError("database down")),
    )
    with pytest.raises(RuntimeError):
        tasks.check_for_memory_dreaming.run(tenant_id="public")  # ty: ignore[invalid-argument-type]
    cache.delete.assert_called_once()


def test_a_failed_inline_selection_lets_the_next_check_retry(
    dream: MagicMock,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = MagicMock()
    cache.set_if_absent.return_value = True
    monkeypatch.setattr(f"{MODULE}.get_cache_backend", MagicMock(return_value=cache))
    monkeypatch.setattr(
        f"{MODULE}.users_with_recent_chats",
        MagicMock(side_effect=RuntimeError("database down")),
    )
    with pytest.raises(RuntimeError):
        tasks.run_memory_dreaming_inline("public")
    cache.delete.assert_called_once()
