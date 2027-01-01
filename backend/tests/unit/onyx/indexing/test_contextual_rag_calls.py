import re
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document, TextSection
from onyx.indexing import contextual_rag_calls as calls_module
from onyx.indexing.contextual_rag_calls import (
    MAX_RATE_LIMIT_WAIT_S,
    MAX_SIDE_BY_SIDE_CALLS,
    ONE_BY_ONE_AFTER_RATE_LIMIT_S,
    ContextualRagCalls,
)
from onyx.indexing.indexing_pipeline import add_contextual_summaries
from onyx.indexing.models import DocAwareChunk
from onyx.llm.exceptions import LLMRateLimitError
from onyx.llm.interfaces import LLM
from onyx.llm.models import (
    AssistantMessage,
    TextContent,
    TextContentPart,
    UserMessage,
)
from onyx.llm.prompt_cache.processor import cached_user_message
from onyx.natural_language_processing.utils import BaseTokenizer
from onyx.tracing.flows import LLMFlow
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

BATCHES_AT_ONCE = 6
CALLS_PER_BATCH = MAX_SIDE_BY_SIDE_CALLS // BATCHES_AT_ONCE
SUMMARY = LLMFlow.CONTEXTUAL_RAG_DOC_SUMMARY
CONTEXT = LLMFlow.CONTEXTUAL_RAG_CHUNK_CONTEXT


class _CharTokenizer(BaseTokenizer):
    def encode(self, string: str) -> list[int]:
        return [ord(char) for char in string]

    def tokenize(self, string: str) -> list[str]:
        return list(string)

    def decode(self, tokens: list[int]) -> str:
        return "".join(chr(token) for token in tokens)


def _chunks(doc_id: str, count: int, reserved_tokens: int = 100) -> list[DocAwareChunk]:
    texts = [f"<{doc_id}-{index}>" for index in range(count)]
    document = Document(
        id=doc_id,
        source=DocumentSource.WEB,
        semantic_identifier=doc_id,
        metadata={},
        sections=[TextSection(text=" ".join(texts), link=None)],
    )
    return [
        DocAwareChunk(
            chunk_id=index,
            blurb="",
            content=text,
            source_links=None,
            image_file_id=None,
            section_continuation=False,
            source_document=document,
            title_prefix="",
            metadata_suffix_semantic="",
            metadata_suffix_keyword="",
            contextual_rag_reserved_tokens=reserved_tokens,
            doc_summary="",
            chunk_context="",
            mini_chunk_texts=None,
            large_chunk_id=None,
        )
        for index, text in enumerate(texts)
    ]


class _FakeLLM:
    """Answers each prompt with text made from it. ``on_call`` runs in each
    call and can block or raise."""

    def __init__(
        self,
        on_call: Callable[[LLMFlow], object] | None = None,
        max_input_tokens: int = 100_000,
    ) -> None:
        self.config = SimpleNamespace(
            max_input_tokens=max_input_tokens,
            model_name="m",
            model_provider="p",
            model_configuration_id=1,
        )
        self.flows: list[LLMFlow] = []
        self.peak = 0
        self._on_call = on_call
        self._running = 0
        self._lock = threading.Lock()

    def invoke(self, request: Any, context: Any) -> AssistantMessage:
        with self._lock:
            self.flows.append(context.flow)
            self._running += 1
            self.peak = max(self.peak, self._running)
        try:
            if self._on_call is not None:
                self._on_call(context.flow)
            # The last marker is the last chunk of the document for a summary,
            # and the chunk itself for a chunk context.
            marker = re.findall(r"<([\w-]+-\d+)>", str(request.messages[0].content))[-1]
            return AssistantMessage(
                content=[TextContent(text=f"{context.flow.value} {marker}")]
            )
        finally:
            with self._lock:
                self._running -= 1


def _enrich(chunks: list[DocAwareChunk], llm: _FakeLLM) -> list[DocAwareChunk]:
    return add_contextual_summaries(
        chunks=chunks,
        llm=cast(LLM, llm),
        tokenizer=_CharTokenizer(),
        chunk_token_limit=1024,
    )


@pytest.fixture(autouse=True)
def rag_calls() -> Iterator[ContextualRagCalls]:
    calls = ContextualRagCalls(BATCHES_AT_ONCE)
    with (
        patch(
            "onyx.indexing.indexing_pipeline.contextual_rag_calls",
            lambda _model_configuration_id: calls,
        ),
        patch(
            "onyx.llm.prompt_cache.processor.cached_user_message",
            lambda _config, prefix, suffix: UserMessage(content=prefix + suffix),
        ),
    ):
        yield calls


class _Clock:
    """Time that moves only when the code sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock() -> Iterator[_Clock]:
    fake = _Clock()
    with patch.object(calls_module, "time", fake):
        yield fake


def test_documents_of_a_batch_are_enriched_side_by_side() -> None:
    """The barriers open only when as many calls as one batch may send are
    running at the same time."""
    barriers = {
        flow: threading.Barrier(CALLS_PER_BATCH, timeout=10)
        for flow in (SUMMARY, CONTEXT)
    }
    llm = _FakeLLM(lambda flow: barriers[flow].wait())
    _enrich([c for i in range(CALLS_PER_BATCH) for c in _chunks(f"d{i}", 1)], llm)
    assert llm.peak == CALLS_PER_BATCH


def test_each_chunk_gets_its_own_answers_and_the_order_stays() -> None:
    chunks = [
        *_chunks("a", 2),
        *_chunks("no-space", 2, reserved_tokens=0),
        *_chunks("large", CALLS_PER_BATCH + 3),
        *_chunks("b", 3),
    ]
    before = list(chunks)
    llm = _FakeLLM()

    result = _enrich(chunks, llm)

    assert all(new is old for new, old in zip(result, before, strict=True))
    last_chunk = {"a": 1, "large": CALLS_PER_BATCH + 2, "b": 2}
    for chunk in result:
        doc_id = chunk.source_document.id
        if doc_id == "no-space":
            assert (chunk.doc_summary, chunk.chunk_context) == ("", "")
            continue
        assert chunk.doc_summary == f"{SUMMARY.value} {doc_id}-{last_chunk[doc_id]}"
        assert chunk.chunk_context == f"{CONTEXT.value} {doc_id}-{chunk.chunk_id}"
    assert llm.flows.count(SUMMARY) == 3
    assert llm.flows.count(CONTEXT) == len(chunks) - 2


def test_all_batches_of_a_worker_stay_under_the_limit() -> None:
    pause = threading.Event()
    llm = _FakeLLM(lambda _flow: pause.wait(0.002))
    batches = [
        [c for i in range(16) for c in _chunks(f"{batch}-{i}", 1 + i % 4)]
        for batch in range(BATCHES_AT_ONCE)
    ]
    with ThreadPoolExecutor(BATCHES_AT_ONCE) as pool:
        list(pool.map(lambda batch: _enrich(batch, llm), batches))
    assert CALLS_PER_BATCH < llm.peak <= MAX_SIDE_BY_SIDE_CALLS


def test_a_large_document_keeps_its_own_parallel_calls() -> None:
    count = CALLS_PER_BATCH * 3
    barrier = threading.Barrier(count, timeout=10)
    llm = _FakeLLM(lambda flow: flow == CONTEXT and barrier.wait())
    _enrich(_chunks("large", count), llm)
    assert llm.peak == count


def test_calls_run_with_the_tenant_of_the_batch() -> None:
    seen: set[str | None] = set()
    llm = _FakeLLM(lambda _flow: seen.add(CURRENT_TENANT_ID_CONTEXTVAR.get()))
    token = CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_of_batch")
    try:
        _enrich([c for i in range(4) for c in _chunks(f"d{i}", 2)], llm)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
    assert seen == {"tenant_of_batch"}


def test_a_failed_summary_stops_the_batch() -> None:
    def fail(_flow: LLMFlow) -> None:
        raise RuntimeError("call failed")

    llm = _FakeLLM(fail)
    with pytest.raises(RuntimeError, match="call failed"):
        _enrich([c for i in range(100) for c in _chunks(f"d{i}", 2)], llm)
    assert len(llm.flows) == CALLS_PER_BATCH
    assert CONTEXT not in llm.flows


def test_a_refused_call_is_sent_again_and_batches_slow_down(
    rag_calls: ContextualRagCalls, clock: _Clock
) -> None:
    assert rag_calls.calls_per_batch() == CALLS_PER_BATCH
    call = Mock(side_effect=[LLMRateLimitError(), LLMRateLimitError(), "text"])

    assert rag_calls.send(call) == "text"

    assert clock.sleeps == [2.0, 4.0]
    assert rag_calls.calls_per_batch() == 1
    clock.now += ONE_BY_ONE_AFTER_RATE_LIMIT_S
    assert rag_calls.calls_per_batch() == CALLS_PER_BATCH


def test_a_provider_that_refuses_every_call_is_waited_for_one_time(
    rag_calls: ContextualRagCalls, clock: _Clock
) -> None:
    refused = Mock(side_effect=LLMRateLimitError())
    with pytest.raises(LLMRateLimitError):
        rag_calls.send(refused)
    assert 60 < sum(clock.sleeps) <= MAX_RATE_LIMIT_WAIT_S

    # The retry of each document on its own does not wait again.
    clock.sleeps.clear()
    clock.now += MAX_RATE_LIMIT_WAIT_S
    with pytest.raises(LLMRateLimitError):
        rag_calls.send(refused)
    assert clock.sleeps == []

    # A refusal long after the last one waits again.
    clock.now += ONE_BY_ONE_AFTER_RATE_LIMIT_S
    rag_calls.send(Mock(side_effect=[LLMRateLimitError(), "text"]))
    assert clock.sleeps == [2.0]

    # So does the first refusal after a call that succeeds.
    clock.sleeps.clear()
    rag_calls.send(lambda: "text")
    rag_calls.send(Mock(side_effect=[LLMRateLimitError(), "text"]))
    assert clock.sleeps == [2.0]


def test_an_exhausted_quota_and_other_errors_are_not_sent_again(
    rag_calls: ContextualRagCalls, clock: _Clock
) -> None:
    quota = LLMRateLimitError("You exceeded your current quota")
    for error in (quota, RuntimeError("boom")):
        call = Mock(side_effect=error)
        with (
            patch.object(calls_module, "is_quota_error", lambda e: e is quota),
            pytest.raises(type(error)),
        ):
            rag_calls.send(call)
        call.assert_called_once_with()
    assert clock.sleeps == []


def test_summaries_go_one_by_one_after_a_rate_limit(
    rag_calls: ContextualRagCalls,
) -> None:
    """The first calls of the batch overlap. One is refused, so the summaries
    that start after it must not overlap."""
    first_wave = threading.Barrier(CALLS_PER_BATCH, timeout=10)
    lock = threading.Lock()
    started = 0
    late_running = 0
    late_peak = 0

    def on_call(flow: LLMFlow) -> None:
        nonlocal started, late_running, late_peak
        if flow != SUMMARY:
            return
        with lock:
            started += 1
            number = started
        if number <= CALLS_PER_BATCH:
            if first_wave.wait() == 0:
                raise LLMRateLimitError()
            # The others end after the refusal is recorded.
            while rag_calls.calls_per_batch() != 1:
                threading.Event().wait(0.001)
            return
        with lock:
            late_running += 1
            late_peak = max(late_peak, late_running)
        threading.Event().wait(0.005)
        with lock:
            late_running -= 1

    with patch.object(calls_module, "rate_limit_backoff_s", lambda *_: 0.0):
        _enrich(
            [c for i in range(CALLS_PER_BATCH * 3) for c in _chunks(f"d{i}", 1)],
            _FakeLLM(on_call),
        )
    assert late_peak == 1


def test_summaries_alone_need_no_space_for_a_chunk_prompt() -> None:
    chunks = _chunks("a", 2)
    with patch("onyx.indexing.indexing_pipeline.USE_CHUNK_SUMMARY", False):
        _enrich(chunks, _FakeLLM(max_input_tokens=1024))
    assert all(chunk.doc_summary and not chunk.chunk_context for chunk in chunks)


def test_each_model_has_its_own_rate_limit_state() -> None:
    calls_module.contextual_rag_calls.cache_clear()
    first = calls_module.contextual_rag_calls(1)
    assert calls_module.contextual_rag_calls(1) is first
    assert calls_module.contextual_rag_calls(2) is not first


@pytest.mark.parametrize(
    ("provider", "model", "marks"),
    [
        ("anthropic", "claude-haiku-5-5", True),
        ("bedrock", "us.anthropic.claude-haiku-4-5-20251001-v1:0", True),
        ("bedrock", "meta.llama3-1-70b-instruct-v1:0", False),
        ("vertex_ai", "claude-haiku-4-5@20251001", True),
        ("vertex_ai", "gemini-3-flash", False),
        ("openai", "gpt-6-luna", False),
        ("azure", "gpt-6-luna", False),
        ("litellm", "my-model", False),
    ],
)
@pytest.mark.parametrize("long_document", [False, True])
def test_the_summary_call_caches_the_document_for_the_chunk_calls(
    provider: str, model: str, marks: bool, long_document: bool
) -> None:
    """Every call of a document starts with the same marked block. A long
    document is not part of the chunk calls, so its summary call writes no entry."""
    prompts: list[tuple[LLMFlow, UserMessage]] = []
    llm = _FakeLLM()
    llm.config.__dict__.update(
        model_provider=provider,
        model_name=model,
        deployment_name=None,
        base_model=None,
        custom_config=None,
    )
    invoke = llm.invoke

    def record(request: Any, context: Any) -> AssistantMessage:
        prompts.append((context.flow, request.messages[0]))
        return invoke(request, context)

    chunks = _chunks("a", 3)
    document = " ".join(chunk.content for chunk in chunks)
    with (
        patch.object(llm, "invoke", record),
        patch(
            "onyx.llm.prompt_cache.processor.cached_user_message", cached_user_message
        ),
        patch(
            "onyx.indexing.indexing_pipeline.MAX_TOKENS_FOR_FULL_INCLUSION",
            len(document) - long_document,
        ),
    ):
        _enrich(chunks, llm)

    (_, summary), *contexts = prompts
    head = f"<document>\n{document}\n</document>\n"
    assert summary.text == (
        f"{head}Please give a short succinct summary of the entire document. "
        "Answer only with the succinct summary and nothing else."
    )
    info = chunks[0].doc_summary if long_document else document
    assert sorted(prompt.text for _, prompt in contexts) == [
        f"<document>\n{info}\n</document>\n"
        f"Here is the chunk we want to situate within the whole document<chunk>\n{text}\n"
        "</chunk>\nPlease give a short succinct context to situate this chunk within "
        "the overall document for the purposes of improving search retrieval of the "
        "chunk. Answer only with the succinct context and nothing else."
        for text in sorted(chunk.content for chunk in chunks)
    ]

    def first_block(text: str) -> TextContentPart:
        return TextContentPart(text=text, cache_control={"type": "ephemeral"})

    firsts = [
        prompt.content[0] if isinstance(prompt.content, list) else None
        for _, prompt in prompts
    ]
    if not marks:
        assert firsts == [None] * 4
    elif long_document:
        summary_head = first_block(f"<document>\n{info}\n</document>\n")
        assert firsts == [None, *[summary_head] * 3]
    else:
        assert firsts == [first_block(head)] * 4
