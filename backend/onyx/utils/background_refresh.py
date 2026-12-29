"""Data that another server owns, kept in memory and refreshed in the background.

Requests hold a thread and database connections, so they must not wait for an
outside server. They read the copy that this process has, and one background
thread replaces an old copy.
"""

import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from typing import Any, Generic, TypeVar

import httpx

from onyx.utils.logger import setup_logger

logger = setup_logger()

T = TypeVar("T")

FETCH_TIMEOUT_S = 15.0
# For each address of the host, so that a fetch gets to a second address.
_CONNECT_TIMEOUT_S = 3.0

_running_fetches: dict[str, tuple[threading.Thread, Future[httpx.Response]]] = {}
_running_fetches_lock = threading.Lock()


def _fetch(
    url: str, headers: dict[str, str] | None, result: Future[httpx.Response]
) -> None:
    deadline = time.monotonic() + FETCH_TIMEOUT_S
    try:
        with (
            httpx.Client(
                timeout=httpx.Timeout(FETCH_TIMEOUT_S, connect=_CONNECT_TIMEOUT_S),
                follow_redirects=True,
            ) as client,
            client.stream("GET", url, headers=headers) as response,
        ):
            body = bytearray()
            for part in response.iter_raw():
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{url} sent its body too slowly")
                body += part
        result.set_result(
            httpx.Response(
                response.status_code,
                headers=response.headers,
                content=bytes(body),
                request=response.request,
            )
        )
    except Exception as e:
        result.set_exception(e)
    finally:
        with _running_fetches_lock:
            _running_fetches.pop(url, None)


def fetch_within_deadline(
    url: str, headers: dict[str, str] | None = None
) -> httpx.Response:
    """GET that returns or raises after FETCH_TIMEOUT_S at most. The timeouts
    of httpx do not count the DNS lookup, and they start again for each address
    of the host and for each part of the body. So the fetch has a thread of its
    own, which the caller leaves behind at the limit. Callers with the same URL
    share one fetch, so a URL never has more than one thread."""
    with _running_fetches_lock:
        running = _running_fetches.get(url)
        # After a fork, the child has the entry but not the thread.
        if running is None or not running[0].is_alive():
            result: Future[httpx.Response] = Future()
            thread = threading.Thread(
                target=_fetch, args=(url, headers, result), name="fetch", daemon=True
            )
            thread.start()
            running = _running_fetches[url] = (thread, result)
    return running[1].result(timeout=FETCH_TIMEOUT_S)


class BackgroundRefresh(ABC):
    """Runs at most one refresh at a time, on a thread of its own."""

    def __init__(self, *, name: str, cache_duration: float) -> None:
        self._name = name
        self._cache_duration = cache_duration
        # Monotonic time of the last refresh. None until the first one, and
        # again when a caller forces one.
        self._last_fetch_time: float | None = None
        # Guards check-and-set of the refresh thread so only one refresh
        # runs at a time. Never held during network calls.
        self._spawn_lock = threading.Lock()
        self._refresh_thread: threading.Thread | None = None

    @abstractmethod
    def _refresh(self) -> None:
        """Fetch the data and swap the copy. Runs on the refresh thread."""

    def _should_refresh(self) -> bool:
        # One read: another thread's refresh_now() may set it to None between
        # the check and the subtraction.
        last_fetch_time = self._last_fetch_time
        if last_fetch_time is None:
            return True
        return (time.monotonic() - last_fetch_time) > self._cache_duration

    def _run_refresh(self) -> None:
        # The age counts from the start, so a caller that runs once in each
        # cache_duration finds the copy old each time.
        started = time.monotonic()
        try:
            self._refresh()
        except Exception:
            logger.exception("Failed to refresh %s", self._name)
        finally:
            self._last_fetch_time = started

    def _start_refresh(self) -> threading.Thread | None:
        """
        Start a background refresh unless one is already running.

        Returns:
            The running (or just-started) refresh thread. None when the
            process cannot start a thread now; a later read tries again.
        """
        with self._spawn_lock:
            thread = self._refresh_thread
            if thread is not None:
                if thread.is_alive():
                    return thread
                # Re-check staleness under the lock: a refresh may have
                # completed after the caller decided one was needed
                if not self._should_refresh():
                    return thread
            thread = threading.Thread(
                target=self._run_refresh,
                name=f"{self._name.replace(' ', '-')}-refresh",
                daemon=True,
            )
            try:
                thread.start()
            except RuntimeError:
                logger.exception("Could not start the refresh of %s", self._name)
                return None
            self._refresh_thread = thread
            return thread

    def join(self) -> None:
        """Wait for a running refresh. Starts none."""
        thread = self._refresh_thread
        if thread is not None:
            thread.join()

    def refresh_now(self) -> None:
        """
        Fetch the data and wait for it.

        Normal refreshes run in the background when the copy is old. This
        is for a caller that needs the new data before it goes on.
        """
        self._last_fetch_time = None
        self._start_refresh()
        self.join()


class RemoteCopy(BackgroundRefresh, Generic[T]):
    """The last good result of `fetch`, which returns None when it fails."""

    def __init__(
        self,
        *,
        name: str,
        fetch: Callable[[], T | None],
        cache_duration: float,
        retry_after: float | None = None,
        wait_limit: float | None = FETCH_TIMEOUT_S,
    ) -> None:
        super().__init__(name=name, cache_duration=cache_duration)
        self._fetch = fetch
        self._retry_after = cache_duration if retry_after is None else retry_after
        self._wait_limit = wait_limit
        self._copy: T | None = None
        self._failed = False

    def _refresh(self) -> None:
        self._failed = True
        fetched = self._fetch()
        if fetched is not None:
            self._copy = fetched
            self._failed = False

    def _should_refresh(self) -> bool:
        last_fetch_time = self._last_fetch_time
        if last_fetch_time is None:
            return True
        pause = self._retry_after if self._failed else self._cache_duration
        return (time.monotonic() - last_fetch_time) > pause

    def refresh_if_old(self) -> threading.Thread | None:
        """The running refresh, or None when the copy is not old."""
        return self._start_refresh() if self._should_refresh() else None

    def get(self) -> T | None:
        """The last good copy, at once. None until the first fetch succeeds.
        An old copy starts a refresh."""
        self.refresh_if_old()
        return self._copy

    def get_current(self) -> T | None:
        """The copy, after a refresh if it is old. None when the last fetch
        failed. This waits for the outside server, `wait_limit` at most, so it
        is only for background jobs and rare actions of an admin."""
        refresh = self.refresh_if_old()
        if refresh is not None:
            refresh.join(self._wait_limit)
        return None if self._failed or self._should_refresh() else self._copy


def refresh_old_copies(copies: Iterable[RemoteCopy[Any]]) -> None:
    """Refresh the old copies at the same time and wait for them. All of them
    share one limit of FETCH_TIMEOUT_S."""
    deadline = time.monotonic() + FETCH_TIMEOUT_S
    threads = [copy.refresh_if_old() for copy in copies]
    for thread in threads:
        if thread is not None:
            thread.join(max(0.0, deadline - time.monotonic()))
