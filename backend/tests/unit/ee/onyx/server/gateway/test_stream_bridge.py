import asyncio
import queue
import threading
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from anyio import to_thread

from ee.onyx.server.gateway import api, stream_bridge
from ee.onyx.server.gateway.stream_bridge import (
    finalize_tool_calls,
    merge_tool_call_delta,
)
from onyx.llm.model_response import (
    ChatCompletionDeltaToolCall,
    Delta,
    ModelResponseStream,
    ResponseFunctionCall,
    StreamingChoice,
)
from onyx.llm.models import ReasoningEffort, Usage
from onyx.tracing.flows import LLMFlow
from tests.unit.ee.onyx.server.gateway.stream_reader import read_frames
from tests.unit.stream_waits import BodyWaits


def _chunk(usage: Usage | None = None) -> ModelResponseStream:
    return ModelResponseStream(
        id="chunk",
        created="0",
        choice=StreamingChoice(delta=Delta(content="text")),
        usage=usage,
    )


@pytest.mark.parametrize(
    "worker,extra",
    [
        (api._stream_worker, {"structured_response_format": None}),
        (api._responses_stream_worker, {"response_id": "response", "created_at": 0}),
        (api._anthropic_stream_worker, {"message_id": "message"}),
    ],
)
@pytest.mark.parametrize("cancel_on_usage", [False, True])
def test_disconnect_records_trailing_usage(
    worker: Callable[..., None], extra: dict[str, Any], cancel_on_usage: bool
) -> None:
    cancelled = threading.Event()
    closed = threading.Event()
    usage = Usage(
        prompt_tokens=2,
        completion_tokens=3,
        total_tokens=5,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
    )

    def chunks() -> Iterator[ModelResponseStream]:
        try:
            if not cancel_on_usage:
                cancelled.set()
                yield _chunk()
            cancelled.set()
            yield _chunk(usage)
        finally:
            closed.set()

    llm = MagicMock()
    llm.stream_raw.return_value = chunks()
    span = MagicMock()
    with (
        patch.object(api, "llm_gateway_trace", return_value=nullcontext()),
        patch.object(api, "llm_generation_span", return_value=nullcontext(span)),
        patch.object(stream_bridge, "record_llm_span_output") as record,
    ):
        worker(
            llm=llm,
            flow=LLMFlow.LLM_GATEWAY,
            messages=[],
            tools=None,
            tool_choice=None,
            max_tokens=100,
            reasoning_effort=ReasoningEffort.AUTO,
            model="test",
            out=queue.Queue(),
            cancelled=cancelled,
            **extra,
        )

    record.assert_called_once()
    assert record.call_args.kwargs["usage"] == usage
    assert closed.is_set()


@pytest.mark.parametrize("limit", ["chunks", "time"])
def test_usage_drain_stops_at_limit(limit: str) -> None:
    closed = threading.Event()
    state = stream_bridge._StreamAccumulator()

    def chunks() -> Iterator[ModelResponseStream]:
        try:
            while True:
                yield _chunk()
        finally:
            closed.set()

    state.upstream = chunks()
    cancelled = threading.Event()
    cancelled.set()
    with (
        patch.object(stream_bridge, "_USAGE_DRAIN_MAX_CHUNKS", 2, create=True),
        patch.object(
            stream_bridge,
            "_USAGE_DRAIN_MAX_SECONDS",
            0 if limit == "time" else 10,
            create=True,
        ),
        stream_bridge._stream_worker_guard(
            None,
            "test",
            state,
            label="test",
            emit_error=MagicMock(),
            out=queue.Queue(),
            cancelled=cancelled,
        ),
    ):
        pass

    assert len(state.content) == (1 if limit == "time" else 2)
    assert closed.is_set()


def _delta(
    index: int,
    *,
    id: str | None = None,
    name: str | None = None,
    arguments: str | None = None,
) -> ChatCompletionDeltaToolCall:
    fn = (
        ResponseFunctionCall(name=name, arguments=arguments)
        if (name is not None or arguments is not None)
        else None
    )
    return ChatCompletionDeltaToolCall(id=id, index=index, type="function", function=fn)


def testmerge_tool_call_delta_single_call_across_chunks() -> None:
    buf: dict[int, ChatCompletionDeltaToolCall] = {}
    merge_tool_call_delta(
        buf, _delta(0, id="call_1", name="search", arguments='{"q":"')
    )
    merge_tool_call_delta(buf, _delta(0, arguments="hello"))
    merge_tool_call_delta(buf, _delta(0, arguments='"}'))

    finalized = finalize_tool_calls(buf)
    assert finalized is not None
    assert len(finalized) == 1
    tc = finalized[0]
    assert tc.id == "call_1"
    assert tc.function.name == "search"
    assert tc.function.arguments == '{"q":"hello"}'


def testmerge_tool_call_delta_multiple_calls_by_index() -> None:
    buf: dict[int, ChatCompletionDeltaToolCall] = {}
    merge_tool_call_delta(buf, _delta(0, id="call_a", name="fn_a", arguments='{"x":'))
    merge_tool_call_delta(buf, _delta(1, id="call_b", name="fn_b", arguments='{"y":'))
    merge_tool_call_delta(buf, _delta(0, arguments="1}"))
    merge_tool_call_delta(buf, _delta(1, arguments="2}"))

    finalized = finalize_tool_calls(buf)
    assert finalized is not None
    assert len(finalized) == 2
    assert finalized[0].id == "call_a"
    assert finalized[0].function.name == "fn_a"
    assert finalized[0].function.arguments == '{"x":1}'
    assert finalized[1].id == "call_b"
    assert finalized[1].function.name == "fn_b"
    assert finalized[1].function.arguments == '{"y":2}'


def testmerge_tool_call_delta_does_not_overwrite_first_id_or_name() -> None:
    buf: dict[int, ChatCompletionDeltaToolCall] = {}
    merge_tool_call_delta(
        buf, _delta(0, id="call_real", name="real_fn", arguments="{}")
    )
    # A later delta that (incorrectly) supplies a different id/name must not
    # clobber the first-seen values.
    merge_tool_call_delta(
        buf, _delta(0, id="call_ignored", name="ignored_fn", arguments="")
    )
    finalized = finalize_tool_calls(buf)
    assert finalized is not None
    assert finalized[0].id == "call_real"
    assert finalized[0].function.name == "real_fn"


def testfinalize_tool_calls_skips_entries_missing_required_fields() -> None:
    buf: dict[int, ChatCompletionDeltaToolCall] = {}
    merge_tool_call_delta(buf, _delta(0, id="call_ok", name="fn_ok", arguments="{}"))
    # Incomplete entry — never got an id or name
    merge_tool_call_delta(buf, _delta(1, arguments='{"partial":true}'))
    finalized = finalize_tool_calls(buf)
    assert finalized is not None
    assert len(finalized) == 1
    assert finalized[0].id == "call_ok"


def testfinalize_tool_calls_returns_none_for_empty_buffer() -> None:
    assert finalize_tool_calls({}) is None


def test_a_refused_stream_destination_emits_the_blocked_destination_error() -> None:
    from onyx.utils.url import SSRFException

    emit_error = MagicMock()
    with stream_bridge._stream_worker_guard(
        None,
        "test",
        stream_bridge._StreamAccumulator(),
        label="test",
        emit_error=emit_error,
        out=queue.Queue(),
        cancelled=threading.Event(),
    ):
        raise SSRFException("refused")

    emit_error.assert_called_once_with(
        message=stream_bridge._BLOCKED_DESTINATION_ERROR,
        error_type="invalid_request_error",
    )


def test_a_name_that_does_not_resolve_is_an_upstream_error() -> None:
    from onyx.utils.url import HostnameResolutionError

    emit_error = MagicMock()
    with stream_bridge._stream_worker_guard(
        None,
        "test",
        stream_bridge._StreamAccumulator(),
        label="test",
        emit_error=emit_error,
        out=queue.Queue(),
        cancelled=threading.Event(),
    ):
        raise HostnameResolutionError("unknown")

    assert emit_error.call_args.kwargs["error_type"] == "upstream_error"


def test_quiet_gateway_streams_hold_no_thread() -> None:
    """More open streams than the pool has threads, all waiting on a model."""
    answer = threading.Event()

    def worker(*, out: "queue.Queue[Any]", cancelled: threading.Event) -> None:
        stream_bridge._put_stream_item(out, "data: first\n\n", cancelled)
        answer.wait(10)
        stream_bridge._put_stream_item(out, "data: last\n\n", cancelled)
        stream_bridge._put_stream_item(out, stream_bridge._STREAM_END, cancelled)

    async def read() -> tuple[float, list[list[str]]]:
        limiter = to_thread.current_default_thread_limiter()
        bodies = [
            stream_bridge._sse_response(worker, {}).body_iterator.__aiter__()
            for _ in range(int(limiter.total_tokens) + 5)
        ]

        async def rest(body: Any) -> list[str]:
            return ["".join([chunk async for chunk in body])]

        first = [str(await anext(body)) for body in bodies]
        with BodyWaits(len(bodies)) as waits:
            tasks = [asyncio.create_task(rest(body)) for body in bodies]
            await waits.reached()
            held = limiter.borrowed_tokens
        answer.set()
        frames = await asyncio.gather(*tasks)
        return held, [[one, *more] for one, more in zip(first, frames, strict=True)]

    held, frames = asyncio.run(read())
    assert held == 0
    assert frames == [["data: first\n\n", "data: last\n\n"]] * len(frames)


def test_a_worker_that_dies_ends_the_stream() -> None:
    def worker(*, out: "queue.Queue[Any]", cancelled: threading.Event) -> None:
        stream_bridge._put_stream_item(out, "data: sent\n\n", cancelled)
        raise RuntimeError("outside the guard")

    with patch.object(threading, "excepthook"):
        frames = list(read_frames(stream_bridge._run_bridged_stream(worker, {})))
    assert frames == ["data: sent\n\n"]


def test_a_reader_that_stops_reading_stops_the_worker_at_the_queue_limit() -> None:
    sent: list[int] = []
    full = threading.Event()
    ended = threading.Event()

    def worker(*, out: "queue.Queue[Any]", cancelled: threading.Event) -> None:
        while stream_bridge._put_stream_item(out, "data: x\n\n", cancelled):
            sent.append(1)
            if out.full():
                full.set()
        ended.set()

    frames = read_frames(stream_bridge._run_bridged_stream(worker, {}))
    next(frames)
    assert full.wait(10)
    # The queue, and at most one step that the reader took.
    assert len(sent) < 5_000
    frames.close()
    assert ended.wait(10)
