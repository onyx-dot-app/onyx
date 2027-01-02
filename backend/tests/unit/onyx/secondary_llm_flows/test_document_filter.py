from unittest.mock import MagicMock, patch

import pytest

from onyx.configs.chat_configs import SECONDARY_LLM_FLOW_TIMEOUT_S
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import (
    ContextExpansionType,
    InferenceChunk,
    InferenceSection,
)
from onyx.llm.exceptions import LLMTimeoutError
from onyx.llm.interfaces import LLM
from onyx.llm.models import AssistantMessage, GenerationOptions, TextContent
from onyx.secondary_llm_flows.document_filter import (
    classify_section_relevance,
    select_sections_for_expansion,
    uses_another_model,
)


def _make_section(index: int = 1) -> InferenceSection:
    chunk = InferenceChunk(
        document_id=f"doc-{index}",
        chunk_id=0,
        content=f"section {index}",
        source_type=DocumentSource.MOCK_CONNECTOR,
        semantic_identifier=f"sem-doc-{index}",
        title=f"doc-{index}",
        boost=1,
        score=0.5,
        hidden=False,
        metadata={},
        match_highlights=[],
        doc_summary="",
        chunk_context="",
        updated_at=None,
        image_file_id=None,
        source_links={},
        section_continuation=False,
        blurb="blurb",
        file_id=None,
    )
    return InferenceSection(
        center_chunk=chunk, chunks=[chunk], combined_content=chunk.content
    )


def _make_llm(invoke: MagicMock) -> LLM:
    llm = MagicMock(spec=LLM)
    llm.invoke = invoke
    return llm


def test_classify_section_relevance_timeout_falls_back() -> None:
    """A timed-out classification call must degrade to the safe default instead
    of propagating, so a stalled provider can't hang the worker."""
    invoke = MagicMock(side_effect=LLMTimeoutError("timed out"))
    llm = _make_llm(invoke)

    result = classify_section_relevance(
        document_title="Doc",
        section_text="body",
        user_query="q",
        llm=llm,
        # surrounding text present so the no-context post-adjustment is not applied
        section_above_text="above",
        section_below_text="below",
    )

    assert result == ContextExpansionType.MAIN_SECTION_ONLY
    # the bound that makes the call fail fast must actually be passed through
    assert (
        invoke.call_args.kwargs["context"].total_timeout_s
        == SECONDARY_LLM_FLOW_TIMEOUT_S
    )


def test_classify_section_relevance_passes_timeout_on_success() -> None:
    response = AssistantMessage(content=[TextContent(text="3")])
    invoke = MagicMock(return_value=response)
    llm = _make_llm(invoke)

    result = classify_section_relevance(
        document_title="Doc",
        section_text="body",
        user_query="q",
        llm=llm,
        section_above_text="above",
        section_below_text="below",
    )

    assert result == ContextExpansionType.FULL_DOCUMENT
    assert (
        invoke.call_args.kwargs["context"].total_timeout_s
        == SECONDARY_LLM_FLOW_TIMEOUT_S
    )


def test_select_sections_for_expansion_timeout_falls_back() -> None:
    """A timed-out selection call must degrade to returning the input sections
    (capped) instead of propagating and hanging the worker."""
    sections = [_make_section()]
    invoke = MagicMock(side_effect=LLMTimeoutError("timed out"))
    llm = _make_llm(invoke)

    selected, doc_ids = select_sections_for_expansion(
        sections=sections, user_query="q", llm=llm, max_sections=10
    )

    assert selected == sections
    assert doc_ids is None
    assert (
        invoke.call_args.kwargs["context"].total_timeout_s
        == SECONDARY_LLM_FLOW_TIMEOUT_S
    )


def test_select_sections_for_expansion_passes_timeout_on_success() -> None:
    sections = [_make_section()]
    response = AssistantMessage(content=[TextContent(text="[0]")])
    invoke = MagicMock(return_value=response)
    llm = _make_llm(invoke)

    selected, _doc_ids = select_sections_for_expansion(
        sections=sections, user_query="q", llm=llm, max_sections=10
    )

    assert selected == sections
    assert (
        invoke.call_args.kwargs["context"].total_timeout_s
        == SECONDARY_LLM_FLOW_TIMEOUT_S
    )


def _answer(text: str) -> AssistantMessage:
    return AssistantMessage(content=[TextContent(text=text)])


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("429, 529 or 404"),
        LLMTimeoutError("timed out"),
        _answer(""),
        _answer("I cannot help with this request."),
        _answer("[99]"),
    ],
)
def test_a_failed_selection_is_tried_once_with_the_retry_llm(
    failure: Exception | AssistantMessage,
) -> None:
    sections = [_make_section(index) for index in range(3)]
    first = MagicMock(side_effect=[failure])
    second = MagicMock(return_value=_answer("[2]"))
    primary_llm = _make_llm(second)

    with patch("onyx.secondary_llm_flows.document_filter.SearchPromptBudget") as budget:
        budget.return_value.fitting_prefix.side_effect = lambda end, build: (
            end,
            build(end),
        )
        budget.return_value.options = GenerationOptions()
        selected, _ = select_sections_for_expansion(
            sections=sections,
            user_query="q",
            llm=_make_llm(first),
            retry_llm=lambda: primary_llm,
        )

    assert selected == [sections[2]]
    # The sections must fit the context window of the second model too.
    budget.assert_called_once_with(primary_llm)
    first.assert_called_once()
    second.assert_called_once()
    # Both calls read the same prompt and together keep to the time of one call.
    assert first.call_args.args[0].messages[0].text == (
        second.call_args.args[0].messages[0].text
    )
    timeouts = [
        call.call_args.kwargs["context"].total_timeout_s for call in (first, second)
    ]
    assert timeouts[0] == SECONDARY_LLM_FLOW_TIMEOUT_S / 2
    assert timeouts[1] <= SECONDARY_LLM_FLOW_TIMEOUT_S


def test_a_usable_selection_is_not_tried_again() -> None:
    sections = [_make_section(index) for index in range(3)]
    retry_llm = MagicMock()
    selected, _ = select_sections_for_expansion(
        sections=sections,
        user_query="q",
        llm=_make_llm(MagicMock(return_value=_answer("[1]"))),
        retry_llm=retry_llm,
    )
    assert selected == [sections[1]]
    retry_llm.assert_not_called()


@pytest.mark.parametrize("refused", [False, True])
def test_the_first_sections_are_selected_when_the_retry_fails_too(
    refused: bool,
) -> None:
    sections = [_make_section(index) for index in range(3)]
    second = MagicMock(side_effect=RuntimeError("down"))
    retry_llm = MagicMock(
        side_effect=RuntimeError("over budget") if refused else [_make_llm(second)]
    )
    with patch("onyx.secondary_llm_flows.document_filter.SearchPromptBudget") as budget:
        budget.return_value.fitting_prefix.side_effect = lambda end, build: (
            end,
            build(end),
        )
        budget.return_value.options = GenerationOptions()
        selected, _ = select_sections_for_expansion(
            sections=sections,
            user_query="q",
            llm=_make_llm(MagicMock(side_effect=RuntimeError("down"))),
            max_sections=2,
            retry_llm=retry_llm,
        )
    assert selected == sections[:2]
    retry_llm.assert_called_once_with()
    assert second.call_count == (0 if refused else 1)


@pytest.mark.parametrize(
    ("same_client", "model_id", "another"),
    [(True, 1, False), (False, 1, False), (False, 2, True)],
)
def test_two_clients_of_one_saved_model_are_the_same_model(
    same_client: bool, model_id: int, another: bool
) -> None:
    primary_llm, other = _make_llm(MagicMock()), _make_llm(MagicMock())
    primary_llm.config.model_configuration_id = 1
    other.config.model_configuration_id = model_id
    llm = primary_llm if same_client else other
    assert uses_another_model(llm, primary_llm) is another
