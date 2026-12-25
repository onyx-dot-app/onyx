"""The chunker counts tokens in parts. A count that is off by one can move a chunk
border and change the index of a document, so check each supported tokenizer."""

import random
import re

import pytest
from chonkie import SentenceChunker

from onyx.configs.constants import SECTION_SEPARATOR, DocumentSource
from onyx.connectors.models import Document, IndexingDocument, TextSection
from onyx.indexing import chunker as chunker_module
from onyx.indexing.chunker import Chunker
from onyx.indexing.models import DocAwareChunk
from onyx.natural_language_processing.utils import (
    ADDITIVE_HF_TOKENIZERS,
    BaseTokenizer,
    HuggingFaceTokenizer,
    TiktokenTokenizer,
    count_joined_tokens,
    count_tokens,
    count_tokens_up_to,
)

_CUT = re.compile(r"(?<=\S)(?= )|(?<=\n)(?=[^\s/])")
_PIECES = (
    "a|The| word|  |'s|1|12345|.|...| -|/|//|https://x.y/z|#|* |```|_____|$|==|\\|\"|"
    "中文字|。|テキスト|한국어|हिन्दी|\u0958|é|e\u0301|\u0301|😀|👩\u200d👧|🇫🇷|ΑΣ|İ|ﬁ|²|"
    "\u0600|\u3000|\u00a0|\u2028|\x85|\ufeff|<\uff5cend\uff5c>|<|[MASK]|</s>"
).split("|") + ["\n", "\n\n", "\r\n", " \n", "\t", "<|endoftext|>", "x" * 120]


@pytest.fixture(
    scope="module",
    params=["text-embedding-3-small", "gpt-4o", *sorted(ADDITIVE_HF_TOKENIZERS)],
)
def tokenizer(request: pytest.FixtureRequest) -> BaseTokenizer:
    if "/" in request.param:
        return HuggingFaceTokenizer(request.param)
    return TiktokenTokenizer(request.param)


def _texts(rng: random.Random, count: int, max_pieces: int) -> list[str]:
    """One text in 20 has a surrogate, which turns the shortcuts off."""
    return [
        "".join(rng.choices(_PIECES, k=rng.randint(0, max_pieces)))
        + ("\ud800é" if rng.random() < 0.05 else "")
        for _ in range(count)
    ]


def test_counts_add_up_at_every_cut(tokenizer: BaseTokenizer) -> None:
    assert tokenizer.counts_add_up_at_cuts
    cuts = 0
    for text in _texts(random.Random(1), 1500, 25):
        if "\ud800" in text:
            continue
        total = len(tokenizer.encode(text))
        for match in _CUT.finditer(text):
            left, right = text[: match.start()], text[match.start() :]
            assert len(tokenizer.encode(left)) + len(tokenizer.encode(right)) == total
            cuts += 1
    assert cuts > 1000


def test_joined_and_limited_counts_are_exact(tokenizer: BaseTokenizer) -> None:
    rng = random.Random(2)
    texts = _texts(rng, 1000, 25)
    for head, tail in zip(texts, reversed(texts), strict=True):
        assert count_joined_tokens(
            head=head,
            head_tokens=len(tokenizer.encode(head)),
            separator=SECTION_SEPARATOR,
            tail=tail,
            tail_tokens=len(tokenizer.encode(tail)),
            tokenizer=tokenizer,
        ) == count_tokens(head + SECTION_SEPARATOR + tail, tokenizer)

    for text in [*_texts(rng, 40, 8000), " " * 20_000, "x" * 20_000, "中" * 20_000]:
        exact = len(tokenizer.encode(text))
        for limit in (0, 512, exact - 1, exact, exact + 1):
            count = count_tokens_up_to(text, tokenizer, limit)
            assert count == exact if exact <= limit else limit < count <= exact


@pytest.mark.parametrize("model_name", ["gpt-4o", "text-davinci-003"])
def test_long_run_does_not_overflow_the_openai_tokenizer(model_name: str) -> None:
    assert count_tokens_up_to(" " * 2_000_000, TiktokenTokenizer(model_name), 512) > 512


@pytest.mark.parametrize(
    "model_name", ["nomic-ai/nomic-embed-text-v1", "intfloat/multilingual-e5-small"]
)
def test_text_above_the_slice_size_keeps_its_huggingface_count(model_name: str) -> None:
    """The whole text has few tokens, but its slices can have many."""
    tokenizer = HuggingFaceTokenizer(model_name)
    for text in ("x" * 499_950 + "y" * 100, "中" * 600_000 + "\ud800"):
        exact = len(tokenizer.encode(text))
        assert count_tokens_up_to(text, tokenizer, max(exact, 512)) == exact


def test_chunks_match_the_plain_chunker(
    tokenizer: BaseTokenizer, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(3)
    documents = []
    for index in range(60):
        count, size = rng.choice([(1, 3000), (4, 400), (30, 60), (200, 6)])
        sections = [
            TextSection(text=text, link=f"l{i}")
            for i, text in enumerate(_texts(rng, count, size))
        ]
        document = Document(
            id=str(index),
            source=DocumentSource.FILE,
            semantic_identifier="Doc",
            metadata={},
            sections=[],
        )
        documents.append(
            IndexingDocument(**document.model_dump(), processed_sections=sections)
        )

    def chunk() -> list[DocAwareChunk]:
        return Chunker(
            tokenizer, enable_multipass=True, enable_large_chunks=True
        ).chunk(documents)

    chunks = chunk()
    monkeypatch.setattr(chunker_module, "LinearSentenceChunker", SentenceChunker)
    monkeypatch.setattr(tokenizer, "counts_add_up_at_cuts", False)
    plain_chunks = chunk()

    assert len(chunks) > 200
    for actual, expected in zip(chunks, plain_chunks, strict=True):
        assert actual == expected
