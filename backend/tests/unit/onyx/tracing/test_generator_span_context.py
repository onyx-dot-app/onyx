import asyncio
from collections.abc import AsyncIterator
from contextlib import nullcontext

import pytest

from onyx.tracing.flows import LLMFlow
from onyx.tracing.framework import setup
from onyx.tracing.framework.create import ensure_trace, get_current_span
from onyx.tracing.framework.provider import DefaultTraceProvider
from onyx.tracing.llm_utils import traced_llm_call
from tests.unit.onyx.tracing.capture import CaptureProcessor


async def _synthesize_stream(with_trace: bool) -> AsyncIterator[bytes]:
    with (
        ensure_trace("voice_tts") if with_trace else nullcontext(),
        traced_llm_call(flow=LLMFlow.TTS, model="tts-1", provider="openai"),
    ):
        yield b"first"
        yield b"second"


async def _drain_in_new_task(stream: AsyncIterator[bytes]) -> list[bytes]:
    async def drain() -> list[bytes]:
        chunks = [chunk async for chunk in stream]
        assert get_current_span() is None
        return chunks

    return await asyncio.create_task(drain())


@pytest.mark.asyncio
@pytest.mark.parametrize("with_trace", [False, True])
async def test_span_in_a_stream_ends_when_another_task_finishes_the_stream(
    monkeypatch: pytest.MonkeyPatch, with_trace: bool
) -> None:
    processor = CaptureProcessor()
    provider = DefaultTraceProvider()
    provider.register_processor(processor)
    monkeypatch.setattr(setup, "GLOBAL_TRACE_PROVIDER", provider)

    stream = _synthesize_stream(with_trace)
    first = await stream.__anext__()
    rest = await _drain_in_new_task(stream)

    assert [first, *rest] == [b"first", b"second"]
    if with_trace:
        (span,) = processor.ended_spans
        assert span.error is None
