"""Shared SSE-over-thread streaming primitives for the EE LLM gateway.

The translation and native passthrough paths share these helpers to avoid a
circular import.
"""

import queue
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from typing import Any, Protocol, cast, runtime_checkable

from fastapi.responses import StreamingResponse

from onyx.llm.exceptions import LLMRateLimitError, LLMTimeoutError
from onyx.llm.model_request import RequestFunctionCall, ToolCall
from onyx.llm.model_response import (
    ChatCompletionDeltaToolCall,
    ModelResponseStream,
    ResponseFunctionCall,
)
from onyx.llm.models import Usage
from onyx.server.stream_body import NotifyingQueue, StreamPause, stream_body
from onyx.tracing.framework.span_data import GenerationSpanData
from onyx.tracing.framework.spans import Span
from onyx.tracing.llm_utils import record_llm_span_output
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import start_thread_with_context
from onyx.utils.url import HostnameResolutionError, SSRFException

logger = setup_logger()

_STREAM_END = object()
# Each item ends a pause, so this only bounds it.
_MAX_PAUSE_S = 60.0


@runtime_checkable
class _ClosableStream(Protocol):
    """LLM.stream is declared Iterator, which carries no close(); every real
    implementation is a generator, and an abandoned one must be closed so the
    provider connection is released."""

    def close(self) -> None: ...


def _put_stream_item(
    out: "queue.Queue[Any]", item: Any, cancelled: threading.Event
) -> bool:
    while not cancelled.is_set():
        try:
            out.put(item, timeout=0.1)
            return True
        except queue.Full:
            continue
    return False


class _StreamAccumulator:
    def __init__(self) -> None:
        self.content: list[str] = []
        self.reasoning: list[str] = []
        self.usage: Usage | None = None
        self.tool_call_buffer: dict[int, ChatCompletionDeltaToolCall] = {}
        # Iterator[ModelResponseStream] for LLM.stream(); an ExitStack for the
        # Anthropic passthrough, which must close both the httpx response and
        # client. Only the presence of .close() (_ClosableStream) is relied on.
        self.upstream: Iterator[ModelResponseStream] | _ClosableStream | None = None

    def observe(self, chunk: ModelResponseStream) -> None:
        if chunk.usage:
            self.usage = chunk.usage
        if chunk.choice.delta.content:
            self.content.append(chunk.choice.delta.content)
        if chunk.choice.delta.reasoning_content:
            self.reasoning.append(chunk.choice.delta.reasoning_content)
        for delta_tc in chunk.choice.delta.tool_calls:
            merge_tool_call_delta(self.tool_call_buffer, delta_tc)

    @property
    def text(self) -> str:
        return "".join(self.content)


_USAGE_DRAIN_MAX_CHUNKS = 2_000
_USAGE_DRAIN_MAX_SECONDS = 10.0


def _drain_for_usage(state: _StreamAccumulator, label: str, model: str) -> None:
    """Read trailing usage after disconnect, within chunk and elapsed-time limits."""
    upstream = state.upstream
    if state.usage is not None or not isinstance(upstream, Iterator):
        return
    chunks = cast(Iterator[ModelResponseStream], upstream)
    deadline = time.monotonic() + _USAGE_DRAIN_MAX_SECONDS
    try:
        for count, chunk in enumerate(chunks, start=1):
            state.observe(chunk)
            if state.usage is not None:
                return
            if count >= _USAGE_DRAIN_MAX_CHUNKS or time.monotonic() >= deadline:
                break
    except Exception as drain_error:
        logger.warning(
            "LLM gateway %s usage drain failed (%s) for model %s",
            label,
            type(drain_error).__name__,
            model,
        )


_RATE_LIMIT_ERROR = (
    "The selected model is temporarily rate limited.",
    "rate_limit_error",
)
_TIMEOUT_ERROR = ("The selected model did not respond in time.", "timeout_error")
_UPSTREAM_ERROR = ("The upstream LLM request failed.", "upstream_error")
_BLOCKED_DESTINATION_ERROR = (
    "The model provider's URL names an address Onyx does not connect to."
)


@contextmanager
def _stream_worker_guard(
    span: Span[GenerationSpanData] | None,
    model: str,
    state: _StreamAccumulator,
    *,
    label: str,
    emit_error: Callable[..., None],
    out: "queue.Queue[Any]",
    cancelled: threading.Event,
) -> Iterator[None]:
    """The HTTP status is already sent by the time a worker runs, so upstream
    failures surface in-band as a protocol error frame rather than raising."""
    try:
        yield
    except Exception as exc:
        if isinstance(exc, LLMRateLimitError):
            message, error_type = _RATE_LIMIT_ERROR
        elif isinstance(exc, LLMTimeoutError):
            message, error_type = _TIMEOUT_ERROR
        elif isinstance(exc, SSRFException) and not isinstance(
            exc, HostnameResolutionError
        ):
            message, error_type = _BLOCKED_DESTINATION_ERROR, "invalid_request_error"
        else:
            message, error_type = _UPSTREAM_ERROR
        if span is not None:
            span.set_error(
                {"message": f"{type(exc).__name__}: {error_type}", "data": None}
            )
        logger.warning(
            "LLM gateway %s failed (%s, %s) for model %s",
            label,
            error_type,
            type(exc).__name__,
            model,
        )
        emit_error(message=message, error_type=error_type)
    finally:
        _drain_for_usage(state, label, model)
        try:
            if isinstance(state.upstream, _ClosableStream):
                state.upstream.close()
        except Exception as cleanup_error:
            logger.warning(
                "LLM gateway %s cleanup failed (%s) for model %s",
                label,
                type(cleanup_error).__name__,
                model,
            )
        try:
            if span is not None:
                record_llm_span_output(
                    span,
                    output=state.text or None,
                    usage=state.usage,
                    reasoning="".join(state.reasoning) or None,
                    tool_calls=finalize_tool_calls(state.tool_call_buffer),
                )
        except Exception as span_error:
            logger.warning(
                "LLM gateway %s span cleanup failed (%s) for model %s",
                label,
                type(span_error).__name__,
                model,
            )
        finally:
            _put_stream_item(out, _STREAM_END, cancelled)


def _run_bridged_stream(
    worker: Callable[..., None], worker_kwargs: dict[str, Any]
) -> Generator[str | StreamPause, None, None]:
    """Bridge a stream worker through a queue so the whole consumption —
    including the generation span's ContextVar enter/exit — happens on ONE
    thread. Yielding directly from a sync generator breaks under Starlette,
    which resumes the generator on varying threadpool threads (ContextVar
    tokens can't be reset across contexts)."""
    out = NotifyingQueue[Any](maxsize=256)
    cancelled = threading.Event()

    def run_worker() -> None:
        try:
            worker(**worker_kwargs, out=out, cancelled=cancelled)
        finally:
            # A worker that dies outside its guard must also end the body.
            _put_stream_item(out, _STREAM_END, cancelled)

    start_thread_with_context(run_worker, name="llm-gateway-stream", daemon=True)
    try:
        while True:
            try:
                item = out.get_nowait()
            except queue.Empty:
                # Each item is a finished frame, so sending it is short work.
                yield StreamPause(_MAX_PAUSE_S, out.notify, lambda: True)
                continue
            if item is _STREAM_END:
                return
            yield item
    finally:
        cancelled.set()


def _sse_response(
    worker: Callable[..., None], worker_kwargs: dict[str, Any]
) -> StreamingResponse:
    return StreamingResponse(
        stream_body(_run_bridged_stream(worker, worker_kwargs)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def merge_tool_call_delta(
    buffer: dict[int, ChatCompletionDeltaToolCall],
    delta: ChatCompletionDeltaToolCall,
) -> None:
    """Merge a single streaming tool-call delta into the per-``index`` buffer.

    Streaming tool calls from LiteLLM arrive as partial fragments:
    - Early chunks for a given ``index`` usually carry ``id`` and
      ``function.name`` (and possibly the first slice of ``function.arguments``).
    - Subsequent chunks for the same ``index`` carry additional
      ``function.arguments`` fragments with ``id`` / ``name`` set to ``None``.

    This helper merges them in place: it preserves the first seen ``id`` and
    ``function.name`` and concatenates ``function.arguments`` fragments. The
    result is a dict of complete ``ChatCompletionDeltaToolCall`` objects
    keyed by ``index`` that can be converted to fully-formed ``ToolCall``
    objects via :func:`finalize_tool_calls`.
    """
    existing = buffer.get(delta.index)
    if existing is None:
        # Copy into a fresh pydantic model so later mutations don't leak back
        # into the caller's chunk object.
        delta_fn = delta.function
        buffer[delta.index] = ChatCompletionDeltaToolCall(
            id=delta.id,
            index=delta.index,
            type=delta.type,
            function=(
                ResponseFunctionCall(
                    name=delta_fn.name if delta_fn else None,
                    arguments=delta_fn.arguments if delta_fn else None,
                )
                if delta_fn is not None
                else None
            ),
        )
        return

    if delta.id and not existing.id:
        existing.id = delta.id
    if delta.function is not None:
        if existing.function is None:
            existing.function = ResponseFunctionCall(
                name=delta.function.name,
                arguments=delta.function.arguments,
            )
        else:
            if delta.function.name and not existing.function.name:
                existing.function.name = delta.function.name
            if delta.function.arguments:
                existing.function.arguments = (
                    existing.function.arguments or ""
                ) + delta.function.arguments


def finalize_tool_calls(
    buffer: dict[int, ChatCompletionDeltaToolCall],
) -> list[ToolCall] | None:
    """Convert a reassembled delta buffer into a list of complete ``ToolCall``.

    Entries missing a required field (``id`` or ``function.name``) are skipped
    — these would indicate a truncated / malformed stream, and it's safer to
    log nothing for that index than to fabricate a partial record.
    """
    if not buffer:
        return None

    finalized: list[ToolCall] = []
    for idx in sorted(buffer.keys()):
        delta = buffer[idx]
        if delta.id is None or delta.function is None or delta.function.name is None:
            continue
        finalized.append(
            ToolCall(
                id=delta.id,
                type="function",
                function=RequestFunctionCall(
                    name=delta.function.name,
                    arguments=delta.function.arguments or "",
                ),
            )
        )
    return finalized or None
