"""Freezes a lock holder just before one of its calls to the cache or to another
stepped object, so a test can let its successor run in between."""

from collections.abc import Callable
from typing import Any

from onyx.cache.interface import CacheBackend, CacheLock


class Steps:
    """Counts the outside calls of one operation, and freezes it at one."""

    def __init__(self) -> None:
        self.freeze_at = 0
        self.on_freeze: Callable[[], None] = lambda: None
        self.active = False
        self.count = 0

    def __call__(self) -> None:
        if not self.active:
            return
        self.count += 1
        if self.count == self.freeze_at:
            self.active = False
            self.on_freeze()
            self.active = True


class SteppedLock:
    def __init__(self, lock: CacheLock, steps: Steps) -> None:
        self._lock = lock
        self._steps = steps

    def __getattr__(self, name: str) -> Any:
        # The name is dynamic: the proxy passes every method on.
        method = getattr(self._lock, name)  # ods: ignore[getattr]
        return _stepped(method, self._steps)

    def __enter__(self) -> "SteppedLock":
        self._steps()
        self._lock.__enter__()
        return self

    def __exit__(self, *args: object) -> None:
        self._steps()
        self._lock.__exit__(*args)


class SteppedCache:
    def __init__(self, cache: CacheBackend, steps: Steps) -> None:
        self._cache = cache
        self._steps = steps

    def lock(self, name: str, timeout: float | None = None) -> SteppedLock:
        return SteppedLock(self._cache.lock(name, timeout), self._steps)

    def __getattr__(self, name: str) -> Any:
        # The name is dynamic: the proxy passes every method on.
        method = getattr(self._cache, name)  # ods: ignore[getattr]
        return _stepped(method, self._steps)


def _stepped(call: Callable[..., Any], steps: Steps) -> Callable[..., Any]:
    def run(*args: Any, **kwargs: Any) -> Any:
        steps()
        return call(*args, **kwargs)

    return run
