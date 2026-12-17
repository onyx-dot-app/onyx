"""Check when Claude's thinking card opens, through the real LiteLLM stream."""

import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from onyx.chat.models import MessageRendering, RunDocuments
from onyx.chat.renderer import MessageRenderer, ResponseLayout
from onyx.llm.factory import get_llm
from onyx.llm.models import GenerationLifecycleEvent, GenerationRequest, UserMessage


def test_thinking_opens_before_the_first_summary_fragment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent_summary = False

    def event(kind: str, **fields: object) -> bytes:
        data = json.dumps({"type": kind, **fields})
        return f"event: {kind}\ndata: {data}\n\n".encode()

    def stream() -> Iterator[bytes]:
        nonlocal sent_summary
        yield event(
            "message_start",
            message={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [],
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        )
        yield event(
            "content_block_start",
            index=0,
            content_block={"type": "thinking", "thinking": ""},
        )
        sent_summary = True
        for text in ("Checking", " totals"):
            yield event(
                "content_block_delta",
                index=0,
                delta={"type": "thinking_delta", "thinking": text},
            )
        yield event(
            "content_block_delta",
            index=0,
            delta={"type": "signature_delta", "signature": "signed"},
        )
        yield event("content_block_stop", index=0)
        yield event(
            "content_block_start", index=1, content_block={"type": "text", "text": ""}
        )
        yield event(
            "content_block_delta", index=1, delta={"type": "text_delta", "text": "OK"}
        )
        yield event("content_block_stop", index=1)
        yield event(
            "message_delta",
            delta={"stop_reason": "end_turn"},
            usage={"output_tokens": 10},
        )
        yield event("message_stop")

    def send(
        _client: httpx.Client, request: httpx.Request, **_kwargs: Any
    ) -> httpx.Response:
        return httpx.Response(
            200,
            request=request,
            headers={"content-type": "text/event-stream"},
            content=stream(),
        )

    monkeypatch.setattr(httpx.Client, "send", send)
    client = get_llm(
        provider="anthropic",
        model="claude-opus-5-5",
        api_key="test-key",
        max_input_tokens=10000,
        deployment_name=None,
    )
    renderer = MessageRenderer(MessageRendering(), RunDocuments(), ResponseLayout())
    received = []
    with patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False):
        for update in client.stream(
            GenerationRequest(messages=[UserMessage(content="Check the totals")])
        ):
            if isinstance(update, GenerationLifecycleEvent):
                continue
            received.extend(
                (packet.obj.type, sent_summary) for packet in renderer.consume(update)
            )
    assert received[:5] == [
        ("reasoning_start", False),
        ("reasoning_delta", True),
        ("reasoning_delta", True),
        ("reasoning_done", True),
        ("section_end", True),
    ]
    assert renderer.reasoning == "Checking totals"
