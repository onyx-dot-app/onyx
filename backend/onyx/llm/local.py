"""Deterministic, in-process model responses for demos and runtime tests."""

from collections.abc import Callable, Generator, Iterator

from onyx.configs.chat_configs import LLM_INVOKE_TIMEOUT_S
from onyx.llm.cancellation import CancellationSignal, generation_scope, isolated_context
from onyx.llm.interfaces import LLM, GenerationContext
from onyx.llm.models import (
    AssistantMessage,
    GenerationDoneEvent,
    GenerationEvent,
    GenerationRequest,
    GenerationStartEvent,
    TextContent,
    TextDeltaEvent,
    ThinkingContent,
    ThinkingDeltaEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from onyx.tracing.flows import LLMFlow
from onyx.tracing.llm_utils import llm_generation_span


def message_events(
    message: AssistantMessage, *, chunk_size: int | None = None
) -> Iterator[GenerationEvent]:
    yield GenerationStartEvent()
    for index, block in enumerate(message.content):
        if isinstance(block, TextContent):
            if chunk_size and block.text:
                for offset in range(0, len(block.text), chunk_size):
                    yield TextDeltaEvent(
                        content_index=index,
                        text=block.text[offset : offset + chunk_size],
                    )
            else:
                yield TextDeltaEvent(content_index=index, text=block.text)
        elif isinstance(block, ThinkingContent):
            yield ThinkingDeltaEvent(
                content_index=index, text=block.text, blocks=block.blocks
            )
        else:
            yield ToolCallStartEvent(
                content_index=index, tool_call_id=block.id, tool_name=block.name
            )
            yield ToolCallEndEvent(
                content_index=index, tool_call=block.model_copy(deep=True)
            )
    yield GenerationDoneEvent(usage=message.usage, stop_reason=message.stop_reason)


class LocalLLM(LLM):
    """Subclasses supply model capabilities. The reply callback supplies content."""

    def __init__(
        self,
        reply: Callable[[GenerationRequest, CancellationSignal], AssistantMessage],
        *,
        chunk_size: int | None = None,
    ) -> None:
        self.reply = reply
        self._chunk_size = chunk_size

    def redact_error(self, text: str) -> str:
        return text

    def invoke(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> AssistantMessage:
        context = context or GenerationContext()
        if context.total_timeout_s is None:
            context = context.model_copy(
                update={"total_timeout_s": LLM_INVOKE_TIMEOUT_S}
            )
        with (
            generation_scope(context) as signal,
            llm_generation_span(
                self,
                context.flow or LLMFlow.UNTAGGED_INVOKE,
                content_mode=context.content_mode,
            ),
        ):
            message = self.reply(request, signal)
            signal.check()
            return message

    @isolated_context
    def stream(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> Generator[GenerationEvent, None, None]:
        context = context or GenerationContext()
        with (
            generation_scope(context) as signal,
            llm_generation_span(
                self,
                context.flow or LLMFlow.UNTAGGED_STREAM,
                content_mode=context.content_mode,
            ),
        ):
            message = self.reply(request, signal)
            for event in message_events(message, chunk_size=self._chunk_size):
                signal.check()
                yield event
