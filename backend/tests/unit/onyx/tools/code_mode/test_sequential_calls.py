"""The program calls of a sequential tool run one at a time in program
order; a call that waits for the user's input holds the later calls of its
own program, and fails the calls of other programs."""

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

import pytest

from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.tools.tool_implementations.code_mode.cells import (
    OtherProgramWaitsForInput,
    SequentialCalls,
)

# How long a call that waits for its turn is checked to still wait.
STILL_WAITING_S = 0.2


def test_calls_take_their_turns_in_program_order() -> None:
    sequence = SequentialCalls()
    sequence.queue("p", "a")
    sequence.queue("p", "b")
    with ThreadPoolExecutor(max_workers=1) as pool:
        # The later call's thread asks first.
        later = pool.submit(sequence.take, "p", "b", CancellationSignal())
        with pytest.raises(FutureTimeout):
            later.result(timeout=STILL_WAITING_S)
        assert sequence.take("p", "a", CancellationSignal())
        sequence.release("a", awaits_input=False)
        assert later.result(timeout=5)


def test_a_call_that_waits_for_input_holds_the_later_calls() -> None:
    sequence = SequentialCalls()
    sequence.queue("p", "a")
    sequence.queue("p", "b")
    assert sequence.take("p", "a", CancellationSignal())
    sequence.release("a", awaits_input=True)
    # The later call waits for input too, so the program can wait.
    assert not sequence.take("p", "b", CancellationSignal())
    sequence.release("b", awaits_input=True)
    # The program continues: both run again, the earlier call first.
    sequence.queue("p", "a")
    sequence.queue("p", "b")
    with ThreadPoolExecutor(max_workers=1) as pool:
        later = pool.submit(sequence.take, "p", "b", CancellationSignal())
        with pytest.raises(FutureTimeout):
            later.result(timeout=STILL_WAITING_S)
        assert sequence.take("p", "a", CancellationSignal())
        sequence.release("a", awaits_input=False)
        assert later.result(timeout=5)


def test_a_call_of_another_program_fails_behind_a_call_that_waits_for_input() -> None:
    """Another program has no request of its own to wait for, so its call
    fails at once and leaves the sequence."""
    sequence = SequentialCalls()
    sequence.queue("p", "a")
    assert sequence.take("p", "a", CancellationSignal())
    sequence.release("a", awaits_input=True)
    sequence.queue("q", "b")
    with pytest.raises(OtherProgramWaitsForInput, match="another program"):
        sequence.take("q", "b", CancellationSignal())
    # The waiting call keeps its turn, and the failed call left the queue.
    sequence.queue("p", "a")
    assert sequence.take("p", "a", CancellationSignal())
    sequence.release("a", awaits_input=False)
    sequence.queue("q", "c")
    assert sequence.take("q", "c", CancellationSignal())


def test_a_waiting_call_of_another_program_fails_when_the_turn_starts_to_wait() -> None:
    sequence = SequentialCalls()
    sequence.queue("p", "a")
    assert sequence.take("p", "a", CancellationSignal())
    with ThreadPoolExecutor(max_workers=1) as pool:
        other = pool.submit(sequence.take, "q", "b", CancellationSignal())
        with pytest.raises(FutureTimeout):
            other.result(timeout=STILL_WAITING_S)
        sequence.release("a", awaits_input=True)
        with pytest.raises(OtherProgramWaitsForInput):
            other.result(timeout=5)


def test_the_calls_of_an_ended_program_leave_the_sequence() -> None:
    sequence = SequentialCalls()
    sequence.queue("p", "a")
    sequence.queue("q", "b")
    sequence.drop({"a"})
    assert sequence.take("q", "b", CancellationSignal())


def test_a_running_call_keeps_its_turn_after_its_program_ends() -> None:
    """Its thread still runs, so no later call of the group starts until it
    releases its turn."""
    sequence = SequentialCalls()
    sequence.queue("p", "a")
    assert sequence.take("p", "a", CancellationSignal())
    sequence.drop({"a"})
    sequence.queue("q", "b")
    with ThreadPoolExecutor(max_workers=1) as pool:
        later = pool.submit(sequence.take, "q", "b", CancellationSignal())
        with pytest.raises(FutureTimeout):
            later.result(timeout=STILL_WAITING_S)
        sequence.release("a", awaits_input=False)
        assert later.result(timeout=5)


def test_a_running_call_of_an_ended_program_leaves_the_sequence_when_it_releases() -> (
    None
):
    """Nothing can answer the request of an ended program, so its call does
    not keep the turn for input."""
    sequence = SequentialCalls()
    sequence.queue("p", "a")
    assert sequence.take("p", "a", CancellationSignal())
    sequence.drop({"a"})
    sequence.release("a", awaits_input=True)
    sequence.queue("q", "b")
    assert sequence.take("q", "b", CancellationSignal())


def test_a_waiting_call_of_an_ended_program_stops() -> None:
    sequence = SequentialCalls()
    sequence.queue("p", "a")
    assert sequence.take("p", "a", CancellationSignal())
    sequence.queue("q", "b")
    signal = CancellationSignal()
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            waiting = pool.submit(sequence.take, "q", "b", signal)
            with pytest.raises(FutureTimeout):
                waiting.result(timeout=STILL_WAITING_S)
            sequence.drop({"b"})
            with pytest.raises(AgentCancelled):
                waiting.result(timeout=5)
        finally:
            # A failed check must not leave the worker waiting.
            signal.cancel()
