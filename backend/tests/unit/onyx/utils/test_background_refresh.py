"""An outside file that does not answer must not hold a request."""

import os
import threading
from collections.abc import Callable, Generator
from unittest.mock import patch

import pytest

from onyx.utils import background_refresh
from onyx.utils.background_refresh import RemoteCopy


@pytest.fixture
def answer() -> Generator[threading.Event, None, None]:
    """The outside server answers when the test sets this."""
    event = threading.Event()
    yield event
    event.set()


def _copy(
    fetch: Callable[[], str | None], retry_after: float | None = None
) -> RemoteCopy[str]:
    return RemoteCopy(
        name="test file", fetch=fetch, cache_duration=1000, retry_after=retry_after
    )


def _age(copy: RemoteCopy[str], seconds: float) -> None:
    last_fetch_time = copy._last_fetch_time
    if last_fetch_time is None:
        raise RuntimeError("Bug: not fetched yet")
    copy._last_fetch_time = last_fetch_time - seconds


def test_old_copy_is_served_while_one_refresh_runs(answer: threading.Event) -> None:
    fetches: list[str] = []

    def fetch() -> str:
        fetches.append("fetch")
        if len(fetches) > 1:
            answer.wait(5)
            return "new"
        return "old"

    copy = _copy(fetch)
    assert copy.get_current() == "old"
    assert copy.get() == "old"
    assert len(fetches) == 1

    _age(copy, 1001)
    assert [copy.get() for _ in range(20)] == ["old"] * 20
    answer.set()
    copy.join()
    assert copy.get() == "new"
    assert len(fetches) == 2


def test_failed_refresh_keeps_the_good_copy_and_pauses() -> None:
    answers: list[str | Exception | None] = ["good", None, ValueError("x"), "better"]

    def fetch() -> str | None:
        result = answers.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    copy = _copy(fetch, retry_after=10)
    assert copy.get_current() == "good"

    for remaining in (2, 1):
        _age(copy, 1001)
        # A job that needs the present file learns that it is not available.
        assert copy.get_current() is None
        assert copy.get() == "good"
        assert len(answers) == remaining

    _age(copy, 11)
    assert copy.get_current() == "better"


def test_wait_for_the_first_copy_is_bounded(answer: threading.Event) -> None:
    def fetch() -> None:
        answer.wait(5)

    copy = _copy(fetch)
    with patch.object(background_refresh, "FETCH_TIMEOUT_S", 0.05):
        assert copy.get_current() is None
    assert not answer.is_set()


def test_forked_child_starts_its_own_refresh(answer: threading.Event) -> None:
    """The thread of the parent does not exist in the child."""
    parent = os.getpid()

    def fetch() -> str:
        if os.getpid() == parent:
            answer.wait(5)
        return "copy"

    copy = _copy(fetch)
    assert copy.get() is None
    child = os.fork()
    if child == 0:
        os._exit(0 if copy.get_current() == "copy" else 1)
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
