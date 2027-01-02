import asyncio
import base64
import json
import os
from collections.abc import AsyncGenerator, Callable, Coroutine
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException, Request, Response, status
from fastapi.routing import APIRoute
from starlette.types import Message

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal


class BasicAuthenticationError(HTTPException):
    def __init__(self, detail: str):
        super().__init__(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


class OnyxJSONEncoder(json.JSONEncoder):
    """Custom JSON encoder that converts datetime and UUID objects to strings."""

    def default(self, obj: Any) -> Any:  # ty: ignore[invalid-method-override]
        if isinstance(obj, datetime):
            return obj.isoformat()
        if isinstance(obj, UUID):
            return str(obj)
        return super().default(obj)


def get_json_line(
    json_dict: dict[str, Any], encoder: type[json.JSONEncoder] = OnyxJSONEncoder
) -> str:
    """
    Convert a dictionary to a JSON string with custom type handling, and add a newline.

    Args:
        json_dict: The dictionary to be converted to JSON.
        encoder: JSON encoder class to use, defaults to OnyxJSONEncoder.

    Returns:
        A JSON string representation of the input dictionary with a newline character.
    """
    return json.dumps(json_dict, cls=encoder) + "\n"


def make_short_id() -> str:
    """Fast way to generate a random 8 character id ... useful for tagging data
    to trace it through a flow. This is definitely not guaranteed to be unique and is
    targeted at the stated use case."""
    return base64.b32encode(os.urandom(5)).decode("utf-8")[:8]  # 5 bytes → 8 chars


async def client_left_signal(
    request: Request,
) -> AsyncGenerator[CancellationSignal, None]:
    """FastAPI dependency: a signal that is cancelled when the client closes the
    connection. A route with a long body, run under ``cancellation_scope`` of this
    signal, then starts no more model calls."""
    signal = CancellationSignal()

    async def watch() -> None:
        # FastAPI has read the body, so the next message is the disconnect.
        while (await request.receive())["type"] != "http.disconnect":
            pass
        # The mark does not wait for a thread. Callbacks close provider
        # connections, which can block.
        run_callbacks = signal.begin_cancel()
        await asyncio.to_thread(run_callbacks)

    watcher = asyncio.create_task(watch())
    try:
        yield signal
    finally:
        watcher.cancel()


async def read_bounded_body(request: Request, max_bytes: int) -> bytes:
    """The request body. Refuses a body over ``max_bytes`` with
    ``PAYLOAD_TOO_LARGE`` before it reads more than that."""
    declared = request.headers.get("Content-Length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise OnyxError(OnyxErrorCode.PAYLOAD_TOO_LARGE, "request body is too large")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_bytes:
            raise OnyxError(
                OnyxErrorCode.PAYLOAD_TOO_LARGE, "request body is too large"
            )
        body.extend(chunk)
    return bytes(body)


def bounded_body_route(max_bytes: int) -> type[APIRoute]:
    """A route class that refuses a body over ``max_bytes`` before FastAPI
    reads and parses it. A check of a parsed field is too late: the full body
    is already in memory."""

    class BoundedBodyRoute(APIRoute):
        def get_route_handler(
            self,
        ) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handler = super().get_route_handler()

            async def bounded_handler(request: Request) -> Response:
                body = await read_bounded_body(request, max_bytes)
                sent = False

                async def receive() -> Message:
                    nonlocal sent
                    if sent:
                        return {"type": "http.disconnect"}
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}

                return await handler(Request(request.scope, receive=receive))

            return bounded_handler

    return BoundedBodyRoute
