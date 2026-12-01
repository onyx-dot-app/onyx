"""The permission sync timeout for directory walks. The sync task checks its
timeout only per yielded group, and one large group's member pages can take
long, so a walk checks the deadline itself."""

import time

from onyx.configs.app_configs import PERMISSION_SYNC_TIMEOUT


def sync_deadline() -> float:
    """A ``time.monotonic()`` value ``PERMISSION_SYNC_TIMEOUT`` from now."""
    return time.monotonic() + PERMISSION_SYNC_TIMEOUT


def check_deadline(deadline: float | None, sync_name: str) -> None:
    """Raises when ``deadline`` has passed. None means no deadline."""
    if deadline is not None and time.monotonic() > deadline:
        raise RuntimeError(f"{sync_name} passed its {PERMISSION_SYNC_TIMEOUT}s timeout")
