"""The diagram line of the default prompt reaches only turns whose client
renders Mermaid code blocks, and every token estimate."""

from unittest.mock import MagicMock, patch

import pytest

from onyx.chat.agent import build_chat_agent
from onyx.chat.prompt_utils import build_system_prompt
from onyx.llm.model_capabilities import ToolFamily
from onyx.prompts.chat_prompts import DEFAULT_SYSTEM_PROMPT, DIAGRAM_GUIDANCE
from onyx.prompts.prompt_utils import apply_prompt_placeholders
from onyx.server.query_and_chat.models import MessageOrigin

LINE = DIAGRAM_GUIDANCE.strip()


@pytest.mark.parametrize(
    ("origin", "is_subagent", "renders"),
    [
        (MessageOrigin.WEBAPP, False, True),
        (MessageOrigin.CHROME_EXTENSION, False, True),
        (MessageOrigin.WEBAPP, True, False),
        (MessageOrigin.SLACKBOT, False, False),
        (MessageOrigin.DISCORDBOT, False, False),
        (MessageOrigin.MOBILE, False, False),
        (MessageOrigin.DESKTOP, False, False),
        (MessageOrigin.WIDGET, False, False),
        (MessageOrigin.API, False, False),
        (MessageOrigin.UNKNOWN, False, False),
        (MessageOrigin.UNSET, False, False),
    ],
)
def test_only_a_root_agent_of_a_diagram_client_gets_the_line(
    origin: MessageOrigin, is_subagent: bool, renders: bool
) -> None:
    setup = MagicMock()
    setup.new_msg_req.origin = origin
    with patch("onyx.chat.agent.ChatFeature") as chat_feature:
        build_chat_agent(
            MagicMock(),
            None,
            None,
            setup=setup,
            llm=MagicMock(),
            tools=[],
            inject_memories=False,
            with_subagents=False,
            is_subagent=is_subagent,
        )

    assert chat_feature.call_args.kwargs["renders_diagrams"] is renders


def _system_prompt(
    renders_diagrams: bool = False, all_guidance_family: ToolFamily | None = None
) -> str:
    # get_company_context reads the KV store.
    with patch("onyx.chat.prompt_utils.get_company_context", return_value=None):
        return build_system_prompt(
            DEFAULT_SYSTEM_PROMPT,
            include_user_info=False,
            renders_diagrams=renders_diagrams,
            all_guidance_family=all_guidance_family,
        )


def test_the_default_prompt_has_the_line_only_where_diagrams_render() -> None:
    web = _system_prompt(renders_diagrams=True)
    other = _system_prompt(renders_diagrams=False)

    assert f"Use tables when the reader needs to compare values.\n{LINE}\n" in web
    assert LINE not in other
    assert "Use tables when the reader needs to compare values.\n\n" in other
    assert "{{DIAGRAM_GUIDANCE}}" not in web + other


def test_the_token_estimate_counts_the_line() -> None:
    assert LINE in _system_prompt(all_guidance_family=ToolFamily.OPENAI)


def test_a_custom_prompt_without_the_placeholder_is_unchanged() -> None:
    prompt, _ = apply_prompt_placeholders("Answer briefly.", renders_diagrams=True)

    assert prompt == "Answer briefly."
