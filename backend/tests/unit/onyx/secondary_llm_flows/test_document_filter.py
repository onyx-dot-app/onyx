import json
from unittest.mock import MagicMock

from onyx.configs.chat_configs import SECONDARY_LLM_FLOW_TIMEOUT_S
from onyx.configs.constants import DocumentSource
from onyx.context.search.models import (
    ContextExpansionType,
    InferenceChunk,
    InferenceSection,
)
from onyx.llm.exceptions import LLMTimeoutError
from onyx.llm.interfaces import LLM
from onyx.llm.models import AssistantMessage, TextContent
from onyx.secondary_llm_flows.document_filter import (
    classify_section_relevance,
    select_sections_for_expansion,
)


def _make_section(
    index: int = 1,
    content: str | None = None,
    metadata: dict[str, str] | None = None,
) -> InferenceSection:
    chunk = InferenceChunk(
        document_id=f"doc-{index}",
        chunk_id=0,
        content=content if content is not None else f"section {index}",
        source_type=DocumentSource.MOCK_CONNECTOR,
        semantic_identifier=f"sem-doc-{index}",
        title=f"doc-{index}",
        boost=1,
        score=0.5,
        hidden=False,
        metadata=metadata or {},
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


def test_select_sections_for_expansion_keeps_non_ascii_unescaped() -> None:
    """Non-Latin candidates must reach the selection prompt as plain text.

    json.dumps defaults to ensure_ascii=True, turning every non-ASCII
    character into a \\uXXXX escape. That inflates the prompt (and the
    SearchPromptBudget token count over it) by an order of magnitude for
    Arabic/Chinese/etc. text, so only a handful of retrieved sections fit
    the selection budget.
    """
    arabic = "قانون العمل والعمال في المملكة العربية السعودية"
    section = _make_section(content=arabic, metadata={"author": "中文作者"})
    invoke = MagicMock(
        return_value=AssistantMessage(content=[TextContent(text="[0]")])
    )
    llm = _make_llm(invoke)

    selected, _doc_ids = select_sections_for_expansion(
        sections=[section], user_query="q", llm=llm, max_sections=10
    )

    assert selected == [section]
    prompt = str(invoke.call_args.args[0].messages[0].content)
    assert arabic in prompt
    assert "中文作者" in prompt
    assert "\\u0642" not in prompt
    documents = json.loads(prompt.split("```", 2)[1])
    assert documents[0]["content"] == arabic
