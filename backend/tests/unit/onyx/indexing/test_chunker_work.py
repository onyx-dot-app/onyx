"""The work of the chunker grows with the document size, not with its square."""

import re

import pytest
from chonkie import SentenceChunker
from chonkie.chunker import sentence as chonkie_sentence

from onyx.configs.constants import SECTION_SEPARATOR, DocumentSource
from onyx.connectors.models import Document, IndexingDocument, TextSection
from onyx.indexing.chunker import Chunker
from onyx.indexing.chunking.sentence_splitter import LinearSentenceChunker
from onyx.natural_language_processing.utils import BaseTokenizer
from onyx.utils.text_processing import shared_precompare_cleanup


class _WordTokenizer(BaseTokenizer):
    """Punctuation joins the line breaks after it, as in the OpenAI encodings."""

    counts_add_up_at_cuts = True

    def __init__(self) -> None:
        self.encoded: list[str] = []

    def encode(self, string: str) -> list[int]:
        self.encoded.append(string)
        return [0] * len(self.tokenize(string))

    def tokenize(self, string: str) -> list[str]:
        return re.findall(r"\w+|[^\w\s]+\n*|\n+", string)

    def decode(self, tokens: list[int]) -> str:
        raise NotImplementedError


def _document(texts: list[str]) -> IndexingDocument:
    document = Document(
        id="doc",
        source=DocumentSource.FILE,
        semantic_identifier="Doc",
        metadata={},
        sections=[],
    )
    sections = [TextSection(text=text, link=f"l{i}") for i, text in enumerate(texts)]
    return IndexingDocument(**document.model_dump(), processed_sections=sections)


def _count(text: str) -> int:
    return len(text.split())


@pytest.mark.parametrize("chunk_overlap", [0, 5])
def test_splitter_matches_chonkie(chunk_overlap: int) -> None:
    texts = [
        "",
        " \n ",
        "one line without a delimiter " * 40,
        "\n\n\n" * 20,
        *(
            "".join(f"{'word ' * (i * step % 23)}end {i}. " for i in range(300))
            for step in range(1, 12)
        ),
    ]
    for text in texts:
        for chunk_size in (6, 20, 21, 512):
            plain, linear = (
                splitter(
                    tokenizer_or_token_counter=_count,
                    chunk_size=chunk_size,
                    chunk_overlap=chunk_overlap,
                    return_type="texts",
                ).chunk(text)
                for splitter in (SentenceChunker, LinearSentenceChunker)
            )
            assert linear == plain


def test_splitter_does_not_rescan_the_remaining_sentences(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = 0
    find_merge_indices = vars(chonkie_sentence)["find_merge_indices"]

    def counted(token_counts: list[int], chunk_size: int, start: int) -> list[int]:
        nonlocal reads
        reads += len(token_counts)
        return find_merge_indices(token_counts, chunk_size, start)

    monkeypatch.setattr(chonkie_sentence, "find_merge_indices", counted)
    lines = 5000
    text = "\n".join(f"line {i} of the log file" for i in range(lines))

    chunks = Chunker(_WordTokenizer()).chunk([_document([text])])

    assert "".join(chunk.content for chunk in chunks) == text
    assert reads <= 2 * lines


def test_large_section_is_not_tokenized_whole() -> None:
    tokenizer = _WordTokenizer()
    text = "The report covers the network and the budget. " * 5000

    Chunker(tokenizer).chunk([_document([text])])

    assert max(map(len, tokenizer.encoded)) <= 4096


def test_small_sections_do_not_tokenize_the_accumulated_text_again() -> None:
    tokenizer = _WordTokenizer()
    texts = [f"Message {i} is short." for i in range(1000)]

    chunks = Chunker(tokenizer).chunk([_document(texts)])

    # One count for the section, one for the blurb, and the seams.
    assert sum(map(len, tokenizer.encoded)) < 4 * sum(map(len, texts))
    assert SECTION_SEPARATOR.join(chunk.content for chunk in chunks) == (
        SECTION_SEPARATOR.join(texts)
    )
    for chunk in chunks:
        parts = chunk.content.split(SECTION_SEPARATOR)
        assert list(chunk.source_links or {}) == [
            len(shared_precompare_cleanup("".join(parts[:i])))
            for i in range(len(parts))
        ]
