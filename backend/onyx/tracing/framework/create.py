from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, JsonValue

from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

from .setup import get_trace_provider
from .span_data import AgentSpanData, FunctionSpanData, GenerationSpanData
from .spans import Span
from .traces import Trace, TraceContentMode

if TYPE_CHECKING:
    pass

logger = setup_logger(__name__)


class ChatTraceMetadata(BaseModel):
    tenant_id: str = Field(default_factory=get_current_tenant_id)
    chat_session_id: str | None = None
    user_id: str | None = None


class SearchTraceMetadata(BaseModel):
    """Trace metadata for search entry points that have no chat session."""

    tenant_id: str = Field(default_factory=get_current_tenant_id)
    user_id: str | None = None
    persona_id: int | None = None


def trace(
    workflow_name: str,
    trace_id: str | None = None,
    group_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    disabled: bool = False,
    content_mode: TraceContentMode = TraceContentMode.FULL,
    *,
    root_trace_id: str | None = None,
) -> Trace:
    """
    Create a new trace. The trace will not be started automatically; you should either use
    it as a context manager (`with trace(...):`) or call `trace.start()` + `trace.finish()`
    manually.

    In addition to the workflow name and optional grouping identifier, you can provide
    an arbitrary metadata dictionary to attach additional user-defined information to
    the trace.

    Args:
        workflow_name: The name of the logical app or workflow. For example, you might provide
            "code_bot" for a coding agent, or "customer_support_agent" for a customer support agent.
        trace_id: The ID of the trace. Optional. If not provided, we will generate an ID. We
            recommend using `util.gen_trace_id()` to generate a trace ID, to guarantee that IDs are
            correctly formatted.
        group_id: Optional grouping identifier to link multiple traces from the same conversation
            or process. For instance, you might use a chat thread ID.
        metadata: Optional dictionary of additional metadata to attach to the trace.
        disabled: If True, we will return a Trace but the Trace will not be recorded.
        root_trace_id: The ID of the trace that this trace continues. See
            `Trace.root_trace_id`.

    Returns:
        The newly created trace object.
    """
    current_trace = get_trace_provider().get_current_trace()
    if current_trace:
        logger.warning(
            "Trace already exists. Creating a new trace, but this is probably a mistake."
        )

    return get_trace_provider().create_trace(
        name=workflow_name,
        trace_id=trace_id,
        group_id=group_id,
        metadata=metadata,
        content_mode=content_mode,
        disabled=disabled,
        root_trace_id=root_trace_id,
    )


@contextmanager
def ensure_trace(
    workflow_name: str,
    trace_id: str | None = None,
    group_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    disabled: bool = False,
    content_mode: TraceContentMode = TraceContentMode.FULL,
) -> Iterator[Trace | None]:
    """
    Ensure a trace exists. If a trace is already active, reuse it.
    Otherwise, create a new trace for the duration of the context.
    """
    current_trace = get_trace_provider().get_current_trace()
    if current_trace:
        yield current_trace
        return

    with trace(
        workflow_name=workflow_name,
        trace_id=trace_id,
        group_id=group_id,
        metadata=metadata,
        content_mode=content_mode,
        disabled=disabled,
    ) as created_trace:
        yield created_trace


def get_current_trace() -> Trace | None:
    """Returns the currently active trace, if present."""
    return get_trace_provider().get_current_trace()


def get_current_span() -> Span[Any] | None:
    """Returns the currently active span, if present."""
    return get_trace_provider().get_current_span()


def agent_span(
    name: str,
    handoffs: list[str] | None = None,
    tools: list[str] | None = None,
    output_type: str | None = None,
    span_id: str | None = None,
    parent: Trace | Span[Any] | None = None,
    disabled: bool = False,
) -> Span[AgentSpanData]:
    """Create a new agent span. The span will not be started automatically, you should either do
    `with agent_span() ...` or call `span.start()` + `span.finish()` manually.

    Args:
        name: The name of the agent.
        handoffs: Optional list of agent names to which this agent could hand off control.
        tools: Optional list of tool names available to this agent.
        output_type: Optional name of the output type produced by the agent.
        span_id: The ID of the span. Optional. If not provided, we will generate an ID. We
            recommend using `util.gen_span_id()` to generate a span ID, to guarantee that IDs are
            correctly formatted.
        parent: The parent span or trace. If not provided, we will automatically use the current
            trace/span as the parent.
        disabled: If True, we will return a Span but the Span will not be recorded.

    Returns:
        The newly created agent span.
    """
    return get_trace_provider().create_span(
        span_data=AgentSpanData(
            name=name, handoffs=handoffs, tools=tools, output_type=output_type
        ),
        span_id=span_id,
        parent=parent,
        disabled=disabled,
    )


def function_span(
    name: str,
    input: str | None = None,
    output: str | None = None,
    span_id: str | None = None,
    parent: Trace | Span[Any] | None = None,
    disabled: bool = False,
    *,
    metadata: Mapping[str, JsonValue] | None = None,
) -> Span[FunctionSpanData]:
    """Create a new function span. The span will not be started automatically, you should either do
    `with function_span() ...` or call `span.start()` + `span.finish()` manually.

    Args:
        name: The name of the function.
        input: The input to the function.
        output: The output of the function.
        span_id: The ID of the span. Optional. If not provided, we will generate an ID. We
            recommend using `util.gen_span_id()` to generate a span ID, to guarantee that IDs are
            correctly formatted.
        parent: The parent span or trace. If not provided, we will automatically use the current
            trace/span as the parent.
        disabled: If True, we will return a Span but the Span will not be recorded.
        metadata: Attributes of the call, for filtering.

    Returns:
        The newly created function span.
    """
    return get_trace_provider().create_span(
        span_data=FunctionSpanData(
            name=name, input=input, output=output, metadata=metadata
        ),
        span_id=span_id,
        parent=parent,
        disabled=disabled,
    )


def generation_span(
    input: Sequence[Mapping[str, Any]] | None = None,
    output: Sequence[Mapping[str, Any]] | None = None,
    reasoning: str | None = None,
    model: str | None = None,
    model_config: Mapping[str, Any] | None = None,
    image_count: int | None = None,
    usage: dict[str, Any] | None = None,
    time_to_first_action_seconds: float | None = None,
    tools: Sequence[Mapping[str, Any]] | None = None,
    span_id: str | None = None,
    parent: Trace | Span[Any] | None = None,
    disabled: bool = False,
    content_mode: TraceContentMode | None = None,
    model_configuration_id: int | None = None,
) -> Span[GenerationSpanData]:
    """Create a new generation span. The span will not be started automatically, you should either
    do `with generation_span() ...` or call `span.start()` + `span.finish()` manually.

    This span captures the details of a model generation, including the
    input message sequence, any generated outputs, the model name and
    configuration, and usage data. If you only need to capture a model
    response identifier, use `response_span()` instead.

    Args:
        input: The sequence of input messages sent to the model.
        output: The sequence of output messages received from the model.
        reasoning: The reasoning/thinking content from reasoning models (e.g., Claude extended thinking).
        model: The model identifier used for the generation.
        model_config: The model configuration (hyperparameters) used.
        image_count: Number of images produced by an image generation call.
        usage: A dictionary of usage information (input tokens, output tokens, etc.).
        time_to_first_action_seconds: Time elapsed before the first model action is observed.
        tools: The full tool schemas (name, description, parameters) offered to the model on this call.
        span_id: The ID of the span. Optional. If not provided, we will generate an ID. We
            recommend using `util.gen_span_id()` to generate a span ID, to guarantee that IDs are
            correctly formatted.
        parent: The parent span or trace. If not provided, we will automatically use the current
            trace/span as the parent.
        disabled: If True, we will return a Span but the Span will not be recorded.
        model_configuration_id: The saved model configuration the call ran, when known.

    Returns:
        The newly created generation span.
    """
    return get_trace_provider().create_span(
        span_data=GenerationSpanData(
            input=input,
            output=output,
            reasoning=reasoning,
            model=model,
            model_config=model_config,
            image_count=image_count,
            usage=usage,
            time_to_first_action_seconds=time_to_first_action_seconds,
            tools=tools,
            model_configuration_id=model_configuration_id,
        ),
        span_id=span_id,
        parent=parent,
        content_mode=content_mode,
        disabled=disabled,
    )
