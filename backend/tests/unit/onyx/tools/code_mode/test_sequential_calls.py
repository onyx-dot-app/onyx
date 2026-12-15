"""The program calls of a sequential tool run one at a time in program
order, and a call that waits for the user's input holds the later ones."""

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

import pytest

from onyx.llm.cancellation import CancellationSignal
from onyx.tools.tool_implementations.code_mode.cells import SequentialCalls

# How long a call that waits for its turn is checked to still wait.
STILL_WAITING_S = 0.2


def test_calls_take_their_turns_in_program_order() -> None:
    sequence = SequentialCalls()
    sequence.queue("a")
    sequence.queue("b")
    with ThreadPoolExecutor(max_workers=1) as pool:
        # The later call's thread asks first.
        later = pool.submit(sequence.take, "b", CancellationSignal())
        with pytest.raises(FutureTimeout):
            later.result(timeout=STILL_WAITING_S)
        assert sequence.take("a", CancellationSignal())
        sequence.release("a", awaits_input=False)
        assert later.result(timeout=5)


def test_a_call_that_waits_for_input_holds_the_later_calls() -> None:
    sequence = SequentialCalls()
    sequence.queue("a")
    sequence.queue("b")
    assert sequence.take("a", CancellationSignal())
    sequence.release("a", awaits_input=True)
    # The later call waits for input too, so the program can wait.
    assert not sequence.take("b", CancellationSignal())
    sequence.release("b", awaits_input=True)
    # The program continues: both run again, the earlier call first.
    sequence.queue("a")
    sequence.queue("b")
    with ThreadPoolExecutor(max_workers=1) as pool:
        later = pool.submit(sequence.take, "b", CancellationSignal())
        with pytest.raises(FutureTimeout):
            later.result(timeout=STILL_WAITING_S)
        assert sequence.take("a", CancellationSignal())
        sequence.release("a", awaits_input=False)
        assert later.result(timeout=5)


def test_the_calls_of_an_ended_program_leave_the_sequence() -> None:
    sequence = SequentialCalls()
    sequence.queue("a")
    sequence.queue("b")
    sequence.drop({"a"})
    assert sequence.take("b", CancellationSignal())
