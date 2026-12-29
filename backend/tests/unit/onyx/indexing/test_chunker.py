from typing import Any
from unittest.mock import Mock, patch

import pytest
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.normalizers import Lowercase
from tokenizers.pre_tokenizers import Whitespace

from onyx.configs.app_configs import USE_CHUNK_SUMMARY, USE_DOCUMENT_SUMMARY
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document, TextSection
from onyx.indexing.chunker import Chunker
from onyx.indexing.embedder import DefaultIndexingEmbedder
from onyx.indexing.indexing_pipeline import process_image_sections
from onyx.llm.utils import MAX_CONTEXT_TOKENS
from onyx.natural_language_processing.utils import HuggingFaceTokenizer
from shared_configs.configs import DOC_EMBEDDING_CONTEXT_SIZE
from tests.unit.onyx.indexing.conftest import MockHeartbeat


@pytest.mark.parametrize("enable_contextual_rag", [True, False])
def test_chunk_document(
    embedder: DefaultIndexingEmbedder, enable_contextual_rag: bool
) -> None:
    short_section_1 = "This is a short section."
    long_section = (
        "This is a long section that should be split into multiple chunks. " * 100
    )
    short_section_2 = "This is another short section."
    short_section_3 = "This is another short section again."
    short_section_4 = "Final short section."
    semantic_identifier = "Test Document"

    document = Document(
        id="test_doc",
        source=DocumentSource.WEB,
        semantic_identifier=semantic_identifier,
        metadata={"tags": ["tag1", "tag2"]},
        doc_updated_at=None,
        sections=[
            TextSection(text=short_section_1, link="link1"),
            TextSection(text=short_section_2, link="link2"),
            TextSection(text=long_section, link="link3"),
            TextSection(text=short_section_3, link="link4"),
            TextSection(text=short_section_4, link="link5"),
        ],
    )
    indexing_documents = process_image_sections([document])

    mock_llm_invoke_count = 0

    def mock_llm_invoke(
        self: Any,  # noqa: ARG001
        *args: Any,  # noqa: ARG001
        **kwargs: Any,  # noqa: ARG001
    ) -> Mock:
        nonlocal mock_llm_invoke_count
        mock_llm_invoke_count += 1
        m = Mock()
        m.content = f"Test{mock_llm_invoke_count}"
        return m

    mock_llm = Mock()
    mock_llm.invoke = mock_llm_invoke

    chunker = Chunker(
        tokenizer=embedder.embedding_model.tokenizer,
        enable_multipass=False,
        enable_contextual_rag=enable_contextual_rag,
    )
    chunks = chunker.chunk(indexing_documents)

    assert len(chunks) == 5
    assert short_section_1 in chunks[0].content
    assert short_section_3 in chunks[-1].content
    assert short_section_4 in chunks[-1].content
    assert "tag1" in chunks[0].metadata_suffix_keyword
    assert "tag2" in chunks[0].metadata_suffix_semantic

    rag_tokens = MAX_CONTEXT_TOKENS * (
        int(USE_DOCUMENT_SUMMARY) + int(USE_CHUNK_SUMMARY)
    )
    for chunk in chunks:
        assert chunk.contextual_rag_reserved_tokens == (
            rag_tokens if enable_contextual_rag else 0
        )


def test_chunker_heartbeat(
    embedder: DefaultIndexingEmbedder, mock_heartbeat: MockHeartbeat
) -> None:
    document = Document(
        id="test_doc",
        source=DocumentSource.WEB,
        semantic_identifier="Test Document",
        metadata={"tags": ["tag1", "tag2"]},
        doc_updated_at=None,
        sections=[
            TextSection(text="This is a short section.", link="link1"),
        ],
    )
    indexing_documents = process_image_sections([document])

    chunker = Chunker(
        tokenizer=embedder.embedding_model.tokenizer,
        enable_multipass=False,
        callback=mock_heartbeat,
        enable_contextual_rag=False,
    )

    chunks = chunker.chunk(indexing_documents)

    assert mock_heartbeat.call_count == 1
    assert len(chunks) > 0


def test_chunker_counts_whole_text_when_tokenizer_config_truncates() -> None:
    """Mirrors thenlper/gte-small, whose tokenizer.json truncates and pads every
    encode to 128 tokens."""
    words = "this sentence adds about ten tokens to the document the end".split()
    hub_tokenizer = Tokenizer(
        WordLevel(
            {"[UNK]": 0, "[PAD]": 1} | {w: i + 2 for i, w in enumerate(words)},
            unk_token="[UNK]",
        )
    )
    hub_tokenizer.normalizer = Lowercase()
    hub_tokenizer.pre_tokenizer = Whitespace()
    hub_tokenizer.enable_truncation(max_length=128)
    hub_tokenizer.enable_padding(length=128, pad_id=1, pad_token="[PAD]")
    with (
        patch(
            "onyx.natural_language_processing.utils.try_to_load_from_cache",
            return_value=None,
        ),
        patch.object(Tokenizer, "from_pretrained", return_value=hub_tokenizer),
    ):
        tokenizer = HuggingFaceTokenizer("thenlper/gte-small")

    long_text = "This sentence adds about ten tokens to the document. " * 400
    last_sentence = "The end."

    assert len(tokenizer.encode("sentence")) == 1
    assert len(tokenizer.encode(long_text)) == 4000

    document = Document(
        id="test_doc",
        source=DocumentSource.WEB,
        semantic_identifier="Test Document",
        metadata={},
        doc_updated_at=None,
        sections=[TextSection(text=long_text + last_sentence, link="link1")],
    )
    chunks = Chunker(
        tokenizer=tokenizer, enable_multipass=False, enable_contextual_rag=False
    ).chunk(process_image_sections([document]))

    assert len(chunks) > 3
    assert all(
        len(tokenizer.encode(chunk.content)) <= DOC_EMBEDDING_CONTEXT_SIZE
        for chunk in chunks
    )
    assert last_sentence in chunks[-1].content
