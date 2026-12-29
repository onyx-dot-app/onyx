"""Data that another server owns, kept in memory and refreshed in the background.

Requests hold a thread and database connections, so they must not wait for an
outside server. They read the copy that this process has, and one background
thread replaces an old copy.
"""

import asyncio
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Generic, TypeVar

import httpx

from onyx.utils.logger import setup_logger

logger = setup_logger()

T = TypeVar("T")

FETCH_TIMEOUT_S = 15.0


def fetch_within_deadline(
    url: str, headers: dict[str, str] | None = None
) -> httpx.Response:
    """GET with one limit for the whole fetch. The timeouts of httpx start
    again for each address of the host and for each part of the body. For
    threads without a running event loop."""

    async def fetch() -> httpx.Response:
        async with (
            asyncio.timeout(FETCH_TIMEOUT_S),
            httpx.AsyncClient(timeout=FETCH_TIMEOUT_S, follow_redirects=True) as client,
        ):
            return await client.get(url, headers=headers)

    return asyncio.run(fetch())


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

    def _start_refresh(self) -> threading.Thread:
        """
        Start a background refresh unless one is already running.

        Returns:
            The running (or just-started) refresh thread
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
            self._refresh_thread = thread
            thread.start()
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
        self._start_refresh().join()


class RemoteCopy(BackgroundRefresh, Generic[T]):
    """The last good result of `fetch`, which returns None when it fails."""

    def __init__(
        self,
        *,
        name: str,
        fetch: Callable[[], T | None],
        cache_duration: float,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(name=name, cache_duration=cache_duration)
        self._fetch = fetch
        self._retry_after = cache_duration if retry_after is None else retry_after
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

    def get(self) -> T | None:
        """The last good copy, at once. None until the first fetch succeeds.
        An old copy starts a refresh."""
        if self._should_refresh():
            self._start_refresh()
        return self._copy

    def get_current(self) -> T | None:
        """The copy, after a refresh if it is old. None when the last fetch
        failed. This waits for the outside server, FETCH_TIMEOUT_S at most, so
        it is only for background jobs and rare actions of an admin."""
        if self._should_refresh():
            self._start_refresh().join(FETCH_TIMEOUT_S)
        return None if self._failed or self._should_refresh() else self._copy
