"""Compress large JSON responses for programs that sign in with a Bearer token.

Compression can leak a secret in a response through its size (BREACH). That attack
needs a browser that another site can drive, and that adds the credential itself.
So a request from a browser is never compressed, also not when it has a token: a
proxy in front of Onyx can turn its own cookie into a Bearer token.
"""

import gzip

import anyio
from anyio import to_thread
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_MIN_BYTES = 8 * 1024
# Level 6 takes three times the CPU for about 15% fewer bytes.
_LEVEL = 1
# Separate from the 40 request threads, which slow requests can fill.
_COMPRESSION_THREADS = anyio.CapacityLimiter(2)
# A file, a part of a file, or a body whose bytes the server already named.
_FIXED_BODY_HEADERS = (
    "content-encoding",
    "content-disposition",
    "content-range",
    "etag",
)


def _accepts_gzip(accept_encoding: str) -> bool:
    for coding in accept_encoding.lower().split(","):
        name, _, quality = coding.partition(";")
        if name.strip() == "gzip":
            # A quality of zero refuses the coding.
            return "".join(quality.split()).rstrip("0.") != "q="
    return False


def _accepts_compressed_json(scope: Scope) -> bool:
    if scope["type"] != "http":
        return False
    headers = Headers(scope=scope)
    return (
        headers.get("authorization", "").startswith("Bearer ")
        and _accepts_gzip(headers.get("accept-encoding", ""))
        # Browsers send Sec-Fetch-Site, and no page can remove it. Safari sends it
        # since 16.4, and no browser sends it over plain HTTP.
        and "sec-fetch-site" not in headers
        and "mozilla/" not in headers.get("user-agent", "").lower()
    )


def _is_large_json(start: Message) -> bool:
    headers = Headers(raw=start["headers"])
    return (
        headers.get("content-type", "").startswith("application/json")
        # A stream has no length.
        and int(headers.get("content-length", "0")) >= _MIN_BYTES
        and not any(name in headers for name in _FIXED_BODY_HEADERS)
    )


class TokenClientGZipMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not _accepts_compressed_json(scope):
            await self.app(scope, receive, send)
            return

        held_start: Message | None = None

        async def send_compressed(message: Message) -> None:
            nonlocal held_start
            if message["type"] == "http.response.start" and _is_large_json(message):
                held_start = message
                return
            if held_start is not None:
                start, held_start = held_start, None
                body = message.get("body", b"")
                # A response to HEAD can have a length and no body.
                if len(body) >= _MIN_BYTES and not message.get("more_body", False):
                    body = await to_thread.run_sync(
                        gzip.compress, body, _LEVEL, limiter=_COMPRESSION_THREADS
                    )
                    headers = MutableHeaders(raw=start["headers"])
                    headers["Content-Encoding"] = "gzip"
                    headers["Content-Length"] = str(len(body))
                    headers.add_vary_header("Accept-Encoding")
                    message = {**message, "body": body}
                await send(start)
            await send(message)

        await self.app(scope, receive, send_compressed)
