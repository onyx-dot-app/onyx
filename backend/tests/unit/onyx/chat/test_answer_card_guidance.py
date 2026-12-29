"""The answer card guidance reaches only root agents of turns from a client
that renders ```dil cards (the web app, the Chrome extension and the mobile
app), and every token estimate."""

from unittest.mock import MagicMock, patch

import pytest

from onyx.chat.agent import build_chat_agent
from onyx.chat.prompt_utils import build_chat_prompt, build_system_prompt
from onyx.llm.model_capabilities import ToolFamily
from onyx.prompts.chat_prompts import ANSWER_CARD_GUIDANCE, DEFAULT_SYSTEM_PROMPT
from onyx.server.query_and_chat.models import MessageOrigin

CARDS = ANSWER_CARD_GUIDANCE.strip()


@pytest.mark.parametrize(
    ("origin", "renders_rich_answers", "is_subagent", "renders"),
    [
        (MessageOrigin.WEBAPP, True, False, True),
        (MessageOrigin.CHROME_EXTENSION, True, False, True),
        (MessageOrigin.MOBILE, True, False, True),
        (MessageOrigin.UNSET, True, False, False),
        (MessageOrigin.WEBAPP, True, True, False),
        (MessageOrigin.WEBAPP, False, False, False),
    ],
)
def test_only_a_root_agent_of_a_card_client_gets_the_guidance(
    origin: MessageOrigin,
    renders_rich_answers: bool,
    is_subagent: bool,
    renders: bool,
) -> None:
    setup = MagicMock()
    setup.renders_rich_answers = renders_rich_answers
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

    assert chat_feature.call_args.kwargs["renders_cards"] is renders


def _system_prompt(
    renders_cards: bool = False, all_guidance_family: ToolFamily | None = None
) -> str:
    # get_company_context reads the KV store.
    with patch("onyx.chat.prompt_utils.get_company_context", return_value=None):
        return build_system_prompt(
            DEFAULT_SYSTEM_PROMPT,
            include_user_info=False,
            renders_cards=renders_cards,
            all_guidance_family=all_guidance_family,
        )


def test_the_system_prompt_has_the_guidance_verbatim_only_where_cards_render() -> None:
    web = _system_prompt(renders_cards=True)

    assert CARDS in web
    # Braces in the card syntax survive the prompt placeholders.
    assert "{@body const sales=[80000,95000].map(x=>x*rate/100)}" in web
    assert "# Interactive Answer Cards" not in _system_prompt(renders_cards=False)


def test_the_token_estimate_counts_the_guidance() -> None:
    assert CARDS in _system_prompt(all_guidance_family=ToolFamily.OPENAI)


def test_the_chat_prompt_passes_the_flag_to_the_system_prompt() -> None:
    with patch(
        "onyx.chat.prompt_utils.build_system_prompt", return_value="system"
    ) as build:
        build_chat_prompt(
            tools=[],
            persona=None,
            custom_prompt=None,
            base_prompt=DEFAULT_SYSTEM_PROMPT,
            files=MagicMock(use_as_search_filter=False, file_texts=[]),
            memory=None,
            memory_reader=None,
            inject_memories=False,
            reminders_enabled=False,
            results=[],
            previous_results=[],
            is_last_step=False,
            renders_cards=True,
        )

    assert build.call_args.kwargs["renders_cards"] is True
