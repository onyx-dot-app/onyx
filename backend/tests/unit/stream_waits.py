"""Waits until open stream bodies wait on the event loop."""

import asyncio
from unittest.mock import patch

from onyx.server import stream_body as stream_body_module
from onyx.server.stream_body import StreamPause, _wait


class BodyWaits:
    """Counts the bodies that got to a wait on the event loop."""

    def __init__(self, expected: int = 1) -> None:
        self._left = expected
        self._all = asyncio.Event()
        self._patch = patch.object(stream_body_module, "_wait", self._wait)

    async def _wait(self, pause: StreamPause) -> None:
        self._left -= 1
        if self._left == 0:
            self._all.set()
        await _wait(pause)

    async def reached(self) -> None:
        """Returns after 5 s also when a body never waits on the loop."""
        try:
            async with asyncio.timeout(5):
                await self._all.wait()
        except TimeoutError:
            pass

    def __enter__(self) -> "BodyWaits":
        self._patch.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._patch.stop()
