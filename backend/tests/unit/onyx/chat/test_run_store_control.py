"""Synchronous ownership checks reject expired leases and retry transient cache failures."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Any, Literal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.agents.models import (
    AgentCompletion,
    ExecutionStatus,
    RunFailure,
    RunFailureKind,
    RunProgress,
    RunState,
    RunStatus,
    StepRecord,
    ToolExecutionRecord,
)
from onyx.agents.runtime import Run
from onyx.cache.interface import CacheBackend
from onyx.chat import run_store
from onyx.chat.models import (
    AgentResultState,
    ChatBranch,
    ChatInbox,
    ChatResponseSnapshot,
    ParkedRun,
    ResponseOwner,
)
from onyx.chat.run_store import ChatRunStore, _OwnedRun, _OwnerLease
from onyx.db.models import User
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import AssistantMessage, ToolResultMessage
from onyx.llm.models import ToolCall as ModelToolCall
from onyx.tools.interface import Tool


class Clock:
    now = 0.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def ownership(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[ChatRunStore, _OwnerLease, MagicMock, MagicMock, Clock]:
    clock = Clock()
    monkeypatch.setattr(run_store, "time", clock)
    cache = MagicMock(spec=CacheBackend)
    cache.exists.return_value = False
    cache.get.return_value = None
    cache.renew_if_value.return_value = True
    store = ChatRunStore(
        tenant_id="tenant",
        chat_session_id=uuid4(),
        response_id=1,
        visible_response_ids=[],
        cache=cache,
        follow_up_steps=4,
        user=User(),
        persona_id=0,
        control_cache=cache,
    )
    lease = _OwnerLease(ResponseOwner(token=uuid4(), root_message_id=1))
    run = MagicMock(spec=Run)
    store._leases[1] = lease
    store._owned[1] = _OwnedRun(run, lease)
    return store, lease, run, cache, clock


def test_transient_renewal_failure_retries_without_cancelling(
    ownership: tuple[ChatRunStore, _OwnerLease, MagicMock, MagicMock, Clock],
) -> None:
    store, lease, run, cache, clock = ownership
    cache.renew_if_value.side_effect = [ConnectionError("offline"), True]
    clock.now = 10
    store.poll_control()
    assert lease.error is None
    clock.now = 10.5
    store.poll_control()
    assert cache.renew_if_value.call_count == 1
    clock.now = 11
    store.poll_control()
    assert lease.refreshed == 11
    run.cancel.assert_not_called()


def test_confirmed_ownership_loss_cancels_without_retry(
    ownership: tuple[ChatRunStore, _OwnerLease, MagicMock, MagicMock, Clock],
) -> None:
    store, lease, run, cache, clock = ownership
    cache.renew_if_value.return_value = False
    clock.now = 10
    store.poll_control()
    assert lease.error is not None
    run.cancel.assert_called_once()
    assert cache.renew_if_value.call_count == 1


@pytest.mark.parametrize("operation", ["renewal", "stop"])
def test_slow_cache_response_cannot_revive_expired_ownership(
    ownership: tuple[ChatRunStore, _OwnerLease, MagicMock, MagicMock, Clock],
    operation: Literal["renewal", "stop"],
) -> None:
    store, lease, run, cache, clock = ownership

    def renew(_key: str, _value: bytes, _ttl: int) -> bool:
        clock.now = 55
        return True

    def read_stop(_key: str) -> bytes | None:
        clock.now = 55
        return None

    if operation == "renewal":
        cache.renew_if_value.side_effect = renew
        clock.now = 10
    else:
        cache.get.side_effect = read_stop
    store.poll_control()
    assert isinstance(lease.error, TimeoutError)
    assert lease.refreshed == 0
    run.cancel.assert_called_once()
    reads = cache.get.call_count
    renewals = cache.renew_if_value.call_count
    clock.now = 56
    store.poll_control()
    assert lease.refreshed == 0
    assert cache.get.call_count == reads
    assert cache.renew_if_value.call_count == renewals


def test_renewal_ttl_starts_before_response_arrives(
    ownership: tuple[ChatRunStore, _OwnerLease, MagicMock, MagicMock, Clock],
) -> None:
    store, lease, run, cache, clock = ownership

    def renew(_key: str, _value: bytes, _ttl: int) -> bool:
        clock.now = 14
        return True

    cache.renew_if_value.side_effect = renew
    clock.now = 10
    store.poll_control()
    assert lease.refreshed == 10
    run.cancel.assert_not_called()


def test_stop_read_failure_retries_without_invalidating_lease(
    ownership: tuple[ChatRunStore, _OwnerLease, MagicMock, MagicMock, Clock],
) -> None:
    store, lease, run, cache, _ = ownership
    cache.get.side_effect = [ConnectionError("offline"), b"requested", None]
    store.poll_control()
    assert lease.error is None
    run.cancel.assert_not_called()
    store.poll_control()
    run.cancel.assert_called_once()


def test_root_and_child_control_calls_use_the_callers_thread(
    ownership: tuple[ChatRunStore, _OwnerLease, MagicMock, MagicMock, Clock],
) -> None:
    store, _, root, cache, clock = ownership
    child = MagicMock(spec=Run)
    child_lease = _OwnerLease(ResponseOwner(token=uuid4(), root_message_id=1))
    store._leases[2] = child_lease
    store._owned[2] = _OwnedRun(child, child_lease)
    calling_thread = threading.current_thread()
    checks: list[str] = []
    renewals: list[str] = []

    def read_stop(key: str) -> bytes | None:
        assert threading.current_thread() is calling_thread
        checks.append(key)
        return b"requested" if key == run_store._stop_key(2) else None

    def renew(key: str, _value: bytes, _ttl: int) -> bool:
        assert threading.current_thread() is calling_thread
        renewals.append(key)
        return True

    cache.get.side_effect = read_stop
    cache.renew_if_value.side_effect = renew
    clock.now = 10
    store.poll_control()
    assert checks == [run_store._stop_key(1), run_store._stop_key(2)]
    assert renewals == [run_store._owner_key(1), run_store._owner_key(2)]
    root.cancel.assert_not_called()
    child.cancel.assert_called_once()


def test_saved_child_tool_calls_keep_their_tool_id_and_display_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = MagicMock(spec=CacheBackend)
    name = "mcp__my__srv__create_issue"
    tool = MagicMock(spec=Tool, id=7, approval=None)
    tool.name = name
    store = ChatRunStore(
        tenant_id="tenant",
        chat_session_id=uuid4(),
        response_id=1,
        visible_response_ids=[],
        cache=cache,
        follow_up_steps=4,
        control_cache=cache,
        user=User(),
        persona_id=0,
        tools=[tool],
    )
    call = ModelToolCall(id="call", name=name, arguments={})
    snapshot = RunState(
        run_id="2",
        agent_id="child",
        parent_run_id="1",
        status=RunStatus.COMPLETE,
        steps=[
            StepRecord(
                message=AssistantMessage(id="2:0", content=[call]),
                generation_status=ExecutionStatus.COMPLETE,
                tools={
                    call.id: ToolExecutionRecord(
                        status=ExecutionStatus.COMPLETE,
                        result=ToolResultMessage(
                            tool_call_id=call.id, tool_name=name, content="created"
                        ),
                        display_name="create_issue",
                    )
                },
            )
        ],
    )
    projected: list[ChatResponseSnapshot] = []
    project = run_store.project_response

    def capture(*args: Any, **kwargs: Any) -> ChatResponseSnapshot:
        projected.append(project(*args, **kwargs))
        raise RuntimeError("projected")

    monkeypatch.setattr(run_store, "project_response", capture)
    monkeypatch.setattr(run_store, "_ownership_lock", lambda *_: nullcontext())
    lease = _OwnerLease(ResponseOwner(token=uuid4(), root_message_id=1))
    cache.get.side_effect = lambda key: (
        lease.owner.model_dump_json().encode()
        if key == run_store._owner_key(2)
        else None
    )
    run = MagicMock(spec=Run)
    run.id = "2"
    run.snapshot.return_value = snapshot
    with pytest.raises(RuntimeError, match="projected"):
        store._save_output(_OwnedRun(run, lease))
    [display] = projected
    assert [info.tool_id for info in display.tool_calls] == [7]
    assert display.response is not None
    assert display.response.steps[0].tools[call.id].display_name == "create_issue"


@pytest.mark.parametrize("final_step", [False, True])
def test_every_step_receives_a_bounded_number_of_child_results(
    monkeypatch: pytest.MonkeyPatch, final_step: bool
) -> None:
    cache = MagicMock(spec=CacheBackend)
    chat_id = uuid4()
    store = ChatRunStore(
        tenant_id="tenant",
        chat_session_id=chat_id,
        response_id=1,
        visible_response_ids=[],
        cache=cache,
        follow_up_steps=4,
        control_cache=cache,
        user=User(),
        persona_id=0,
    )
    finished = [
        AgentResultState(
            recipient_id=chat_id,
            agent_id=chat_id,
            response_id=index,
            root_response_id=1,
            status=RunStatus.COMPLETE,
        )
        for index in range(2, 2 + run_store.MAX_AGENT_COMPLETIONS_PER_STEP + 1)
    ]
    monkeypatch.setattr(
        run_store, "get_session_with_tenant", lambda **_: nullcontext(MagicMock())
    )
    monkeypatch.setattr(run_store, "read_run_inputs", lambda *_, **__: ([], finished))
    monkeypatch.setattr(
        run_store,
        "read_agent_completions",
        lambda _session, ids: [
            AgentCompletion(
                agent_path="/root/child",
                run_id=str(response_id),
                status=RunStatus.COMPLETE,
            )
            for response_id in ids
        ],
    )
    run = Run.from_snapshot(
        RunState(
            run_id="1",
            agent_id="parent",
            status=RunStatus.COMPLETE,
            progress=RunProgress(
                step_index=3 if final_step else 2,
                step_limit=4,
            ),
        )
    )

    received = store.receive_inputs(run)

    # The final step is bounded too; the run reads the rest in later steps.
    assert len(received) == run_store.MAX_AGENT_COMPLETIONS_PER_STEP


def test_the_agent_cap_counts_runs_of_a_later_turn_on_the_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = MagicMock(spec=CacheBackend)
    chat_id = uuid4()
    store = ChatRunStore(
        tenant_id="tenant",
        chat_session_id=chat_id,
        response_id=1,
        visible_response_ids=[1],
        cache=cache,
        follow_up_steps=4,
        control_cache=cache,
        user=User(),
        persona_id=0,
    )
    later = ChatBranch(chat_session_id=chat_id, message_ids=[3, 1])
    counted: list[list[int]] = []

    def active(_session: object, message_ids: list[int]) -> list[int]:
        counted.append(list(message_ids))
        return list(range(run_store.MAX_RUNNING_AGENTS))

    monkeypatch.setattr(run_store, "lock_agent", lambda *_: None)
    monkeypatch.setattr(
        run_store, "get_selected_branch", lambda *_: (MagicMock(), later)
    )
    monkeypatch.setattr(run_store, "active_agent_response_ids", active)

    assert not store._lock_background_capacity(MagicMock())
    assert counted == [[3, 1]]


def test_concurrent_save_snapshots_inside_ownership_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A writer waiting on the ownership lock must snapshot after acquiring it,
    not before, so it cannot overwrite a newer recorded tool result."""
    cache = MagicMock(spec=CacheBackend)
    store = ChatRunStore(
        tenant_id="tenant",
        chat_session_id=uuid4(),
        response_id=1,
        visible_response_ids=[],
        cache=cache,
        follow_up_steps=4,
        control_cache=cache,
        user=User(),
        persona_id=0,
    )
    call = ModelToolCall(id="wait", name="wait_agent", arguments={})
    before_result = RunState(
        run_id="1",
        agent_id="root",
        status=RunStatus.RUNNING,
        steps=[
            StepRecord(
                message=AssistantMessage(id="1:0", content=[call]),
                generation_status=ExecutionStatus.COMPLETE,
                tools={call.id: ToolExecutionRecord(status=ExecutionStatus.RUNNING)},
            )
        ],
    )
    after_result = RunState(
        run_id="1",
        agent_id="root",
        status=RunStatus.RUNNING,
        steps=[
            StepRecord(
                message=AssistantMessage(id="1:0", content=[call]),
                generation_status=ExecutionStatus.COMPLETE,
                tools={
                    call.id: ToolExecutionRecord(
                        status=ExecutionStatus.COMPLETE,
                        result=ToolResultMessage(
                            tool_call_id=call.id, tool_name="wait_agent", content="done"
                        ),
                    )
                },
            )
        ],
    )
    current = [before_result]
    run = MagicMock(spec=Run)
    run.id = "1"
    run.snapshot.side_effect = lambda **_: current[0]
    lease = _OwnerLease(ResponseOwner(token=uuid4(), root_message_id=1))
    cache.get.return_value = lease.owner.model_dump_json().encode()
    store._leases[1] = lease
    store._owned[1] = _OwnedRun(run, lease)

    lock = threading.Lock()
    waiting = threading.Event()
    saved_results: list[ToolResultMessage | None] = []

    @contextmanager
    def fake_ownership_lock(_cache: object, _response_id: int) -> Iterator[None]:
        waiting.set()
        with lock:
            yield

    def fake_save_record(_session: object, _root_id: int, record: Any) -> None:
        tool = record.steps[0].tools[call.id]
        if tool.result is None:
            raise ValueError("Response update cannot discard recorded results")
        saved_results.append(tool.result)

    monkeypatch.setattr(run_store, "_ownership_lock", fake_ownership_lock)
    monkeypatch.setattr(
        run_store, "get_session_with_tenant", lambda **_: nullcontext(MagicMock())
    )
    monkeypatch.setattr(run_store, "check_checkpoint_owner__no_commit", lambda *_: None)
    monkeypatch.setattr(run_store, "save_response_record__no_commit", fake_save_record)

    errors: list[BaseException] = []

    def worker() -> None:
        try:
            store.save(run)
        except BaseException as exc:
            errors.append(exc)

    with lock:
        thread = threading.Thread(target=worker)
        thread.start()
        assert waiting.wait(5)
        current[0] = after_result
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert not errors, f"Unexpected error: {errors[0]!r}"
    assert len(saved_results) == 1
    assert saved_results[0] is not None
    assert saved_results[0].content == "done"


def test_root_intermediate_save_keeps_checkpoint_for_root_response_finalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An intermediate `_save_output` on the root run must not delete the
    checkpoint when `_root_response` owns finalization, even if the snapshot
    taken inside `_ownership_lock` observes a terminal status."""
    cache = MagicMock(spec=CacheBackend)
    root_response = MagicMock()
    store = ChatRunStore(
        tenant_id="tenant",
        chat_session_id=uuid4(),
        response_id=1,
        visible_response_ids=[],
        cache=cache,
        follow_up_steps=4,
        control_cache=cache,
        user=User(),
        persona_id=0,
        root_response=root_response,
    )
    terminal = RunState(
        run_id="1",
        agent_id="root",
        status=RunStatus.COMPLETE,
        steps=[
            StepRecord(
                message=AssistantMessage(id="1:0", content=[]),
                generation_status=ExecutionStatus.COMPLETE,
            )
        ],
    )
    run = MagicMock(spec=Run)
    run.id = "1"
    run.snapshot.return_value = terminal
    lease = _OwnerLease(ResponseOwner(token=uuid4(), root_message_id=1))
    cache.get.return_value = lease.owner.model_dump_json().encode()
    finished: list[int] = []
    monkeypatch.setattr(run_store, "_ownership_lock", lambda *_: nullcontext())
    monkeypatch.setattr(
        run_store, "get_session_with_tenant", lambda **_: nullcontext(MagicMock())
    )
    monkeypatch.setattr(run_store, "check_checkpoint_owner__no_commit", lambda *_: None)
    monkeypatch.setattr(
        run_store,
        "finish_checkpoint__no_commit",
        lambda _session, response_id: finished.append(response_id) or [],
    )
    monkeypatch.setattr(run_store, "save_response_record__no_commit", lambda *_: None)

    store._save_output(_OwnedRun(run, lease))
    assert finished == []


@pytest.mark.parametrize(
    ("saved_family", "resumes"),
    [(None, True), (ToolFamily.CLAUDE, True), (ToolFamily.OPENAI, False)],
)
def test_delegated_parked_program_resumes_only_on_its_tool_family(
    monkeypatch: pytest.MonkeyPatch, saved_family: ToolFamily | None, resumes: bool
) -> None:
    """A delegated agent's parked program calls the sandbox shell of the tool
    family that it was saved with; a host of another family ends the run as a
    response that cannot continue. A run that parked without a program saves
    no family and resumes on any host."""
    cache = MagicMock(spec=CacheBackend)
    cache.lock.return_value.acquire.return_value = True
    store = ChatRunStore(
        tenant_id="tenant",
        chat_session_id=uuid4(),
        response_id=2,
        visible_response_ids=[1],
        cache=cache,
        follow_up_steps=4,
        user=User(),
        persona_id=0,
        control_cache=cache,
        model_configuration_id=7,
        tool_family=ToolFamily.CLAUDE,
    )
    store._coordinator = MagicMock()
    store._pending_dispatch = True
    agent_id = uuid4()
    parked = ParkedRun(
        agent_id=str(agent_id),
        response_id=5,
        root_response_id=1,
        model_configuration_id=3,
        tool_family=saved_family,
    )
    inbox = ChatInbox(
        branch=ChatBranch(chat_session_id=store.chat_session_id, message_ids=[2, 1]),
        selected_response_id=2,
        resumable_runs=[parked],
    )
    monkeypatch.setattr(store, "_read_inbox", lambda: (inbox, False))
    monkeypatch.setattr(
        run_store, "get_session_with_tenant", lambda **_: nullcontext(MagicMock())
    )
    monkeypatch.setattr(run_store, "delegated_owners", lambda *_: {agent_id: "agent:1"})
    resume = MagicMock()
    monkeypatch.setattr(store, "resume", resume)
    failed: list[tuple[int, RunFailure]] = []
    monkeypatch.setattr(
        run_store,
        "fail_suspended_response",
        lambda _cache, _tenant, response_id, failure: failed.append(
            (response_id, failure)
        ),
    )

    store._dispatch_messages()

    if resumes:
        resume.assert_called_once()
        assert failed == []
    else:
        resume.assert_not_called()
        assert failed == [
            (
                5,
                RunFailure(
                    kind=RunFailureKind.EXECUTION,
                    message=run_store.RESUME_FAILED_MESSAGE,
                ),
            )
        ]


def test_child_release_keeps_owned_work_visible_during_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`has_owned_work` stays True until `on_child_released` returns, even if
    the control thread clears `_pending_dispatch` while the callback runs."""
    cache = MagicMock(spec=CacheBackend)
    cache.lock.return_value.acquire.return_value = True
    cache.get.return_value = None
    observed_during_callback: list[bool] = []

    def on_child_released() -> None:
        store._dispatch_messages()
        observed_during_callback.append(store.has_owned_work)

    store = ChatRunStore(
        tenant_id="tenant",
        chat_session_id=uuid4(),
        response_id=1,
        visible_response_ids=[],
        cache=cache,
        follow_up_steps=4,
        user=User(),
        persona_id=0,
        control_cache=cache,
        on_child_released=on_child_released,
    )
    store._coordinator = MagicMock()
    inbox = ChatInbox(
        branch=ChatBranch(chat_session_id=store.chat_session_id, message_ids=[1]),
        selected_response_id=1,
    )
    monkeypatch.setattr(store, "_read_inbox", lambda: (inbox, True))
    monkeypatch.setattr(
        run_store, "get_session_with_tenant", lambda **_: nullcontext(MagicMock())
    )
    monkeypatch.setattr(run_store, "interrupt_ownerless_responses", lambda *_: False)
    monkeypatch.setattr(run_store, "session_ancestors", lambda *_: {})
    monkeypatch.setattr(run_store, "delegated_owners", lambda *_: {})
    monkeypatch.setattr(run_store, "ownerless_response_ids", lambda *_: [])

    child_lease = _OwnerLease(ResponseOwner(token=uuid4(), root_message_id=1))
    child_run = MagicMock(spec=Run)
    child_run.status = RunStatus.COMPLETE
    store._leases[2] = child_lease
    store._owned[2] = _OwnedRun(child_run, child_lease)

    store.release("2")

    assert observed_during_callback == [True]
    assert store.has_owned_work is False


def test_child_release_clears_owned_work_when_callback_raises() -> None:
    cache = MagicMock(spec=CacheBackend)
    cache.lock.return_value.acquire.return_value = True
    cache.get.return_value = None

    def failing_callback() -> None:
        raise RuntimeError("dispatch failed")

    store = ChatRunStore(
        tenant_id="tenant",
        chat_session_id=uuid4(),
        response_id=1,
        visible_response_ids=[],
        cache=cache,
        follow_up_steps=4,
        user=User(),
        persona_id=0,
        control_cache=cache,
        on_child_released=failing_callback,
    )
    child_lease = _OwnerLease(ResponseOwner(token=uuid4(), root_message_id=1))
    child_run = MagicMock(spec=Run)
    child_run.status = RunStatus.COMPLETE
    store._leases[2] = child_lease
    store._owned[2] = _OwnedRun(child_run, child_lease)

    with pytest.raises(RuntimeError, match="dispatch failed"):
        store.release("2")

    store._pending_dispatch = False
    assert store.has_owned_work is False
