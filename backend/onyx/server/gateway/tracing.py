"""Traces for LLM gateway calls."""

from onyx.tracing.flows import LLMFlow
from onyx.tracing.framework.create import trace
from onyx.tracing.framework.traces import Trace


def llm_gateway_trace(flow: LLMFlow, model: str) -> Trace:
    """One trace per gateway call."""
    return trace("llm_gateway", metadata={"flow": flow.value, "model": model})
