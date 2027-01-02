"""Langfuse tracing processor using the native Langfuse SDK."""

from __future__ import annotations

import logging
import threading
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from typing import Any, Optional, Union

from langfuse import Langfuse, propagate_attributes
from langfuse._client.span import LangfuseObservationWrapper

from onyx.tracing.flows import IMAGE_FLOWS
from onyx.tracing.framework.processor_interface import TracingProcessor
from onyx.tracing.framework.span_data import (
    AgentSpanData,
    FunctionSpanData,
    GenerationSpanData,
    SpanData,
)
from onyx.tracing.framework.spans import Span
from onyx.tracing.framework.traces import Trace
from onyx.tracing.incognito import suppresses_external_traces

logger = logging.getLogger(__name__)


def _timestamp_from_maybe_iso(timestamp: Optional[str]) -> Optional[datetime]:
    """Convert ISO timestamp string to datetime."""
    if timestamp is None:
        return None
    try:
        return datetime.fromisoformat(timestamp)
    except ValueError:
        return None


class LangfuseTracingProcessor(TracingProcessor):
    """TracingProcessor that logs traces to Langfuse using the native SDK.

    Args:
        client: A Langfuse client instance. If None, uses get_client().
    """

    def __init__(self, client: Optional[Langfuse] = None) -> None:
        self._client: Optional[Langfuse] = client
        self._lock = threading.Lock()  # Protects all dict access
        self._spans: dict[str, LangfuseObservationWrapper] = {}
        self._trace_spans: dict[
            str, LangfuseObservationWrapper
        ] = {}  # Root spans for traces
        self._first_input: dict[str, Any] = {}
        self._last_output: dict[str, Any] = {}
        self._trace_metadata: dict[str, dict[str, Any]] = {}
        self._trace_attributes: dict[str, dict[str, Any]] = {}
        # Langfuse IDs for thread-safe parent linking via trace_context
        self._langfuse_trace_ids: dict[
            str, str
        ] = {}  # framework_trace_id -> langfuse_trace_id
        self._langfuse_span_ids: dict[
            str, str
        ] = {}  # framework_span_id -> langfuse_span.id
        # A span's Langfuse ID stays until its trace ends: a background agent's
        # spans start under the tool call that started it, which ends first.
        self._trace_span_ids: dict[str, set[str]] = {}
        self._suppressed_traces: set[str] = set()

    def _get_client(self) -> Langfuse:
        """Get or create Langfuse client."""
        if self._client is None:
            from langfuse import get_client

            self._client = get_client()
        return self._client

    @staticmethod
    def _build_trace_attributes(name: str, metadata: dict[str, Any]) -> dict[str, Any]:
        """Build the correlating attributes for a trace.

        Session and user are promoted out of metadata so they reach the dedicated
        Langfuse facets, not just the metadata blob.
        """
        session_id = metadata.get("chat_session_id")
        user_id = metadata.get("user_id")
        attributes: dict[str, Any] = {"trace_name": name}
        if session_id:
            attributes["session_id"] = str(session_id)
        if user_id:
            attributes["user_id"] = str(user_id)
        if metadata:
            attributes["metadata"] = metadata
        return attributes

    @staticmethod
    def _propagated(attributes: dict[str, Any] | None) -> AbstractContextManager[Any]:
        """Apply a trace's correlating attributes to the observation created inside.

        Re-applied per observation, not held open for the trace: Onyx links
        observations by explicit id across threads, so an enclosing context would
        not reach them.
        """
        if not attributes:
            return nullcontext()
        return propagate_attributes(**attributes)

    def _bound_and_mask(self, data: Any) -> Any:
        """Mask secrets in data and bound it to MASKING_LENGTH."""
        try:
            from onyx.tracing.masking import bound_trace_data

            return bound_trace_data(data)
        except Exception as e:
            logger.warning("Failed to mask data: %s", e)
            return data

    def _calculate_cost(self, data: GenerationSpanData) -> Optional[float]:
        """Calculate LLM cost for this generation span (USD for Langfuse)."""
        try:
            from onyx.llm.cost import compute_cost_cents

            usage = data.usage or {}
            input_tokens = int(
                usage.get("input_tokens") or usage.get("prompt_tokens") or 0
            )
            output_tokens = int(
                usage.get("output_tokens") or usage.get("completion_tokens") or 0
            )
            cache_read = int(usage.get("cache_read_input_tokens") or 0)
            cache_creation = int(usage.get("cache_creation_input_tokens") or 0)
            model_config = data.model_config or {}
            provider = model_config.get("model_provider")
            flow = model_config.get("flow")
            if not data.model or (
                not input_tokens and not output_tokens and flow not in IMAGE_FLOWS
            ):
                return None

            input_cents, output_cents = compute_cost_cents(
                model=data.model,
                served_model=data.routed_model,
                provider=provider,
                prompt_tokens=input_tokens,
                completion_tokens=output_tokens,
                cache_read_tokens=cache_read,
                cache_creation_tokens=cache_creation,
                flow=flow,
                image_count=data.image_count or 1,
            )
            cost_cents = input_cents + output_cents
            if cost_cents > 0:
                return cost_cents / 100.0
        except Exception as e:
            logger.debug("Failed to calculate cost: %s", e)
        return None

    def on_trace_start(self, trace: Trace) -> None:
        """Called when a trace is started."""
        if suppresses_external_traces():
            with self._lock:
                self._suppressed_traces.add(trace.trace_id)
            return
        try:
            client = self._get_client()
            trace_meta = trace.export() or {}
            metadata = trace_meta.get("metadata") or {}

            trace_attributes = self._build_trace_attributes(trace.name, metadata)

            # Create a root span which implicitly creates a Langfuse trace.
            # The span name becomes the trace name in Langfuse UI. A trace
            # that continues another joins its root's Langfuse trace.
            with self._propagated(trace_attributes):
                langfuse_span = client.start_observation(
                    name=trace.name,
                    trace_context={
                        "trace_id": Langfuse.create_trace_id(
                            seed=trace.root_trace_id or trace.trace_id
                        )
                    },
                )

            with self._lock:
                self._trace_attributes[trace.trace_id] = trace_attributes
                if metadata:
                    self._trace_metadata[trace.trace_id] = metadata
                self._trace_spans[trace.trace_id] = langfuse_span
                # Store Langfuse IDs for thread-safe parent linking
                self._langfuse_trace_ids[trace.trace_id] = langfuse_span.trace_id
                # Use trace_id as key for root span's ID (children with no parent_id will use this)
                self._langfuse_span_ids[trace.trace_id] = langfuse_span.id
        except Exception as e:
            logger.error("Error starting Langfuse trace: %s", e)

    def on_trace_end(self, trace: Trace) -> None:
        """Called when a trace is finished."""
        with self._lock:
            if trace.trace_id in self._suppressed_traces:
                self._suppressed_traces.discard(trace.trace_id)
                return
        try:
            with self._lock:
                langfuse_span = self._trace_spans.pop(trace.trace_id, None)
                self._trace_metadata.pop(trace.trace_id, None)
                self._trace_attributes.pop(trace.trace_id, None)
                self._langfuse_trace_ids.pop(trace.trace_id, None)  # Clean up trace ID
                self._langfuse_span_ids.pop(
                    trace.trace_id, None
                )  # Clean up root span ID
                for span_id in self._trace_span_ids.pop(trace.trace_id, set()):
                    self._langfuse_span_ids.pop(span_id, None)
                trace_first_input = self._first_input.pop(trace.trace_id, None)
                trace_last_output = self._last_output.pop(trace.trace_id, None)

            if langfuse_span:
                # Update the root span with input/output and end it
                langfuse_span.update(
                    input=self._bound_and_mask(trace_first_input),
                    output=self._bound_and_mask(trace_last_output),
                )
                langfuse_span.end()
        except Exception as e:
            logger.error("Error ending Langfuse trace: %s", e)

    def on_span_start(self, span: Span[SpanData]) -> None:
        """Called when a span is started.

        Uses trace_context parameter for thread-safe parent linking instead of
        calling methods on parent span objects. This is necessary because research
        agents run in parallel threads, and calling methods on span objects created
        in other threads can cause OpenTelemetry context issues.
        """
        with self._lock:
            if span.trace_id in self._suppressed_traces:
                return
        try:
            data = span.span_data
            # Declare as Any since different code paths return different observation types
            langfuse_span: Any = None

            # Get Langfuse IDs and metadata under lock for thread-safe access
            with self._lock:
                trace_metadata = self._trace_metadata.get(span.trace_id)
                trace_attributes = self._trace_attributes.get(span.trace_id)
                langfuse_trace_id = self._langfuse_trace_ids.get(span.trace_id)
                # Get parent's Langfuse span ID
                if span.parent_id is not None:
                    parent_langfuse_id = self._langfuse_span_ids.get(span.parent_id)
                else:
                    # Parent is the root trace span (use trace_id as key)
                    parent_langfuse_id = self._langfuse_span_ids.get(span.trace_id)

            # If no trace ID found, we can't create a properly linked span
            if langfuse_trace_id is None:
                logger.warning(
                    "No Langfuse trace ID found for span %s, creating orphan",
                    span.span_id,
                )
                # Fall back to creating an orphan span
                client = self._get_client()
                with self._propagated(trace_attributes):
                    langfuse_span = client.start_observation(
                        name=data.type if hasattr(data, "type") else "unknown",
                    )
                with self._lock:
                    self._spans[span.span_id] = langfuse_span
                    self._langfuse_span_ids[span.span_id] = langfuse_span.id
                return

            client = self._get_client()

            # Build trace_context for thread-safe parent linking
            # This uses immutable string IDs instead of mutable span objects
            # Type is Any to satisfy SDK's TraceContext type while passing a dict
            trace_context: Any = {"trace_id": langfuse_trace_id}
            if parent_langfuse_id:
                trace_context["parent_span_id"] = parent_langfuse_id

            # Create spans using trace_context (thread-safe ID-based approach)
            with self._propagated(trace_attributes):
                if isinstance(data, GenerationSpanData):
                    langfuse_span = client.start_observation(  # ty: ignore[no-matching-overload]
                        trace_context=trace_context,
                        name=self._get_generation_name(data),
                        as_type="generation",
                        metadata=trace_metadata,
                        model=data.model,
                        model_parameters=self._get_model_parameters(data),
                    )
                elif isinstance(data, FunctionSpanData):
                    langfuse_span = client.start_observation(
                        trace_context=trace_context,
                        name=data.name,
                        as_type="tool",
                        metadata=trace_metadata,
                    )
                elif isinstance(data, AgentSpanData):
                    langfuse_span = client.start_observation(
                        trace_context=trace_context,
                        name=data.name,
                        as_type="agent",
                        metadata={
                            **(trace_metadata or {}),
                            "tools": data.tools,
                            "handoffs": data.handoffs,
                            "output_type": data.output_type,
                        },
                    )
                else:
                    langfuse_span = client.start_observation(
                        trace_context=trace_context,
                        name=data.type if hasattr(data, "type") else "unknown",
                        as_type="span",
                        metadata=trace_metadata,
                    )

            with self._lock:
                self._spans[span.span_id] = langfuse_span
                # Store Langfuse span ID for future children to reference
                self._langfuse_span_ids[span.span_id] = langfuse_span.id
                # Only a live trace's end clears the kept ID.
                if span.trace_id in self._langfuse_trace_ids:
                    self._trace_span_ids.setdefault(span.trace_id, set()).add(
                        span.span_id
                    )
        except Exception as e:
            logger.error("Error starting Langfuse span: %s", e)

    def on_span_end(self, span: Span[SpanData]) -> None:
        """Called when a span is finished."""
        try:
            with self._lock:
                langfuse_span = self._spans.pop(span.span_id, None)
                if span.span_id not in self._trace_span_ids.get(span.trace_id, set()):
                    self._langfuse_span_ids.pop(span.span_id, None)

            if not langfuse_span:
                return

            data = span.span_data
            input_data: Optional[Any] = None
            output_data: Optional[Any] = None

            if isinstance(data, GenerationSpanData):
                input_data = data.input
                output_data = data.output
                usage = self._get_usage_details(data)
                cost = self._calculate_cost(data)

                update_kwargs: dict[str, Any] = {
                    "input": self._bound_and_mask(input_data),
                    "output": self._bound_and_mask(output_data),
                }
                if usage:
                    update_kwargs["usage_details"] = usage
                if cost is not None:
                    update_kwargs["cost_details"] = {"total": cost}
                generation_metadata: dict[str, Any] = {}
                if data.reasoning:
                    generation_metadata["reasoning"] = self._bound_and_mask(
                        data.reasoning
                    )
                if data.tools:
                    generation_metadata["tools"] = self._bound_and_mask(data.tools)
                if data.model_config is not None:
                    for key in [
                        "cacheable_prefix_msgs",
                        "cacheable_prefix_tokens",
                        "history_msgs",
                    ]:
                        if key in data.model_config:
                            generation_metadata[key] = data.model_config[key]
                if generation_metadata:
                    update_kwargs["metadata"] = generation_metadata
                if data.time_to_first_action_seconds is not None:
                    update_kwargs["completion_start_time"] = _timestamp_from_maybe_iso(
                        span.started_at
                    )

                langfuse_span.update(**update_kwargs)

            elif isinstance(data, FunctionSpanData):
                input_data = data.input
                output_data = data.output
                langfuse_span.update(
                    input=self._bound_and_mask(input_data),
                    output=self._bound_and_mask(output_data),
                    metadata=dict(data.metadata) if data.metadata else None,
                )

            elif isinstance(data, AgentSpanData):
                # Agent spans don't have direct input/output
                pass

            if span.error:
                langfuse_span.update(
                    level="ERROR",
                    status_message=self._bound_and_mask(
                        f"{span.error.get('message')}: {span.error.get('data')}"
                    ),
                )

            langfuse_span.end()

            # Store first input and last output per trace_id
            trace_id = span.trace_id
            with self._lock:
                if trace_id not in self._first_input and input_data is not None:
                    self._first_input[trace_id] = input_data

                if output_data is not None:
                    self._last_output[trace_id] = output_data

        except Exception as e:
            logger.error("Error ending Langfuse span: %s", e)

    def _get_generation_name(self, data: GenerationSpanData) -> str:
        """Get a descriptive name for a generation span."""
        if data.model:
            return f"Generation with {data.model}"
        return "Generation"

    def _get_model_parameters(
        self, data: GenerationSpanData
    ) -> Optional[dict[str, Union[str, int, bool, None]]]:
        """Extract model parameters from generation span data."""
        if not isinstance(data.model_config, dict):
            return None

        params: dict[str, Union[str, int, bool, None]] = {}
        for key in [
            "temperature",
            "max_tokens",
            "top_p",
            "frequency_penalty",
            "presence_penalty",
        ]:
            if key in data.model_config:
                params[key] = data.model_config[key]
        return params or None

    def _get_usage_details(self, data: GenerationSpanData) -> Optional[dict[str, int]]:
        """Extract usage details from generation span data."""
        usage = data.usage or {}
        details: dict[str, int] = {}

        prompt_tokens = usage.get("prompt_tokens") or usage.get("input_tokens")
        if prompt_tokens is not None:
            details["input"] = int(prompt_tokens)

        completion_tokens = usage.get("completion_tokens") or usage.get("output_tokens")
        if completion_tokens is not None:
            details["output"] = int(completion_tokens)

        if "total_tokens" in usage:
            details["total"] = int(usage["total_tokens"])
        elif details.get("input") and details.get("output"):
            details["total"] = details["input"] + details["output"]

        # Cache-related tokens
        if "cache_read_input_tokens" in usage:
            details["cache_read_input_tokens"] = int(usage["cache_read_input_tokens"])
        if "cache_creation_input_tokens" in usage:
            details["cache_creation_input_tokens"] = int(
                usage["cache_creation_input_tokens"]
            )

        return details or None

    def force_flush(self) -> None:
        """Forces an immediate flush of all queued spans/traces."""
        try:
            client = self._get_client()
            if client:
                client.flush()
        except Exception as e:
            logger.warning("Failed to flush Langfuse client: %s", e)

    def shutdown(self) -> None:
        """Called when the application stops."""
        try:
            self.force_flush()
            client = self._get_client()
            if client:
                client.shutdown()
        except Exception as e:
            logger.warning("Failed to shutdown Langfuse client: %s", e)
