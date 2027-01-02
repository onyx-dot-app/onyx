"""An outside file that does not answer must not hold a request."""

import gzip
import os
import socket
import threading
import time
from collections.abc import Callable, Generator
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from onyx.utils import background_refresh
from onyx.utils.background_refresh import (
    RemoteCopy,
    fetch_within_deadline,
    refresh_old_copies,
)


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


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Generator[_Clock, None, None]:
    fake = _Clock()
    with patch.object(background_refresh, "time", fake):
        yield fake


def test_old_copy_is_served_while_one_refresh_runs(
    answer: threading.Event, clock: _Clock
) -> None:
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

    clock.now += 1001
    assert [copy.get() for _ in range(20)] == ["old"] * 20
    answer.set()
    copy.join()
    assert copy.get() == "new"
    assert len(fetches) == 2


def test_failed_refresh_keeps_the_good_copy_and_pauses(clock: _Clock) -> None:
    answers: list[str | Exception | None] = ["good", None, ValueError("x"), "better"]

    def fetch() -> str | None:
        result = answers.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    copy = _copy(fetch, retry_after=10)
    assert copy.get_current() == "good"

    for remaining in (2, 1):
        clock.now += 1001
        # A job that needs the present file learns that it is not available.
        assert copy.get_current() is None
        assert copy.get() == "good"
        assert len(answers) == remaining

    clock.now += 11
    assert copy.get_current() == "better"


def test_failed_thread_start_keeps_the_copy_and_a_later_read_retries(
    clock: _Clock,
) -> None:
    answers = ["old", "new"]
    copy = _copy(lambda: answers.pop(0))
    assert copy.get_current() == "old"

    clock.now += 1001
    with patch.object(
        threading.Thread, "start", side_effect=RuntimeError("can't start new thread")
    ):
        assert copy.get() == "old"
        assert copy.get_current() is None
        copy.join()
    assert copy.get_current() == "new"


def test_wait_for_the_first_copy_is_bounded(answer: threading.Event) -> None:
    def fetch() -> None:
        answer.wait(5)

    copy = RemoteCopy(
        name="test file", fetch=fetch, cache_duration=1000, wait_limit=0.05
    )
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


def test_a_copy_can_wait_longer_than_the_default_limit() -> None:
    """The tenant limits: no answer yet must not read as "no limits"."""
    release = threading.Event()

    def fetch() -> str:
        release.wait(5)
        return "limits"

    copy = RemoteCopy(name="test", fetch=fetch, cache_duration=1000, wait_limit=5)
    threading.Timer(0.1, release.set).start()
    with patch.object(background_refresh, "FETCH_TIMEOUT_S", 0.01):
        assert copy.get_current() == "limits"


def test_many_old_copies_share_one_wait(answer: threading.Event) -> None:
    def fetch() -> None:
        answer.wait(5)

    copies = [_copy(fetch) for _ in range(10)]
    started = time.monotonic()
    with patch.object(background_refresh, "FETCH_TIMEOUT_S", 0.1):
        refresh_old_copies(copies)
    # 1 second if each copy had its own limit.
    assert time.monotonic() - started < 0.8


def test_hanging_dns_lookup_frees_the_caller_and_keeps_one_thread(
    answer: threading.Event,
) -> None:
    lookups: list[object] = []

    def hang(host: object, *_args: object, **_kwargs: object) -> None:
        lookups.append(host)
        answer.wait(5)
        raise socket.gaierror("no answer")

    with (
        patch.object(background_refresh, "FETCH_TIMEOUT_S", 0.05),
        patch("socket.getaddrinfo", hang),
    ):
        for _ in range(5):
            with pytest.raises(TimeoutError):
                fetch_within_deadline("http://files.test/models.json")
            assert not answer.is_set()
        answer.set()
        for thread in threading.enumerate():
            if thread.name == "fetch":
                thread.join(5)
    assert len(lookups) == 1


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        if self.path == "/slow":
            self.end_headers()
            with suppress(OSError):
                for _ in range(500):
                    self.wfile.write(b" ")
                    threading.Event().wait(0.01)
            return
        body = gzip.compress(b'{"a": 1}')
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server() -> Generator[str, None, None]:
    http_server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(
        target=http_server.serve_forever, args=(0.01,), daemon=True
    ).start()
    yield f"http://127.0.0.1:{http_server.server_port}"
    http_server.shutdown()
    http_server.server_close()


def test_fetch_decodes_the_body(server: str) -> None:
    assert fetch_within_deadline(f"{server}/file").json() == {"a": 1}


def test_thread_ends_when_the_body_arrives_slowly(server: str) -> None:
    with patch.object(background_refresh, "FETCH_TIMEOUT_S", 0.1):
        with pytest.raises(TimeoutError):
            fetch_within_deadline(f"{server}/slow")
        for thread in threading.enumerate():
            if thread.name == "fetch":
                thread.join(2)
                assert not thread.is_alive()
