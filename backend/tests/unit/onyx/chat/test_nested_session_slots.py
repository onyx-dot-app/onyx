"""A chat turn holds one DB connection while it opens a second, in its
preparation, when it builds its tools and when it calls another agent. A burst
of turns must wait there, or the turns take the whole pool and block each other
until the pool timeout."""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.engine import Engine

from onyx.cache.interface import CacheLockLostError
from onyx.chat import (
    chat_processing_checker,
    delegation,
    execution,
    process_message,
)
from onyx.chat.chat_processing_checker import (
    PREPARATION_LEASE_SECONDS,
    ChatTurnAdmission,
)
from onyx.chat.run_store import RETRYABLE_START_ERRORS
from onyx.db.engine import session_slots, shard_registry, sql_engine
from onyx.db.engine.session_slots import SessionSlots, get_session_slots
from onyx.db.engine.shard_registry import ShardRegistry, ShardSpec
from onyx.db.engine.sql_engine import SqlEngine, nested_session_slot
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import (
    AgentCancelled,
    CancellationSignal,
    cancellation_scope,
    check_cancelled,
)
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.tools import tool_constructor
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.unit.fakes import FakeCache

_SHARD_B = ShardSpec(
    name="b", host="localhost", port="1", db="b", user="u", password="p"
)


class _Opened(Exception):
    """The work got to its first DB session."""


@pytest.fixture
def engines() -> Iterator[dict[str, Engine]]:
    """The default engine with the pool of the Slack listener, and a shard
    engine with a smaller pool. Neither connects. The tenant's name is its
    shard."""
    # Fail, not reuse, when another test left an engine.
    assert SqlEngine._engine is None
    with (
        patch.object(shard_registry, "ONYX_DB_SHARD_POOL_SIZE", 4),
        patch.object(shard_registry, "ONYX_DB_SHARD_POOL_OVERFLOW", 2),
        patch.object(shard_registry, "get_shard_specs", return_value={"b": _SHARD_B}),
        SqlEngine.scoped_engine(
            pool_size=20,
            max_overflow=5,
            connection_string="postgresql+psycopg2://u:p@localhost:1/a",
        ),
    ):
        built = {"a": SqlEngine.get_engine(), "b": ShardRegistry.get_engine("b")}
        with patch.object(sql_engine, "get_engine_for_tenant", built.__getitem__):
            yield built


@contextmanager
def _as_tenant(tenant: str) -> Iterator[None]:
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant)
    try:
        yield
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def _slots_of(engine: Engine) -> SessionSlots:
    slots = get_session_slots(engine)
    assert slots is not None
    return slots


@contextmanager
def _hold_every_slot(engine: Engine) -> Iterator[Callable[[], None]]:
    """Takes all slots of the engine. Yields what gives one back."""
    slots = _slots_of(engine)
    held = [slots.acquire() for _ in range(slots.free)]

    def give_back() -> None:
        slots.release(held.pop())

    try:
        yield give_back
    finally:
        while held:
            give_back()


def _free_slots(engine: Engine) -> int:
    return _slots_of(engine).free


def _prepare(
    opens: MagicMock, handed_admission: ChatTurnAdmission | None = None
) -> None:
    with (
        patch.object(process_message, "get_session_with_current_tenant", opens),
        patch.object(process_message, "get_cache_backend"),
    ):
        process_message.prepare_chat_turn(
            SendMessageRequest(message="hello"),
            MagicMock(),
            None,
            handed_admission=handed_admission,
        )


def _build_tools(
    opens: MagicMock, wait_check: Callable[[], None] = check_cancelled
) -> None:
    with patch.object(
        tool_constructor, "get_session_with_current_tenant_if_none", opens
    ):
        tool_constructor.construct_tools(
            configuration=MagicMock(),
            user=MagicMock(),
            llm=MagicMock(),
            enable_memory_tool=False,
            read_memories=False,
            wait_check=wait_check,
        )


def _call_agent(opens: MagicMock) -> None:
    with patch.object(delegation, "get_session_with_current_tenant", opens):
        delegation.delegated_child_setup(MagicMock(), MagicMock(), "agent:5")


def test_each_engine_has_a_third_of_its_own_pool_as_slots(
    engines: dict[str, Engine],
) -> None:
    assert _free_slots(engines["a"]) == (20 + 5) // 3
    assert _free_slots(engines["b"]) == (4 + 2) // 3


def test_an_engine_has_at_least_one_slot() -> None:
    engine = MagicMock(spec=Engine)
    session_slots.add_session_slots(engine, {"pool_size": 1, "max_overflow": 0})
    assert _free_slots(engine) == 1


@pytest.mark.parametrize(
    "engine_kwargs",
    [{}, {"pool_size": 0, "max_overflow": 0}, {"pool_size": 5, "max_overflow": -1}],
    ids=["no pool", "no size limit", "no overflow limit"],
)
def test_an_engine_without_a_limit_has_no_slots(
    engine_kwargs: dict[str, int],
) -> None:
    engine = MagicMock(spec=Engine)
    session_slots.add_session_slots(engine, engine_kwargs)
    assert get_session_slots(engine) is None
    with session_slots.session_slot(engine), session_slots.session_slot(engine):
        pass


def test_an_agent_host_renews_its_admission_while_it_waits_for_its_tools() -> None:
    """A host has no control thread yet, so its wait renews the lease."""
    setup = MagicMock()
    with (
        patch.object(execution, "_chat_trace", return_value=nullcontext()),
        patch.object(execution, "load_settings"),
        patch.object(execution, "SearchToolConfig"),
        patch.object(execution, "FileReaderToolConfig"),
        patch.object(execution, "_custom_tool_config"),
        patch.object(execution, "construct_tools", side_effect=_Opened) as build,
        pytest.raises(_Opened),
    ):
        execution.host_agent_work(setup, MagicMock(), MagicMock())
    assert build.call_args.kwargs["wait_check"] is setup.admission.refresh_while_waiting
    setup.admission.release.assert_called_once()


def test_tool_construction_runs_the_check_of_its_caller(
    engines: dict[str, Engine],
) -> None:
    def lost() -> None:
        raise CacheLockLostError("Chat session admission was lost")

    opens = MagicMock()
    with (
        _as_tenant("a"),
        _hold_every_slot(engines["a"]),
        pytest.raises(CacheLockLostError),
    ):
        _build_tools(opens, wait_check=lost)
    opens.assert_not_called()


def test_a_full_engine_does_not_delay_the_tenants_of_another(
    engines: dict[str, Engine],
) -> None:
    admitted = threading.Event()

    def turn(tenant: str) -> None:
        with _as_tenant(tenant), nested_session_slot():
            admitted.set()

    with _hold_every_slot(engines["b"]) as give_back:
        other = threading.Thread(target=turn, args=("a",), daemon=True)
        other.start()
        assert admitted.wait(5)
        other.join(5)

        admitted.clear()
        same = threading.Thread(target=turn, args=("b",), daemon=True)
        same.start()
        assert not admitted.wait(0.3)
        give_back()
        assert admitted.wait(5)
        same.join(5)


@pytest.mark.parametrize("work", [_prepare, _build_tools, _call_agent])
def test_a_turn_waits_for_a_slot_before_its_first_connection(
    engines: dict[str, Engine], work: Callable[[MagicMock], None]
) -> None:
    opened = threading.Event()
    free = _free_slots(engines["a"])

    def open_session(*_args: object, **_kwargs: object) -> None:
        opened.set()
        raise _Opened

    def run() -> None:
        with _as_tenant("a"), pytest.raises(_Opened):
            work(MagicMock(side_effect=open_session))

    with _hold_every_slot(engines["a"]) as give_back:
        turn = threading.Thread(target=run, daemon=True)
        turn.start()
        assert not opened.wait(0.3)
        give_back()
        assert opened.wait(10)
        turn.join(10)
    # A turn that fails gives its slot back.
    assert _free_slots(engines["a"]) == free


def test_stop_ends_a_turn_that_waits_to_build_its_tools(
    engines: dict[str, Engine],
) -> None:
    signal = CancellationSignal()
    opens = MagicMock()
    ended = threading.Event()

    def run() -> None:
        with (
            _as_tenant("a"),
            cancellation_scope(signal),
            pytest.raises(AgentCancelled),
        ):
            _build_tools(opens)
        ended.set()

    # Every slot stays taken: only the Stop can end the wait.
    with _hold_every_slot(engines["a"]):
        turn = threading.Thread(target=run, daemon=True)
        turn.start()
        assert not ended.wait(0.3)
        signal.cancel("user")
        assert ended.wait(1)
    opens.assert_not_called()


def test_stop_ends_the_wait_of_a_run_that_calls_an_agent(
    engines: dict[str, Engine],
) -> None:
    signal = CancellationSignal()
    opens = MagicMock()
    ended = threading.Event()

    def run() -> None:
        with (
            _as_tenant("a"),
            cancellation_scope(signal),
            pytest.raises(AgentCancelled),
        ):
            _call_agent(opens)
        ended.set()

    with (
        _hold_every_slot(engines["a"]),
        # The limit of the control thread does not end the wait of a run.
        patch.object(delegation, "_CONTROL_THREAD_SLOT_WAIT_S", 0),
    ):
        threading.Thread(target=run, daemon=True).start()
        assert not ended.wait(0.6)
        signal.cancel("user")
        assert ended.wait(2)
    opens.assert_not_called()


def test_the_control_thread_stops_its_wait_and_tries_again_later(
    engines: dict[str, Engine], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(delegation, "_CONTROL_THREAD_SLOT_WAIT_S", 0.3)
    opens = MagicMock()
    free = _free_slots(engines["a"])
    with (
        _hold_every_slot(engines["a"]),
        _as_tenant("a"),
        pytest.raises(RETRYABLE_START_ERRORS),
    ):
        _call_agent(opens)
    opens.assert_not_called()
    assert _free_slots(engines["a"]) == free


def test_a_stop_that_comes_with_the_slot_opens_no_session(
    engines: dict[str, Engine],
) -> None:
    signal = CancellationSignal()
    signal.cancel("user")
    opens = MagicMock()
    free = _free_slots(engines["a"])
    with (
        _as_tenant("a"),
        cancellation_scope(signal),
        pytest.raises(AgentCancelled),
    ):
        _build_tools(opens)
    opens.assert_not_called()
    assert _free_slots(engines["a"]) == free


class _Clock:
    """The lease clock. The slots keep the real one."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class _ExpiringCache(FakeCache):
    """Drops the owner of a chat when its lease ends."""

    def __init__(self, clock: _Clock) -> None:
        super().__init__()
        self._clock = clock
        self._ends: dict[str, float] = {}
        self.renewed = threading.Event()

    def set(
        self, key: str, value: str | bytes | int | float, ex: int | None = None
    ) -> None:
        super().set(key, value, ex)
        self._ends[key] = self._clock.now + (ex or float("inf"))

    def get(self, key: str) -> bytes | None:
        if self._clock.now >= self._ends.get(key, 0.0):
            self.delete(key)
        return super().get(key)

    def renew_if_value(self, key: str, expected: bytes, seconds: int) -> bool:
        owned = self.get(key) == expected
        if owned:
            self._ends[key] = self._clock.now + seconds
        self.renewed.set()
        return owned


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(chat_processing_checker, "time", clock)
    return clock


def _hand_over(cache: FakeCache, session_id: UUID) -> ChatTurnAdmission:
    ending = ChatTurnAdmission(cache)
    ending.claim(session_id)
    handed = ending.release(hand_off=lambda: True)
    assert handed is not None
    return handed


def test_a_handed_over_turn_keeps_its_chat_in_a_wait_longer_than_its_lease(
    engines: dict[str, Engine], clock: _Clock
) -> None:
    cache = _ExpiringCache(clock)
    session_id = uuid4()
    handed = _hand_over(cache, session_id)
    owned: list[bool] = []

    def open_session(*_args: object, **_kwargs: object) -> None:
        try:
            handed.check_owner(session_id)
            owned.append(True)
        except CacheLockLostError:
            owned.append(False)
        raise _Opened

    def run() -> None:
        with _as_tenant("a"), pytest.raises(_Opened):
            _prepare(MagicMock(side_effect=open_session), handed)

    with _hold_every_slot(engines["a"]) as give_back:
        turn = threading.Thread(target=run, daemon=True)
        turn.start()
        waited = 0.0
        while waited <= PREPARATION_LEASE_SECONDS:
            cache.renewed.clear()
            clock.now += 40
            waited += 40
            cache.renewed.wait(2)
        assert owned == []
        give_back()
        turn.join(10)
    assert owned == [True]


def test_a_handed_over_turn_that_lost_its_chat_stops_its_wait(
    engines: dict[str, Engine], clock: _Clock
) -> None:
    cache = _ExpiringCache(clock)
    handed = _hand_over(cache, uuid4())
    ended = threading.Event()
    opens = MagicMock()

    def run() -> None:
        with (
            _as_tenant("a"),
            pytest.raises(CacheLockLostError, match="admission was lost"),
        ):
            _prepare(opens, handed)
        ended.set()

    # Every slot stays taken: only the lost chat can end the wait.
    with _hold_every_slot(engines["a"]):
        turn = threading.Thread(target=run, daemon=True)
        turn.start()
        cache.delete_all_keys()
        clock.now += 40
        assert ended.wait(5)
    opens.assert_not_called()


def test_slots_go_to_the_waiters_in_their_order(engines: dict[str, Engine]) -> None:
    """A waiter with a check, such as a handed-over turn, wakes many times and
    keeps its place before the waiters that came after it."""
    slots = _slots_of(engines["b"])
    served: list[int] = []
    checks = threading.Semaphore(0)

    def wait_for_slot(number: int) -> None:
        # Every second waiter runs a check.
        check = checks.release if number % 2 == 0 else None
        with session_slots.session_slot(engines["b"], check):
            served.append(number)

    with _hold_every_slot(engines["b"]) as give_back:
        turns = []
        for number in range(6):
            turn = threading.Thread(target=wait_for_slot, args=(number,), daemon=True)
            turn.start()
            turns.append(turn)
            deadline = time.monotonic() + 10
            while slots.waiting <= number:
                assert time.monotonic() < deadline, "The waiter is not in the queue"
                turn.join(0.001)
        # Each of the three checks has run several times.
        for _ in range(9):
            assert checks.acquire(timeout=5)
        # One slot, so the waiters pass it on one after the other.
        give_back()
        for turn in turns:
            turn.join(5)
    assert served == [0, 1, 2, 3, 4, 5]


def test_a_waiter_that_fails_with_the_slot_passes_it_on(
    engines: dict[str, Engine],
) -> None:
    """The slot can come while the check of its waiter fails."""
    free = _free_slots(engines["b"])

    with _hold_every_slot(engines["b"]) as give_back:

        def fail_with_the_slot() -> None:
            give_back()
            raise AgentCancelled()

        with (
            pytest.raises(AgentCancelled),
            session_slots.session_slot(engines["b"], fail_with_the_slot),
        ):
            pass
        assert _free_slots(engines["b"]) == 1
    assert _free_slots(engines["b"]) == free


@pytest.fixture
def slot_clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(session_slots, "time", clock)
    return clock


def test_waiters_replace_lost_slots_and_a_late_return_adds_none(
    slot_clock: _Clock,
) -> None:
    """Lost slots must not stop all turns until a restart. A holder that only
    hangs, for example on a sign-in service, gives its slot back later."""
    slots = SessionSlots(3)
    hanging = [slots.acquire() for _ in range(3)]
    done = threading.Semaphore(0)

    def turn() -> None:
        slots.release(slots.acquire())
        done.release()

    for _ in range(5):
        threading.Thread(target=turn, daemon=True).start()
    slot_clock.now += session_slots._LOST_AFTER_S - 1
    assert not done.acquire(timeout=0.6)
    slot_clock.now += 2
    for _ in range(5):
        assert done.acquire(timeout=5)
    for slot in hanging:
        slots.release(slot)
    assert slots.free == 3


def test_a_waiter_replaces_one_lost_slot_while_the_others_move(
    slot_clock: _Clock,
) -> None:
    slots = SessionSlots(2)
    slots.acquire()
    slot_clock.now += session_slots._LOST_AFTER_S
    used = slots.acquire()
    got: list[threading.Event] = []
    waiter = threading.Thread(target=lambda: got.append(slots.acquire()), daemon=True)
    waiter.start()
    waiter.join(5)
    assert len(got) == 1
    # The slot that is in use stays with its holder.
    assert slots.free == 0
    slots.release(used)
    slots.release(got[0])
    assert slots.free == 2


def test_a_second_message_is_refused_while_the_first_one_waits_for_a_slot(
    engines: dict[str, Engine],
) -> None:
    """Without the claim before the wait, both messages get an answer when the
    second one gets its slot after the first answer."""
    cache = FakeCache()
    session_id = uuid4()
    request = SendMessageRequest(message="hello", chat_session_id=session_id)
    claimed, prepared = threading.Event(), threading.Event()
    claim = ChatTurnAdmission.claim

    def record_claim(admission: ChatTurnAdmission, chat_session_id: UUID) -> None:
        claim(admission, chat_session_id)
        claimed.set()

    def load(*_args: object) -> None:
        prepared.set()
        raise _Opened

    def first_send() -> None:
        with _as_tenant("a"), pytest.raises(_Opened):
            process_message.prepare_chat_turn(request, MagicMock(), None)

    with (
        patch.object(process_message, "get_cache_backend", return_value=cache),
        patch.object(process_message, "get_session_with_current_tenant"),
        patch.object(process_message, "get_chat_session_by_id") as read_chat,
        patch.object(process_message, "_load_session", load),
        patch.object(ChatTurnAdmission, "claim", record_claim),
        _hold_every_slot(engines["a"]) as give_back,
    ):
        first = threading.Thread(target=first_send, daemon=True)
        first.start()
        assert claimed.wait(5)
        assert not prepared.is_set()
        with _as_tenant("a"), pytest.raises(OnyxError) as refused:
            process_message.prepare_chat_turn(request, MagicMock(), None)
        assert refused.value.error_code is OnyxErrorCode.CONFLICT
        give_back()
        first.join(5)
        assert prepared.is_set()
        # The failed turn leaves the chat free, and nobody claims the chat of
        # another person.
        read_chat.side_effect = ValueError("Invalid Chat Session ID provided")
        with _as_tenant("a"), pytest.raises(ValueError, match="Invalid Chat Session"):
            process_message.prepare_chat_turn(request, MagicMock(), None)
        assert cache.get(ChatTurnAdmission._owner_key(session_id)) is None
