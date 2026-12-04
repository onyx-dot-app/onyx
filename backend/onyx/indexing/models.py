import contextlib
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from datetime import datetime
from typing import TYPE_CHECKING, Optional, Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from onyx.access.models import DocumentAccess
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import Document, IndexAttemptMetadata
from onyx.db.enums import SwitchoverType, VectorQuantization
from onyx.utils.logger import setup_logger
from onyx.utils.pydantic_util import shallow_model_dump
from shared_configs.enums import EmbeddingProvider
from shared_configs.model_server_models import Embedding

if TYPE_CHECKING:
    from onyx.indexing.indexing_pipeline import DocumentBatchPrepareContext
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from onyx.db.models import SearchSettings


logger = setup_logger()


class ChunkEmbedding(BaseModel):
    full_embedding: Embedding
    mini_chunk_embeddings: list[Embedding]


class BaseChunk(BaseModel):
    chunk_id: int
    # The first sentence(s) of the first Section of the chunk
    blurb: str
    content: str
    # Holds the link and the offsets into the raw Chunk text
    source_links: dict[int, str] | None
    image_file_id: str | None
    # True if this Chunk's start is not at the start of a Section
    # TODO(andrei): This is deprecated as of the OpenSearch migration. Remove.
    # Do not use.
    section_continuation: bool


class DocAwareChunk(BaseChunk):
    # During indexing flow, we have access to a complete "Document"
    # During inference we only have access to the document id and do not reconstruct the Document
    source_document: Document

    # This could be an empty string if the title is too long and taking up too much of the chunk
    # This does not mean necessarily that the document does not have a title
    title_prefix: str

    # During indexing we also (optionally) build a metadata string from the metadata dict
    # This is also indexed so that we can strip it out after indexing, this way it supports
    # multiple iterations of metadata representation for backwards compatibility
    metadata_suffix_semantic: str
    metadata_suffix_keyword: str

    # This is the number of tokens reserved for contextual RAG
    # in the chunk. doc_summary and chunk_context conbined should
    # contain at most this many tokens.
    contextual_rag_reserved_tokens: int
    # This is the summary for the document generated for contextual RAG
    doc_summary: str
    # This is the context for this chunk generated for contextual RAG
    chunk_context: str

    mini_chunk_texts: list[str] | None

    large_chunk_id: int | None

    large_chunk_reference_ids: list[int] = Field(default_factory=list)

    def to_short_descriptor(self) -> str:
        """Used when logging the identity of a chunk"""
        return f"{self.source_document.to_short_descriptor()} Chunk ID: {self.chunk_id}"

    def get_link(self) -> str | None:
        return (
            self.source_document.sections[0].link
            if self.source_document.sections
            else None
        )


class IndexChunk(DocAwareChunk):
    embeddings: ChunkEmbedding


# TODO(rkuo): currently, this extra metadata sent during indexing is just for speed,
# but full consistency happens on background sync
class DocMetadataAwareIndexChunk(IndexChunk):
    """An `IndexChunk` that contains all necessary metadata to be indexed. This includes
    the following:

    access: holds all information about which users should have access to the
            source document for this chunk.
    document_sets: all document sets the source document for this chunk is a part
                   of. This is used for filtering / personas.
    boost: influences the ranking of this chunk at query time. Positive -> ranked higher,
           negative -> ranked lower. Not included in aggregated boost calculation
           for legacy reasons.
    aggregated_chunk_boost_factor: represents the aggregated chunk-level boost (currently: information content)
    """

    tenant_id: str
    access: "DocumentAccess"
    document_sets: set[str]
    user_project: list[int]
    personas: list[int]
    boost: int
    aggregated_chunk_boost_factor: float
    source_types: tuple[DocumentSource, ...] = ()
    # Full ancestor path from root hierarchy node to document's parent.
    # Stored as an integer array in OpenSearch for hierarchy-based filtering.
    # Empty list means no hierarchy info (document excluded from hierarchy searches).
    ancestor_hierarchy_node_ids: list[int]
    # IDs of the cc-pairs the source document belongs to. Empty for chunks with
    # no cc-pair (user files).
    cc_pair_ids: list[int] = []

    @classmethod
    def from_index_chunk(
        cls,
        index_chunk: IndexChunk,
        access: "DocumentAccess",
        document_sets: set[str],
        user_project: list[int],
        personas: list[int],
        boost: int,
        aggregated_chunk_boost_factor: float,
        tenant_id: str,
        ancestor_hierarchy_node_ids: list[int] | None = None,
        source_types: tuple[DocumentSource, ...] | None = None,
        cc_pair_ids: list[int] | None = None,
    ) -> "DocMetadataAwareIndexChunk":
        return cls.model_construct(
            **shallow_model_dump(index_chunk),
            access=access,
            document_sets=document_sets,
            user_project=user_project,
            personas=personas,
            boost=boost,
            aggregated_chunk_boost_factor=aggregated_chunk_boost_factor,
            tenant_id=tenant_id,
            ancestor_hierarchy_node_ids=ancestor_hierarchy_node_ids or [],
            source_types=source_types or (index_chunk.source_document.source,),
            cc_pair_ids=cc_pair_ids or [],
        )


class EmbeddingModelDetail(BaseModel):
    id: int | None = None
    model_name: str
    normalize: bool
    query_prefix: str | None = ""
    passage_prefix: str | None = ""
    api_url: str | None = None
    provider_type: EmbeddingProvider | None = None
    api_key: str | None = None

    # This disables the "model_" protected namespace for pydantic
    model_config = {"protected_namespaces": ()}

    @classmethod
    def from_db_model(
        cls,
        search_settings: "SearchSettings",
    ) -> "EmbeddingModelDetail":
        api_key = None
        if (
            search_settings.cloud_provider is not None
            and search_settings.cloud_provider.api_key is not None
        ):
            api_key = search_settings.cloud_provider.api_key.get_value(apply_mask=True)

        return cls(
            id=search_settings.id,
            model_name=search_settings.model_name,
            normalize=search_settings.normalize,
            query_prefix=search_settings.query_prefix,
            passage_prefix=search_settings.passage_prefix,
            provider_type=search_settings.provider_type,
            api_key=api_key,
            api_url=search_settings.api_url,
        )


# Additional info needed for indexing time
class IndexingSetting(EmbeddingModelDetail):
    model_dim: int
    index_name: str | None
    multipass_indexing: bool
    reduced_dimension: int | None = None
    vector_quantization: VectorQuantization = VectorQuantization.NONE

    switchover_type: SwitchoverType = SwitchoverType.REINDEX
    enable_contextual_rag: bool
    contextual_rag_model_configuration_id: int | None = None
    # Deprecated: accepted for backward compat but silently ignored on write.
    # Callers must send contextual_rag_model_configuration_id instead;
    # these fields are no longer resolved or persisted.
    contextual_rag_llm_name: str | None = None
    contextual_rag_llm_provider: str | None = None

    # This disables the "model_" protected namespace for pydantic
    model_config = {"protected_namespaces": ()}

    @property
    def final_embedding_dim(self) -> int:
        if self.reduced_dimension:
            return self.reduced_dimension
        return self.model_dim

    @classmethod
    def from_db_model(cls, search_settings: "SearchSettings") -> "IndexingSetting":
        return cls(
            model_name=search_settings.model_name,
            model_dim=search_settings.model_dim,
            normalize=search_settings.normalize,
            query_prefix=search_settings.query_prefix,
            passage_prefix=search_settings.passage_prefix,
            provider_type=search_settings.provider_type,
            index_name=search_settings.index_name,
            multipass_indexing=search_settings.multipass_indexing,
            reduced_dimension=search_settings.reduced_dimension,
            vector_quantization=search_settings.vector_quantization,
            switchover_type=search_settings.switchover_type,
            enable_contextual_rag=search_settings.enable_contextual_rag,
            contextual_rag_model_configuration_id=search_settings.contextual_rag_model_configuration_id,
        )


class MultipassConfig(BaseModel):
    multipass_indexing: bool
    enable_large_chunks: bool


class UpdatableChunkData(BaseModel):
    chunk_id: int
    document_id: str
    boost_score: float


class ChunkEnrichmentContext(Protocol):
    """Returned by prepare_enrichment. Holds pre-computed metadata lookups
    and provides per-chunk enrichment."""

    doc_id_to_previous_chunk_cnt: dict[str, int]
    doc_id_to_new_chunk_cnt: dict[str, int]

    def enrich_chunk(
        self, chunk: IndexChunk, score: float
    ) -> DocMetadataAwareIndexChunk: ...


# Opens the database transaction of one step of a locked batch write.
BatchTransactionOpener = Callable[[], AbstractContextManager[Session]]


class IndexingBatchAdapter(Protocol):
    connector_id: int | None
    credential_id: int | None

    @property
    def index_attempt_metadata(self) -> IndexAttemptMetadata | None: ...

    def prepare(
        self,
        documents: list[Document],
        ignore_time_skip: bool,
        index_to_secondary: bool,
        force_update: bool = False,
        skip_document_row_writes: bool = False,
    ) -> Optional["DocumentBatchPrepareContext"]: ...

    @contextlib.contextmanager
    def lock_context(
        self, documents: list[Document]
    ) -> Generator[BatchTransactionOpener, None, None]:
        """Keep other writers of these documents out while the batch writes
        them, and yield the opener of each step's database transaction. The
        pipeline opens one for the reads before the document-index write and
        one for the writes after it, and calls after_index_write between
        them. An adapter may instead return the same session from each, in
        one transaction that spans the write."""

    def prepare_enrichment(
        self,
        context: "DocumentBatchPrepareContext",
        tenant_id: str,
        chunks: list[DocAwareChunk],
        db_session: Session,
    ) -> ChunkEnrichmentContext:
        """Prepare per-chunk enrichment data (access, document sets, boost, etc.).

        Precondition: ``chunks`` have already been through the embedding step
        (i.e. they are ``IndexChunk`` instances with populated embeddings,
        passed here as the base ``DocAwareChunk`` type).
        """
        ...

    def after_index_write(
        self,
        context: "DocumentBatchPrepareContext",  # noqa: ARG002
        enrichment: ChunkEnrichmentContext,  # noqa: ARG002
        index_to_secondary: bool,  # noqa: ARG002
        failed_document_ids: set[str],  # noqa: ARG002
    ) -> None:
        """Work outside Postgres (for example file-store writes) after the
        index write and before post_index."""
        return None

    def post_index(
        self,
        context: "DocumentBatchPrepareContext",
        updatable_chunk_data: list[UpdatableChunkData],
        filtered_documents: list[Document],
        enrichment: ChunkEnrichmentContext,
        db_session: Session,
        index_to_secondary: bool,
        failed_document_ids: set[str],
    ) -> None: ...


class ChatArtifactIndexInput(BaseModel):
    """What the indexing task of a published file reads when it picks the
    artifact up (db/chat.py:start_chat_artifact_indexing): its newest
    available version and its owner."""

    artifact_id: UUID
    # The artifact's latest change (publish or rename) and its pickups, when
    # it was picked up. Its row becomes INDEXED only if both are unchanged
    # when the write lands. The latest change is also the document's update
    # time.
    updated_at: datetime
    index_attempts: int
    created_at: datetime
    # The owner's current email, the document's only ACL entry.
    owner_email: str
    # The version's artifact_url, the document's link.
    link: str
    file_id: str
    file_name: str
    file_size: int
    title: str | None
