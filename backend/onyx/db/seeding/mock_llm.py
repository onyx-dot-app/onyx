"""A text-only model for local demos. No provider, credentials or tool calls."""

import re
from itertools import product

from onyx.chat.prompt_formatting import prompt_metadata
from onyx.db.seeding import environment
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import LLMConfig
from onyx.llm.local import LocalLLM
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    TextContent,
    UserMessage,
)
from onyx.prompts.constants import SYSTEM_REMINDER_TAG_CLOSE, SYSTEM_REMINDER_TAG_OPEN

_CHUNK_SIZE = 16
_MAX_CHARS = 4096


def _sample(request: GenerationRequest) -> str:
    prompt = ""
    for message in reversed(request.messages):
        if not isinstance(message, UserMessage) or prompt_metadata(message).is_reminder:
            continue
        # Prompt formatting replaces reminder metadata with a tagged user message.
        text = message.text
        if text.startswith(f"{SYSTEM_REMINDER_TAG_OPEN}\n") and text.endswith(
            f"\n{SYSTEM_REMINDER_TAG_CLOSE}"
        ):
            continue
        prompt = text
        break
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


class DemoLLM(LocalLLM):
    def __init__(self, answer: str | None = None) -> None:
        if not environment.LOCAL_SEEDING:
            raise ValueError("Demo responses require a local development database.")
        if answer is not None and (len(answer) > _MAX_CHARS or not answer.strip()):
            raise ValueError("Invalid demo response length.")

        def reply(
            request: GenerationRequest, _signal: CancellationSignal
        ) -> AssistantMessage:
            if request.tools or request.options.structured_response_format is not None:
                raise ValueError("Demo responses support text only.")
            return AssistantMessage(
                content=[TextContent(text=answer or _sample(request))],
                stop_reason="stop",
            )

        super().__init__(reply, chunk_size=_CHUNK_SIZE)

    @property
    def config(self) -> LLMConfig:
        return LLMConfig(
            model_provider="mock",
            model_name="local-demo",
            temperature=0,
            max_input_tokens=32768,
            supports_images=False,
            supports_tools=False,
        )
