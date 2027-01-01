"""The diagram line of the default prompt and the answer card guidance reach
only turns whose client renders them, and every token estimate."""

from unittest.mock import MagicMock, patch

import pytest

from onyx.chat.agent import build_chat_agent
from onyx.chat.models import PersonaPromptConfig
from onyx.chat.prompt_utils import build_chat_prompt, build_system_prompt
from onyx.llm.model_capabilities import ToolFamily
from onyx.prompts.chat_prompts import (
    DEFAULT_SYSTEM_PROMPT,
    DIAGRAM_GUIDANCE,
    answer_card_guidance,
)
from onyx.prompts.prompt_utils import apply_prompt_placeholders

LINE = DIAGRAM_GUIDANCE.strip()
CARDS = answer_card_guidance().strip()


@pytest.mark.parametrize(
    ("renders_rich_answers", "is_subagent", "renders"),
    [(True, False, True), (True, True, False), (False, False, False)],
)
def test_only_a_root_agent_of_a_rich_answer_turn_gets_the_line(
    renders_rich_answers: bool, is_subagent: bool, renders: bool
) -> None:
    setup = MagicMock()
    setup.renders_rich_answers = renders_rich_answers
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


def test_the_token_estimate_counts_both() -> None:
    prompt = _system_prompt(all_guidance_family=ToolFamily.OPENAI)
    assert LINE in prompt
    assert CARDS in prompt


def test_a_custom_prompt_without_the_placeholder_is_unchanged() -> None:
    prompt, _ = apply_prompt_placeholders("Answer briefly.", renders_diagrams=True)

    assert prompt == "Answer briefly."


def test_the_default_prompt_has_the_card_guidance_only_where_cards_render() -> None:
    web = _system_prompt(renders_diagrams=True)

    assert CARDS in web
    # Braces in the card syntax survive the prompt placeholders.
    assert "{@body const sales=[80000,95000].map(x=>x*rate/100)}" in web
    assert "# Interactive Answer Cards" not in _system_prompt(renders_diagrams=False)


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
            renders_diagrams=True,
        )

    assert build.call_args.kwargs["renders_diagrams"] is True


@pytest.mark.parametrize("renders_diagrams", [True, False])
@pytest.mark.parametrize(
    ("persona", "base_prompt", "custom_prompt", "own"),
    [
        (
            PersonaPromptConfig(
                system_prompt="Be a pirate.",
                task_prompt=None,
                datetime_aware=False,
                replace_base_system_prompt=True,
            ),
            DEFAULT_SYSTEM_PROMPT,
            None,
            "Be a pirate.",
        ),
        (None, "", "Project rules.", "Project rules."),
        (None, "", None, ""),
    ],
)
def test_a_prompt_that_replaces_the_default_gets_the_guidance_too(
    persona: PersonaPromptConfig | None,
    base_prompt: str,
    custom_prompt: str | None,
    own: str,
    renders_diagrams: bool,
) -> None:
    prompt = build_chat_prompt(
        tools=[],
        persona=persona,
        custom_prompt=custom_prompt,
        base_prompt=base_prompt,
        files=MagicMock(use_as_search_filter=False, file_texts=[]),
        memory=None,
        memory_reader=None,
        inject_memories=False,
        reminders_enabled=False,
        results=[],
        previous_results=[],
        is_last_step=False,
        renders_diagrams=renders_diagrams,
    ).system_prompt

    text = prompt.content if prompt else ""
    assert isinstance(text, str)
    assert text.startswith(own)
    assert text.count(CARDS) == int(renders_diagrams)
