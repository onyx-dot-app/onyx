"""Run a response without a server."""

import asyncio

from starlette.responses import Response
from starlette.types import Message


def sent_body_chunks(response: Response) -> list[bytes]:
    """The body chunks that `response` sends to a client that stays connected."""
    chunks: list[bytes] = []

    async def receive() -> Message:
        await asyncio.Event().wait()
        raise RuntimeError("Bug: the client stays connected")

    async def send(message: Message) -> None:
        if body := message.get("body"):
            chunks.append(body)

    asyncio.run(response({"type": "http"}, receive, send))
    return chunks
