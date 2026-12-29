import abc
from collections.abc import Iterable
from datetime import datetime
from enum import Enum
from typing import Self

from pydantic import BaseModel, Field, model_validator

from onyx.access.models import DocumentAccess
from onyx.configs.constants import PUBLIC_DOC_PAT, DocumentSource
from onyx.context.search.enums import QueryType
from onyx.context.search.models import IndexFilters, InferenceChunk
from onyx.document_index.opensearch.constants import DEFAULT_MAX_CHUNK_SIZE
from onyx.indexing.models import DocMetadataAwareIndexChunk
from shared_configs.model_server_models import Embedding

__all__ = [
    "DocumentIndex",
    "DocumentInsertionRecord",
    "DocumentSectionRequest",
    "IndexingMetadata",
    "MetadataUpdateRequest",
    "SchemaVerifiable",
    "Indexable",
    "Deletable",
    "Updatable",
    "IdRetrievalCapable",
    "HybridCapable",
    "RandomCapable",
    "ContentMatchCapable",
]


class TenantState(BaseModel):
    """
    Captures the tenant-related state for an instance of DocumentIndex.

    NOTE: Tenant ID must be set in multitenant mode.
    """

    model_config = {"frozen": True}

    tenant_id: str
    multitenant: bool

    def __str__(self) -> str:
        return (
            f"TenantState(tenant_id={self.tenant_id}, multitenant={self.multitenant})"
        )

    @model_validator(mode="after")
    def check_tenant_id_is_set_in_multitenant_mode(self) -> Self:
        if self.multitenant and not self.tenant_id:
            raise ValueError("Bug: Tenant ID must be set in multitenant mode.")
        return self


class KeywordTermCounts(BaseModel):
    """Terms the index analyzer produces for a query's keyword text."""

    total: int
    distinct: int


class ContentMatchDateField(str, Enum):
    """The document date that orders a content listing."""

    UPDATED = "updated"
    CREATED = "created"


class ContentMatchRequest(BaseModel):
    """Documents with a chunk whose content contains any of the phrases.

    Content is the indexed chunk text, which also holds the title, the
    document summary and the metadata values, so a phrase found only in the
    title matches.
    """

    phrases: list[str]
    filters: IndexFilters
    # When set, only these documents can match. Unlike
    # `filters.attached_document_ids`, which widens the knowledge scope, this
    # narrows the result.
    document_ids: list[str] | None = None
    # A strict window on the updated date: undated documents never match.
    # `filters.updated_at_range` instead follows search's looser rules
    # (FILTER_SEMANTICS.md). Index dates are whole seconds, so both bounds
    # also admit documents in their boundary second; check exact bounds in
    # Postgres.
    updated_after: datetime | None = None
    updated_before: datetime | None = None
    # Documents of these sources match only through one of the cc-pairs in
    # `restricted_source_cc_pair_ids`, such as a source that censors records
    # at read time except under a public connector.
    restricted_sources: list[DocumentSource] = Field(default_factory=list)
    restricted_source_cc_pair_ids: list[int] = Field(default_factory=list)


class ContentMatchKey(BaseModel):
    """A matching document and its place in a content listing."""

    model_config = {"frozen": True}

    document_id: str
    date: datetime | None


class ContentMatchCount(BaseModel):
    count: int
    # False when counting stopped at its limit: `count` is then a lower bound.
    is_complete: bool


class DocumentInsertionRecord(BaseModel):
    """
    Result of indexing a document.
    """

    model_config = {"frozen": True}

    document_id: str
    already_existed: bool


class DocumentSectionRequest(BaseModel):
    """Request for a document section or whole document.

    If no min_chunk_ind is provided it should start at the beginning of the
    document.
    If no max_chunk_ind is provided it should go to the end of the document.
    """

    model_config = {"frozen": True}

    document_id: str
    min_chunk_ind: int | None = None
    max_chunk_ind: int | None = None
    max_chunk_size: int = DEFAULT_MAX_CHUNK_SIZE

    @model_validator(mode="after")
    def check_chunk_index_range_is_valid(self) -> Self:
        if (
            self.min_chunk_ind is not None
            and self.max_chunk_ind is not None
            and self.min_chunk_ind > self.max_chunk_ind
        ):
            raise ValueError(
                "Bug: Min chunk index must be less than or equal to max chunk index."
            )
        return self


class IndexingMetadata(BaseModel):
    """
    Information about chunk counts for efficient cleaning / updating of document
    chunks.

    A common pattern to ensure that no chunks are left over is to delete all of
    the chunks for a document and then re-index the document. This information
    allows us to only delete the extra "tail" chunks when the document has
    gotten shorter.
    """

    class ChunkCounts(BaseModel):
        model_config = {"frozen": True}

        old_chunk_cnt: int
        new_chunk_cnt: int

    model_config = {"frozen": True}

    doc_id_to_chunk_cnt_diff: dict[str, ChunkCounts]


class MetadataUpdateRequest(BaseModel):
    """
    Updates to the documents that can happen without there being an update to
    the contents of the document.
    """

    model_config = {"frozen": True}

    document_ids: list[str]
    # Passed in to help with potential optimizations of the implementation. The
    # keys should be redundant with document_ids.
    # NOTE: Generally the chunk count should always be known, however for
    # documents still using the legacy chunk ID system it may not be. Any chunk
    # count value < 0 should represent an unknown chunk count.
    doc_id_to_chunk_cnt: dict[str, int]
    access: DocumentAccess | None = None
    # An empty set clears the field.
    cc_pair_ids: set[int] | None = None
    document_sets: set[str] | None = None
    boost: float | None = None
    hidden: bool | None = None
    secondary_index_updated: bool | None = None
    project_ids: set[int] | None = None
    persona_ids: set[int] | None = None
    source_types: tuple[DocumentSource, ...] | None = None
    # Source creation time. Patched onto existing chunks without re-embedding when
    # a connector supplies a creation time for an already-indexed document.
    # TODO: Can be removed after some time - used for backfill sync
    created_at: datetime | None = None


class SecondaryIndexDocumentMissingError(Exception):
    """A metadata update applied to the primary index but the doc isn't in the
    secondary (FUTURE) index yet (e.g. mid reindex port). Carries the doc ids so
    the caller can defer the secondary sync instead of failing."""

    def __init__(self, document_ids: list[str]) -> None:
        self.document_ids = document_ids
        super().__init__(
            f"{len(document_ids)} document(s) missing from the secondary index."
        )


class DocumentUpdateFailedError(Exception):
    """A metadata update failed for some of its documents. Every document that
    neither list names was updated, so the caller can retry only the failed ones."""

    def __init__(
        self, failed_document_ids: list[str], missing_document_ids: list[str]
    ) -> None:
        self.failed_document_ids = failed_document_ids
        # Did not fail, but not in the index yet: see
        # SecondaryIndexDocumentMissingError.
        self.missing_document_ids = missing_document_ids
        super().__init__(
            f"The metadata update of {len(failed_document_ids)} document(s) failed."
        )


class IndexRetrievalFilters(BaseModel):
    """
    Filters for retrieving chunks from the index.

    Used to filter on permissions and other Onyx-specific metadata rather than
    chunk content. Should be passed in for every retrieval method.

    TODO(andrei): Currently unused, use this when making retrieval methods more
    strict.
    """

    model_config = {"frozen": True}

    # frozenset gets around the issue of python's mutable defaults.
    # WARNING: Falls back to only public docs as default for security. If
    # callers want no access filtering they must explicitly supply an empty set.
    # Doing so should be done sparingly.
    access_control_list: frozenset[str] = frozenset({PUBLIC_DOC_PAT})


class SchemaVerifiable(abc.ABC):
    """
    Class must implement document index schema verification. For example, verify
    that all of the necessary attributes for indexing, querying, filtering, and
    fields to return from search are all valid in the schema.
    """

    @abc.abstractmethod
    def verify_and_create_index_if_necessary(self, embedding_dim: int) -> None:
        """
        Verifies that the document index exists and is consistent with the
        expectations in the code.

        For certain search engines, the schema needs to be created before
        indexing can happen. This call should create the schema if it does not
        exist.

        Args:
            embedding_dim: Vector dimensionality for the vector similarity part
                of the search.
        """
        raise NotImplementedError


class Indexable(abc.ABC):
    """
    Class must implement the ability to index document chunks.
    """

    @abc.abstractmethod
    def index(
        self,
        chunks: Iterable[DocMetadataAwareIndexChunk],
        indexing_metadata: IndexingMetadata,
    ) -> list[DocumentInsertionRecord]:
        """Indexes an iterable of document chunks into the document index.

        This is often a batch operation including chunks from multiple
        documents.

        NOTE: When a document is reindexed/updated here and has gotten shorter,
        it is important to delete the extra chunks at the end to ensure there
        are no stale chunks in the index. The implementation should do this.

        NOTE: The chunks of a document are never separated into separate index()
        calls. So there is no worry of receiving the first 0 through n chunks in
        one index call and the next n through m chunks of a document in the next
        index call.

        Args:
            chunks: Document chunks with all of the information needed for
                indexing to the document index.
            indexing_metadata: Information about chunk counts for efficient
                cleaning / updating.

        Returns:
            List of document IDs which map to unique documents as well as if the
                document is newly indexed or had already existed and was just
                updated.
        """
        raise NotImplementedError


class Deletable(abc.ABC):
    """
    Class must implement the ability to delete a document by a given unique
    document ID.
    """

    @abc.abstractmethod
    def delete(
        self,
        # TODO(andrei): Fine for now but this can probably be a batch operation
        # that takes in a list of IDs.
        document_id: str,
        chunk_count: int | None = None,
        # TODO(andrei): Shouldn't this also have some acl filtering at minimum?
    ) -> int:
        """
        Hard deletes all of the chunks for the corresponding document in the
        document index.

        TODO(andrei): Not a pressing issue now but think about what we want the
        contract of this method to be in the event the specified document ID
        does not exist.

        Args:
            document_id: The unique identifier for the document as represented
                in Onyx, not necessarily in the document index.
            chunk_count: The number of chunks in the document. May be useful for
                improving the efficiency of the delete operation. Defaults to
                None.

        Returns:
            The number of chunks deleted.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def delete_documents(self, document_ids: list[str]) -> int:
        """Hard deletes every chunk of the given documents in one request per
        index. Missing documents are not an error. Returns the chunks deleted."""
        raise NotImplementedError


class Updatable(abc.ABC):
    """
    Class must implement the ability to update certain attributes of a document
    without needing to update all of the fields. Specifically, needs to be able
    to update:
    - Access Control List
    - Document-set membership
    - Boost value (learning from feedback mechanism)
    - Whether the document is hidden or not; hidden documents are not returned
      from search
    - Which Projects the document is a part of
    """

    @abc.abstractmethod
    def update(
        self,
        update_requests: list[MetadataUpdateRequest],
    ) -> None:
        """Updates some set of chunks.

        The document and fields to update are specified in the update requests.
        Each update request in the list applies its changes to a list of
        document IDs. None values mean that the field does not need an update.

        Raises SecondaryIndexDocumentMissingError or DocumentUpdateFailedError
        after it updated every other document. With any other exception, the
        state of all the documents is unknown.

        Args:
            update_requests: A list of update requests, each containing a list
                of document IDs and the fields to update. The field updates
                apply to all of the specified documents in each update request.
        """
        raise NotImplementedError


class IdRetrievalCapable(abc.ABC):
    """
    Class must implement the ability to retrieve either:
    - All of the chunks of a document IN ORDER given a document ID.
    - A specific section (continuous set of chunks) for some document.
    """

    @abc.abstractmethod
    def id_based_retrieval(
        self,
        chunk_requests: list[DocumentSectionRequest],
        # TODO(andrei): Make this more strict w.r.t. acl, temporary for now.
        filters: IndexFilters,
        # TODO(andrei): This is temporary, we will not expose this in the long
        # run.
        batch_retrieval: bool = False,
        # TODO(andrei): Add a param for whether to retrieve hidden docs.
    ) -> list[InferenceChunk]:
        """Fetches chunk(s) based on document ID.

        NOTE: This is used to reconstruct a full document or an extended
        (multi-chunk) section of a document. Downstream currently assumes that
        the chunking does not introduce overlaps between the chunks. If there
        are overlaps for the chunks, then the reconstructed document or extended
        section will have duplicate segments.

        Args:
            chunk_requests: Requests containing the document ID and the chunk
                range to retrieve.

        Returns:
            List of sections from the documents specified.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def leading_chunks_retrieval(
        self,
        filters: IndexFilters,
        max_chunk_index: int,
    ) -> list[InferenceChunk]:
        """Fetches chunks 0 to max_chunk_index, inclusive, of every document
        in filters.attached_document_ids, in one call.

        Args:
            filters: Filters for the retrieval. attached_document_ids must be
                set, and it alone chooses the documents: the other knowledge
                filters (hierarchy nodes, document sets, persona, project)
                must be empty.
            max_chunk_index: The last chunk index to retrieve per document.

        Raises:
            ValueError: attached_document_ids is empty, another knowledge
                filter is set, or the request could return more chunks than
                one query allows.

        Returns:
            The chunks found, in no particular order.
        """
        raise NotImplementedError


class HybridCapable(abc.ABC):
    """
    Class must implement hybrid (keyword + vector) search functionality.
    """

    @abc.abstractmethod
    def hybrid_retrieval(
        self,
        query: str,
        query_embedding: Embedding,
        # TODO(andrei): This param is not great design, get rid of it.
        final_keywords: list[str] | None,
        query_type: QueryType,
        # TODO(andrei): Make this more strict w.r.t. acl, temporary for now.
        filters: IndexFilters,
        num_to_retrieve: int,
    ) -> list[InferenceChunk]:
        """Runs hybrid search and returns a list of inference chunks.

        Args:
            query: Unmodified user query. This may be needed for getting the
                matching highlighted keywords or for logging purposes.
            query_embedding: Vector representation of the query. Must be of the
                correct dimensionality for the primary index.
            final_keywords: Final keywords to be used from the query; defaults
                to query if not set.
            query_type: Semantic or keyword type query; may use different
                scoring logic for each.
            filters: Filters for things like permissions, source type, time,
                etc.
            num_to_retrieve: Number of highest matching chunks to return.

        Returns:
            Score-ranked (highest first) list of highest matching chunks.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def keyword_retrieval(
        self,
        query: str,
        filters: IndexFilters,
        num_to_retrieve: int,
        include_hidden: bool = False,
    ) -> list[InferenceChunk]:
        """Runs keyword-only search and returns a list of inference chunks.

        Args:
            query: User query.
            filters: Filters for things like permissions, source type, time,
                etc.
            num_to_retrieve: Number of highest matching chunks to return.
            include_hidden: When True, surface chunks belonging to documents
                marked hidden. Defaults to False (user-facing search). The admin
                search UI passes True so admins can inspect/unhide documents
                that ordinary users cannot see.

        Returns:
            Score-ranked (highest first) list of highest matching chunks.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def count_keyword_terms(self, query: str) -> KeywordTermCounts:
        """Analyzes the keyword text hybrid retrieval would send for this query.

        Args:
            query: User query.

        Returns:
            The total and distinct terms the index analyzer produces.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def semantic_retrieval(
        self,
        query_embedding: Embedding,
        filters: IndexFilters,
        num_to_retrieve: int,
    ) -> list[InferenceChunk]:
        """Runs semantic-only search and returns a list of inference chunks.

        Args:
            query_embedding: Vector representation of the query. Must be of the
                correct dimensionality for the primary index.
            filters: Filters for things like permissions, source type, time,
                etc.
            num_to_retrieve: Number of highest matching chunks to return.

        Returns:
            Score-ranked (highest first) list of highest matching chunks.
        """
        raise NotImplementedError


class RandomCapable(abc.ABC):
    """
    Class must implement random document retrieval.
    """

    @abc.abstractmethod
    def random_retrieval(
        self,
        # TODO(andrei): Make this more strict w.r.t. acl, temporary for now.
        filters: IndexFilters,
        num_to_retrieve: int = 10,
        dirty: bool | None = None,
    ) -> list[InferenceChunk]:
        """Retrieves random chunks matching the filters.

        Args:
            filters: Filters for things like permissions, source type, time,
                etc.
            num_to_retrieve: Number of chunks to retrieve. Defaults to 10.
            dirty: If set, retrieve chunks whose "dirty" flag matches this
                argument. If None, there is no restriction on retrieved chunks
                with respect to that flag. A chunk is considered dirty if there
                is a secondary index but the chunk's state has not been ported
                over to it yet. Defaults to None.

        Returns:
            List of chunks matching the filters.
        """
        raise NotImplementedError


class ContentMatchCapable(abc.ABC):
    """
    Class must implement exhaustive, paged matching of documents by content.
    """

    @abc.abstractmethod
    def match_documents_by_content(
        self,
        request: ContentMatchRequest,
        date_field: ContentMatchDateField,
        descending: bool,
        after: ContentMatchKey | None,
        limit: int,
    ) -> list[ContentMatchKey]:
        """Returns one page of the documents that match, each once.

        Documents come in `date_field` order, then document ID in the same
        direction. Documents without the date come last. Each page reads the
        live index, like a keyset listing in Postgres: a document whose date
        changes between pages can be skipped or listed twice.

        Args:
            request: The phrases, filters and optional document IDs.
            date_field: The date that orders the documents.
            descending: Whether the newest documents come first.
            after: The last document of the previous page, or None for the
                first page.
            limit: The most documents to return.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def count_documents_by_content(
        self,
        request: ContentMatchRequest,
        max_count: int,
        deadline: float | None = None,
    ) -> ContentMatchCount:
        """Counts the distinct documents that match, up to about `max_count`.

        Args:
            request: The phrases, filters and optional document IDs.
            max_count: Counting stops once it reaches this many documents.
            deadline: A `time.monotonic()` value. Counting stops after the
                first page that ends past it.

        A search timeout after the first page ends the count early with the
        pages already counted.
        """
        raise NotImplementedError

    @abc.abstractmethod
    def count_phrase_terms(self, phrase: str) -> int:
        """The number of terms a content match searches for this phrase: 0
        when the index analyzer drops every word, such as common words."""
        raise NotImplementedError


class DocumentIndex(
    SchemaVerifiable,
    Indexable,
    Updatable,
    Deletable,
    HybridCapable,
    IdRetrievalCapable,
    RandomCapable,
    ContentMatchCapable,
    abc.ABC,
):
    """
    A valid document index that can plug into all Onyx flows must implement all
    of these functionalities.

    As a high-level summary, document indices need to be able to:
    - Verify the schema definition is valid
    - Index new documents
    - Update specific attributes of existing documents
    - Delete documents
    - Run hybrid search
    - Retrieve document or sections of documents based on document id
    - Retrieve sets of random documents
    - Match documents by content, exhaustively
    """
