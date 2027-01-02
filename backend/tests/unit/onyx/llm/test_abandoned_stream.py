"""A stream that its reader leaves early gives its connection back to the shared
pool at once. If the garbage collector closes it later, it can do so on a thread
that holds the pool's lock. That thread then waits for itself, and each later
LLM call of the process waits too (encode/httpcore#996)."""

import gc
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import MagicMock

import httpcore
import httpx
import pytest

from onyx.llm.litellm_singleton.ssrf_guard import close_litellm_responses
from onyx.llm.models import GenerationRequest, UserMessage
from onyx.llm.multi_llm import LitellmLLM

_CHUNK = {
    "id": "chatcmpl-1",
    "object": "chat.completion.chunk",
    "created": 1,
    "model": "test-model",
    "choices": [{"index": 0, "delta": {"content": "Hello"}, "finish_reason": None}],
}


@pytest.fixture
def endless_stream_url() -> Iterator[str]:
    """A provider that sends one chunk and then keeps the stream open."""
    stopped = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(f"data: {json.dumps(_CHUNK)}\n\n".encode())
            self.wfile.flush()
            stopped.wait()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ARG002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    stopped.set()
    server.shutdown()
    server.server_close()


@pytest.fixture
def pools(monkeypatch: pytest.MonkeyPatch) -> list[httpcore.ConnectionPool]:
    """The connection pools that send a request during the test."""
    used: list[httpcore.ConnectionPool] = []
    send = httpcore.ConnectionPool.handle_request

    def handle_request(
        self: httpcore.ConnectionPool, request: httpcore.Request
    ) -> httpcore.Response:
        used.append(self)
        return send(self, request)

    monkeypatch.setattr(httpcore.ConnectionPool, "handle_request", handle_request)
    return used


@pytest.mark.parametrize("provider", ["openai_compatible", "openrouter"])
def test_a_stream_that_its_reader_leaves_holds_no_pool_slot(
    endless_stream_url: str,
    pools: list[httpcore.ConnectionPool],
    provider: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The setting comes from the database.
    monkeypatch.setattr("onyx.llm.multi_llm._env_injection_enabled", lambda: False)
    llm = LitellmLLM(
        api_key="test-key",
        api_base=endless_stream_url,
        model_provider=provider,
        model_name="test-model",
        max_input_tokens=10000,
    )
    gc.collect()
    gc.disable()
    try:
        events = llm.stream(GenerationRequest(messages=[UserMessage(content="hi")]))
        assert any(event.type == "text_delta" for event in events)
        events.close()

        assert pools
        assert [pool.connections for pool in pools if pool.connections] == []
    finally:
        gc.enable()


def test_a_failed_close_does_not_stop_the_other_closes() -> None:
    broken, other = MagicMock(spec=httpx.Response), MagicMock(spec=httpx.Response)
    broken.close.side_effect = OSError("connection reset")

    close_litellm_responses([broken, other])

    other.close.assert_called_once_with()
