"""How long this docfetching process has waited for its source. A process runs
one attempt, so one clock is enough. The clock runs from the start of the task
to the first item, and then only while the connector fetches: time that Onyx
needs for its own work does not count."""

import time

_waiting_since: float | None = None


def source_wait_started() -> None:
    """Keeps a clock that already runs, so the checks before the first fetch and
    the first fetch count together."""
    global _waiting_since
    if _waiting_since is None:
        _waiting_since = time.monotonic()


def source_wait_ended() -> None:
    global _waiting_since
    _waiting_since = None


def seconds_waiting_for_source() -> float:
    since = _waiting_since
    return 0.0 if since is None else time.monotonic() - since
