import asyncio
import contextvars
import threading
import time
from collections.abc import Coroutine, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import patch

import pytest

from onyx.connectors.models import ConnectorStopSignal
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.utils import threadpool_concurrency
from onyx.utils.threadpool_concurrency import (
    BoundedParallelRunner,
    ThreadSafeDict,
    call_later,
    parallel_yield,
    run_calls_in_parallel,
    run_functions_tuples_in_parallel,
    run_in_background,
    run_with_timeout,
    wait_on_background,
)

# Create a context variable for testing
test_context_var = contextvars.ContextVar("test_var", default="default")


def test_run_with_timeout_completes() -> None:
    """Test that a function that completes within timeout works correctly"""

    def quick_function(x: int) -> int:
        return x * 2

    result = run_with_timeout(1.0, quick_function, x=21)
    assert result == 42


@pytest.mark.parametrize("slow,timeout", [(1, 0.1), (0.3, 0.2)])
def test_run_with_timeout_raises_on_timeout(slow: float, timeout: float) -> None:
    """Test that a function that exceeds timeout raises TimeoutError"""

    def slow_function() -> None:
        time.sleep(slow)

    start = time.monotonic()
    with pytest.raises(TimeoutError) as exc_info:
        run_with_timeout(timeout, slow_function)
    elapsed = time.monotonic() - start

    assert f"timed out after {timeout} seconds" in str(exc_info.value)
    assert elapsed >= timeout
    # Should return around the timeout duration, not the full sleep duration
    assert elapsed == pytest.approx(timeout, abs=0.8)


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_run_with_timeout_propagates_exceptions() -> None:
    """Test that other exceptions from the function are propagated properly"""

    def error_function() -> None:
        raise ValueError("Test error")

    with pytest.raises(ValueError) as exc_info:
        run_with_timeout(1.0, error_function)

    assert "Test error" in str(exc_info.value)


def test_run_with_timeout_with_args_and_kwargs() -> None:
    """Test that args and kwargs are properly passed to the function"""

    def complex_function(x: int, y: int, multiply: bool = False) -> int:
        if multiply:
            return x * y
        return x + y

    # Test with just positional args
    result1 = run_with_timeout(1.0, complex_function, x=5, y=3)
    assert result1 == 8

    # Test with positional and keyword args
    result2 = run_with_timeout(1.0, complex_function, x=5, y=3, multiply=True)
    assert result2 == 15


def test_run_in_background_and_wait_success() -> None:
    """Test that run_in_background and wait_on_background work correctly for successful execution"""

    def background_function(x: int) -> int:
        time.sleep(0.1)  # Small delay to ensure it's actually running in background
        return x * 2

    # Start the background task
    task = run_in_background(background_function, 21)

    # Verify we can do other work while task is running
    start_time = time.time()
    result = wait_on_background(task)
    elapsed = time.time() - start_time

    assert result == 42
    # sometimes slightly flaky
    assert elapsed >= 0.095  # Verify we actually waited for the sleep


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_run_in_background_propagates_exceptions() -> None:
    """Test that exceptions in background tasks are properly propagated"""

    def error_function() -> None:
        time.sleep(0.1)  # Small delay to ensure it's actually running in background
        raise ValueError("Test background error")

    task = run_in_background(error_function)

    with pytest.raises(ValueError) as exc_info:
        wait_on_background(task)

    assert "Test background error" in str(exc_info.value)


def test_run_in_background_with_args_and_kwargs() -> None:
    """Test that args and kwargs are properly passed to the background function"""

    def complex_function(x: int, y: int, multiply: bool = False) -> int:
        time.sleep(0.1)  # Small delay to ensure it's actually running in background
        if multiply:
            return x * y
        return x + y

    # Test with args
    task1 = run_in_background(complex_function, 5, 3)
    result1 = wait_on_background(task1)
    assert result1 == 8

    # Test with args and kwargs
    task2 = run_in_background(complex_function, 5, 3, multiply=True)
    result2 = wait_on_background(task2)
    assert result2 == 15


def test_multiple_background_tasks() -> None:
    """Test running multiple background tasks concurrently"""

    def slow_add(x: int, y: int) -> int:
        time.sleep(0.2)  # Make each task take some time
        return x + y

    # Start multiple tasks
    start_time = time.time()
    task1 = run_in_background(slow_add, 1, 2)
    task2 = run_in_background(slow_add, 3, 4)
    task3 = run_in_background(slow_add, 5, 6)

    # Wait for all results
    result1 = wait_on_background(task1)
    result2 = wait_on_background(task2)
    result3 = wait_on_background(task3)
    elapsed = time.time() - start_time

    # Verify results
    assert result1 == 3
    assert result2 == 7
    assert result3 == 11

    # Verify tasks ran in parallel (total time should be ~0.2s, not ~0.6s)
    assert 0.2 <= elapsed < 0.4  # Allow some buffer for test environment variations


def test_thread_safe_dict_basic_operations() -> None:
    """Test basic operations of ThreadSafeDict"""
    d = ThreadSafeDict[str, int]()

    # Test setting and getting
    d["a"] = 1
    assert d["a"] == 1

    # Test get with default
    assert d.get("a", None) == 1
    assert d.get("b", 2) == 2

    # Test deletion
    del d["a"]
    assert "a" not in d

    # Test length
    d["x"] = 10
    d["y"] = 20
    assert len(d) == 2

    # Test iteration
    keys = sorted(d.keys())
    assert keys == ["x", "y"]

    # Test items and values
    assert dict(d.items()) == {"x": 10, "y": 20}
    assert sorted(d.values()) == [10, 20]


def test_thread_safe_dict_concurrent_access() -> None:
    """Test ThreadSafeDict with concurrent access from multiple threads"""
    d = ThreadSafeDict[str, int]()
    num_threads = 10
    iterations = 1000

    def increment_values() -> None:
        for i in range(iterations):
            key = str(i % 5)  # Use 5 different keys
            # Get current value or 0 if not exists, increment, then store
            d.atomic_get_set(key, lambda x: x + 1, 0)

    # Create and start threads
    threads = []
    for _ in range(num_threads):
        t = threading.Thread(target=increment_values)
        threads.append(t)
        t.start()

    # Wait for all threads to complete
    for t in threads:
        t.join()

    # Verify results
    # Each key should have been incremented (num_threads * iterations) / 5 times
    expected_value = (num_threads * iterations) // 5
    for i in range(5):
        assert d[str(i)] == expected_value


def test_thread_safe_dict_bulk_operations() -> None:
    """Test bulk operations of ThreadSafeDict"""
    d = ThreadSafeDict[str, int]()

    # Test update with dict
    d.update({"a": 1, "b": 2})
    assert dict(d.items()) == {"a": 1, "b": 2}

    # Test update with kwargs
    d.update(c=3, d=4)
    assert dict(d.items()) == {"a": 1, "b": 2, "c": 3, "d": 4}

    # Test clear
    d.clear()
    assert len(d) == 0


def test_thread_safe_dict_concurrent_bulk_operations() -> None:
    """Test ThreadSafeDict with concurrent bulk operations"""
    d = ThreadSafeDict[str, int]()
    num_threads = 5

    def bulk_update(start: int) -> None:
        # Each thread updates with its own range of numbers
        updates = {str(i): i for i in range(start, start + 20)}
        d.update(updates)
        time.sleep(0.01)  # Add some delay to increase chance of thread overlap

    # Run updates concurrently
    with ThreadPoolExecutor(max_workers=num_threads) as executor:
        futures = [executor.submit(bulk_update, i * 20) for i in range(num_threads)]
        for future in futures:
            future.result()

    # Verify results
    assert len(d) == num_threads * 20
    # Verify all numbers from 0 to (num_threads * 20) are present
    for i in range(num_threads * 20):
        assert d[str(i)] == i


def test_thread_safe_dict_atomic_operations() -> None:
    """Test atomic operations with ThreadSafeDict's lock"""
    d = ThreadSafeDict[str, list[int]]()
    d["numbers"] = []

    def append_numbers(start: int) -> None:
        numbers = d["numbers"]
        with d.lock:
            for i in range(start, start + 5):
                numbers.append(i)
                time.sleep(0.001)  # Add delay to increase chance of thread overlap
        d["numbers"] = numbers

    # Run concurrent append operations
    threads = []
    for i in range(4):  # 4 threads, each adding 5 numbers
        t = threading.Thread(target=append_numbers, args=(i * 5,))
        threads.append(t)
        t.start()

    for t in threads:
        t.join()

    # Verify results
    numbers = d["numbers"]
    assert len(numbers) == 20  # 4 threads * 5 numbers each
    assert sorted(numbers) == list(range(20))  # All numbers 0-19 should be present


def test_parallel_yield_basic() -> None:
    """Test that parallel_yield correctly yields values from multiple generators."""

    def make_gen(values: list[int], delay: float) -> Generator[int, None, None]:
        for v in values:
            time.sleep(delay)
            yield v

    # Create generators with different delays
    gen1 = make_gen([1, 4, 7], 0.1)  # Slower generator
    gen2 = make_gen([2, 5, 8], 0.05)  # Faster generator
    gen3 = make_gen([3, 6, 9], 0.15)  # Slowest generator

    # Collect results with timestamps
    start_time = time.time()

    results: list[tuple[float, int]] = [
        (time.time() - start_time, value)
        for value in parallel_yield([gen1, gen2, gen3])
    ]

    # Verify all values were yielded
    assert sorted(v for _, v in results) == list(range(1, 10))

    # Verify that faster generators yielded earlier
    # Group results by generator (values 1,4,7 are gen1, 2,5,8 are gen2, 3,6,9 are gen3)
    gen1_times = [t for t, v in results if v in (1, 4, 7)]
    gen2_times = [t for t, v in results if v in (2, 5, 8)]
    gen3_times = [t for t, v in results if v in (3, 6, 9)]

    # Average times for each generator
    avg_gen1 = sum(gen1_times) / len(gen1_times)
    avg_gen2 = sum(gen2_times) / len(gen2_times)
    avg_gen3 = sum(gen3_times) / len(gen3_times)

    # Verify gen2 (fastest) has lowest average time
    assert avg_gen2 < avg_gen1
    assert avg_gen2 < avg_gen3


def test_parallel_yield_empty_generators() -> None:
    """Test parallel_yield with empty generators."""

    def empty_gen() -> Iterator[int]:
        if False:
            yield 0  # Makes this a generator function

    gens = [empty_gen() for _ in range(3)]
    results = list(parallel_yield(gens))
    assert len(results) == 0


def test_parallel_yield_different_lengths() -> None:
    """Test parallel_yield with generators of different lengths."""

    def make_gen(count: int) -> Iterator[int]:
        for i in range(count):
            yield i
            time.sleep(0.01)  # Small delay to ensure concurrent execution

    gens = [
        make_gen(1),  # Yields: [0]
        make_gen(3),  # Yields: [0, 1, 2]
        make_gen(2),  # Yields: [0, 1]
    ]

    results = list(parallel_yield(gens))
    assert len(results) == 6  # Total number of items from all generators
    assert sorted(results) == [0, 0, 0, 1, 1, 2]


def test_parallel_yield_exception_handling() -> None:
    """Test parallel_yield handles exceptions in generators properly."""

    def failing_gen() -> Iterator[int]:
        yield 1
        raise ValueError("Generator failure")

    def normal_gen() -> Iterator[int]:
        yield 2
        yield 3

    gens = [failing_gen(), normal_gen()]

    with pytest.raises(ValueError, match="Generator failure"):
        list(parallel_yield(gens))


def test_parallel_yield_non_blocking() -> None:
    """Test parallel_yield with non-blocking generators (simple ranges)."""

    def range_gen(start: int, end: int) -> Iterator[int]:
        for i in range(start, end):
            yield i

    # Create three overlapping ranges
    gens = [range_gen(0, 100), range_gen(100, 200), range_gen(200, 300)]

    results = list(parallel_yield(gens))

    # Verify no values are missing
    assert len(results) == 300  # Should have all values from 0 to 299
    assert sorted(results) == list(range(300))


def test_already_cancelled_call_does_not_start() -> None:
    cancellation = CancellationSignal()
    cancellation.cancel()

    async def operation() -> None:
        pytest.fail("A cancelled request must not start")

    with pytest.raises(AgentCancelled):
        threadpool_concurrency.run_until_cancelled(
            operation(),
            is_cancelled=lambda: cancellation.cancelled,
            on_cancel=cancellation.on_cancel,
            cancellation_error=AgentCancelled,
        )


@pytest.mark.parametrize("cancel_during_operation", [False, True])
def test_completed_call_keeps_its_result(cancel_during_operation: bool) -> None:
    cancellation = CancellationSignal()

    async def operation() -> str:
        if cancel_during_operation:
            cancellation.cancel()
        return "completed"

    assert (
        threadpool_concurrency.run_until_cancelled(
            operation(),
            is_cancelled=lambda: cancellation.cancelled,
            on_cancel=cancellation.on_cancel,
            cancellation_error=AgentCancelled,
        )
        == "completed"
    )
    assert not cancellation._callbacks
    cancellation.cancel()


def test_failed_call_keeps_its_error() -> None:
    cancellation = CancellationSignal()
    failure = ValueError("server failed")

    async def operation() -> None:
        raise failure

    with pytest.raises(ValueError) as error:
        threadpool_concurrency.run_until_cancelled(
            operation(),
            is_cancelled=lambda: cancellation.cancelled,
            on_cancel=cancellation.on_cancel,
            cancellation_error=AgentCancelled,
        )
    assert error.value is failure
    assert not cancellation._callbacks
    cancellation.cancel()


def test_cancellation_before_event_loop_starts_does_not_start_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancellation = CancellationSignal()
    run = threadpool_concurrency.run_async_sync_no_cancel

    def cancel_before_running(coroutine: Coroutine[Any, Any, object]) -> object:
        cancellation.cancel()
        return run(coroutine)

    async def operation() -> None:
        pytest.fail("A cancelled request must not start")

    monkeypatch.setattr(
        threadpool_concurrency, "run_async_sync_no_cancel", cancel_before_running
    )
    with pytest.raises(AgentCancelled):
        threadpool_concurrency.run_until_cancelled(
            operation(),
            is_cancelled=lambda: cancellation.cancelled,
            on_cancel=cancellation.on_cancel,
            cancellation_error=AgentCancelled,
        )
    assert not cancellation._callbacks


def test_cancellation_logs_unexpected_cleanup_failure() -> None:
    cancellation = CancellationSignal()

    async def operation() -> None:
        try:
            asyncio.get_running_loop().call_soon(cancellation.cancel)
            await asyncio.sleep(30)
        finally:
            raise ValueError("cleanup failed")

    with patch.object(threadpool_concurrency.logger, "exception") as log:
        with pytest.raises(AgentCancelled):
            threadpool_concurrency.run_until_cancelled(
                operation(),
                is_cancelled=lambda: cancellation.cancelled,
                on_cancel=cancellation.on_cancel,
                cancellation_error=AgentCancelled,
            )
    log.assert_called_once_with("Coroutine cleanup failed after cancellation")
    assert not cancellation._callbacks


def test_bounded_parallel_runner_caps_pending_calls() -> None:
    running = 0
    peak = 0
    lock = threading.Lock()

    def work(n: int) -> int:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.02)
        with lock:
            running -= 1
        return n

    results: list[int] = []
    with BoundedParallelRunner[int](max_workers=8, max_in_flight=3) as runner:
        for n in range(20):
            results.extend(runner.submit(work, n))
            assert len(runner._pending) <= 3
        results.extend(runner.drain())

    assert sorted(results) == list(range(20))
    assert peak <= 3


def test_bounded_parallel_runner_raises_the_call_error() -> None:
    def fail() -> int:
        raise ValueError("boom")

    with BoundedParallelRunner[int](max_workers=2) as runner:
        runner.submit(fail)
        with pytest.raises(ValueError, match="boom"):
            list(runner.drain())


def test_call_later_runs_due_callbacks_in_order_on_one_thread() -> None:
    request = contextvars.ContextVar("request", default="none")
    request.set("caller")
    ran: list[tuple[str, str, int]] = []
    done = threading.Event()

    def record(name: str) -> None:
        ran.append((name, request.get(), threading.get_ident()))
        if name == "last":
            done.set()

    call_later(0.2, lambda: record("last"))
    cancel = call_later(0.05, lambda: record("cancelled"))
    call_later(0.1, lambda: record("second"))
    call_later(0.0, lambda: record("first"))
    cancel()

    assert done.wait(5)
    assert [name for name, _, _ in ran] == ["first", "second", "last"]
    assert {context for _, context, _ in ran} == {"caller"}
    assert len({thread for _, _, thread in ran}) == 1
    assert threading.get_ident() not in {thread for _, _, thread in ran}


class _RecordingLogger:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []
        self.tracebacks: list[bool] = []

    def __getattr__(self, level: str) -> Any:
        def record(message: str, *args: Any, **kwargs: Any) -> None:
            self.lines.append((level, message % args if args else message))
            self.tracebacks.append(
                level == "exception" or kwargs.get("exc_info") is not None
            )

        return record


def _stop() -> None:
    raise ConnectorStopSignal("Stop signal while waiting for the API budget")


def _fail() -> None:
    raise ValueError("a real error")


@pytest.mark.parametrize("timeout", [None, 30.0])
def test_a_stop_signal_logs_one_info_line_and_propagates(
    monkeypatch: pytest.MonkeyPatch, timeout: float | None
) -> None:
    """A stop is no failure: no ERROR line and no traceback."""
    recorder = _RecordingLogger()
    monkeypatch.setattr(threadpool_concurrency, "logger", recorder)

    with pytest.raises(ConnectorStopSignal):
        run_functions_tuples_in_parallel([(_stop, ())], timeout=timeout)

    assert [level for level, _ in recorder.lines] == ["info"]
    assert recorder.tracebacks == [False]
    assert "stopped" in recorder.lines[0][1]


def test_a_real_error_keeps_its_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _RecordingLogger()
    monkeypatch.setattr(threadpool_concurrency, "logger", recorder)

    with pytest.raises(ValueError):
        run_functions_tuples_in_parallel([(_fail, ())])

    assert [level for level, _ in recorder.lines] == ["error"]
    assert recorder.tracebacks == [True]


def test_run_calls_in_parallel_keeps_the_order_of_the_calls() -> None:
    last_done = threading.Event()

    def first() -> str:
        # Finishes after the last call, so that completion order differs.
        assert last_done.wait(timeout=5)
        return "first"

    def last() -> str:
        last_done.set()
        return "last"

    assert run_calls_in_parallel([first, lambda: "middle", last], 3) == [
        "first",
        "middle",
        "last",
    ]


def test_run_calls_in_parallel_raises_a_failure() -> None:
    def fail() -> int:
        raise ValueError("boom")

    with pytest.raises(ValueError):
        run_calls_in_parallel([lambda: 1, fail])


def test_the_poll_goes_on_while_running_calls_finish_after_a_failure() -> None:
    polled_after_failure = threading.Event()
    failed = threading.Event()
    slow_started = threading.Event()

    def fail() -> str:
        # A call that has not started is cancelled, so fail once slow runs.
        assert slow_started.wait(timeout=5)
        failed.set()
        raise ValueError("boom")

    def slow() -> str:
        slow_started.set()
        # Finishes only once the caller polled after the failure.
        assert failed.wait(timeout=5)
        polled_after_failure.wait(timeout=2)
        return "slow"

    def poll() -> None:
        if failed.is_set():
            polled_after_failure.set()

    with pytest.raises(ValueError):
        run_calls_in_parallel([fail, slow], max_workers=2, poll=poll, poll_seconds=0.01)

    assert polled_after_failure.is_set()
