"""Reads a gateway stream body as the API server does."""

import asyncio
from collections.abc import Generator

from onyx.server.stream_body import StreamPause, stream_body


def read_frames(
    body: Generator[str | StreamPause, None, None],
) -> Generator[str, None, None]:
    """The frames of `body`. Closing the reader is a client disconnect."""
    chunks = stream_body(body)

    async def next_chunk() -> str | None:
        return await anext(chunks, None)

    with asyncio.Runner() as runner:
        try:
            while (chunk := runner.run(next_chunk())) is not None:
                # One body chunk can hold several frames.
                yield from (f"{frame}\n\n" for frame in chunk.split("\n\n")[:-1])
        finally:
            runner.run(chunks.aclose())
