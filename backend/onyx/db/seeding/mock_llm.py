"""A text-only model for local demos. No provider, credentials or tool calls."""

import re
from collections.abc import Generator
from itertools import product
from time import monotonic

from onyx.db.seeding import chat_history_seeding
from onyx.llm.cancellation import check_cancelled
from onyx.llm.exceptions import LLMTimeoutError
from onyx.llm.interfaces import LLM, GenerationContext, LLMConfig
from onyx.llm.models import (
    AssistantMessage,
    GenerationDoneEvent,
    GenerationEvent,
    GenerationRequest,
    GenerationStartEvent,
    TextDeltaEvent,
    UserMessage,
    apply_generation_event,
)
from onyx.tracing.flows import LLMFlow
from onyx.tracing.llm_utils import llm_generation_span

_CHUNK_SIZE = 16
_MAX_CHARS = 4096


def _sample(request: GenerationRequest) -> str:
    prompt = next(
        (
            message.text
            for message in reversed(request.messages)
            if isinstance(message, UserMessage)
        ),
        "",
    )
    words = set(re.findall(r"\w+", prompt.casefold()))
    if "table" in words:
        return (
            "## Release readiness\n\n"
            "| Area | Owner | Open issues |\n"
            "| --- | --- | ---: |\n"
            "| Web | Sam | 0 |\n"
            "| Mobile | Fran | 2 |\n"
            "| API | Jay | 1 |"
        )
    if "code" in words:
        return (
            "Count the open issues in each release.\n\n"
            "```python\n"
            "def open_issues(reports):\n"
            '    return sum(report["open"] for report in reports)\n'
            "```"
        )
    if "list" in words:
        return "## Release checklist\n\n" + "\n".join(
            f"{index}. Verify **{feature}** on {platform}."
            for index, (feature, platform) in enumerate(
                product(
                    ("sign-in", "search", "chat history", "file uploads", "sharing"),
                    ("iOS", "Android", "Windows", "macOS", "Linux"),
                ),
                1,
            )
        )
    if "markdown" in words:
        return (
            "## Release notes\n\n"
            "**Ready for review** · build `1.4.0`\n\n"
            "- Added *offline search*\n- Fixed duplicate results\n\n"
            "> Review the mobile changes before shipping."
        )
    return (
        "This is a local mock response. Ask for a **table**, **code**, a long "
        "**list**, or **Markdown** to try different chat layouts."
    )


class DemoLLM(LLM):
    def __init__(self, answer: str | None = None) -> None:
        if not chat_history_seeding.LOCAL_SEEDING:
            raise ValueError("Demo responses require a local development database.")
        if answer is not None and (len(answer) > _MAX_CHARS or not answer.strip()):
            raise ValueError("Invalid demo response length.")
        self._answer = answer

    @property
    def config(self) -> LLMConfig:
        return LLMConfig(
            model_provider="mock",
            model_name="local-demo",
            temperature=0,
            max_input_tokens=32768,
            supports_images=False,
        )

    def redact_error(self, text: str) -> str:
        return text

    def invoke(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> AssistantMessage:
        message = AssistantMessage()
        for event in self.stream(request, context):
            apply_generation_event(message, event)
        return message

    def stream(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> Generator[GenerationEvent, None, None]:
        if request.options.structured_response_format is not None:
            raise ValueError("Demo responses support text only.")
        start = monotonic()

        def check() -> None:
            check_cancelled()
            if context and context.cancellation:
                context.cancellation.check()
            if (
                context
                and context.total_timeout_s
                and monotonic() - start >= context.total_timeout_s
            ):
                raise LLMTimeoutError("Demo response deadline exceeded.")

        context = context or GenerationContext()
        with llm_generation_span(
            self,
            context.flow or LLMFlow.CHAT_RESPONSE,
            content_mode=context.content_mode,
        ):
            check()
            yield GenerationStartEvent()
            answer = self._answer or _sample(request)
            for offset in range(0, len(answer), _CHUNK_SIZE):
                check()
                yield TextDeltaEvent(
                    content_index=0, text=answer[offset : offset + _CHUNK_SIZE]
                )
            check()
            yield GenerationDoneEvent(stop_reason="stop")
