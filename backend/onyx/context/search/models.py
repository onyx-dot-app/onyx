from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from onyx.configs.constants import DocumentSource
from onyx.indexing.models import BaseChunk, IndexingSetting
from onyx.tools.tool_implementations.web_search.models import WEB_SEARCH_PREFIX

if TYPE_CHECKING:
    from onyx.db.models import SearchSettings


class SearchSettingsCreationRequest(IndexingSetting):
    # cc_pairs the admin consented to delete (shown as "won't be ported"). Gates deletion:
    # the server rejects if its authoritative recompute includes an unacknowledged cc_pair.
    acknowledged_wont_port_cc_pair_ids: list[int] | None = None

    @classmethod
    def from_db_model(
        cls, search_settings: "SearchSettings"
    ) -> "SearchSettingsCreationRequest":
        indexing_setting = IndexingSetting.from_db_model(search_settings)
        return cls(**indexing_setting.model_dump())


class SavedSearchSettings(IndexingSetting):
    # Previously this contained also Inference time settings. Keeping this wrapper class around
    # as there may again be inference time settings that may get added.
    use_port_flow: bool | None = None

    @classmethod
    def from_db_model(cls, search_settings: "SearchSettings") -> "SavedSearchSettings":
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
            use_port_flow=search_settings.use_port_flow,
            enable_contextual_rag=search_settings.enable_contextual_rag,
            contextual_rag_model_configuration_id=search_settings.contextual_rag_model_configuration_id,
        )


class ContextualRagModelUpdateResponse(BaseModel):
    # PRESENT's model after the update. Turning Contextual Retrieval off keeps it.
    contextual_rag_model_configuration_id: int | None


class Tag(BaseModel):
    tag_key: str
    tag_value: str


class TimeRange(BaseModel):
    """An inclusive [start, end] window; either bound may be None (open).
    Naive (timezone-less) bounds are treated as UTC."""

    start: datetime | None = None
    end: datetime | None = None

    @field_validator("start", "end")
    @classmethod
    def _assume_utc_when_naive(cls, value: datetime | None) -> datetime | None:
        if value is None or value.tzinfo is not None:
            return value
        return value.replace(tzinfo=timezone.utc)

    def has_bounds(self) -> bool:
        return self.start is not None or self.end is not None

    def is_empty(self) -> bool:
        """True when the window cannot match anything (start after end)."""
        return self.start is not None and self.end is not None and self.start > self.end

    def intersect(self, other: "TimeRange | None") -> "TimeRange":
        """The overlap of the two windows (later start, earlier end); None is
        unbounded."""
        if other is None:
            return self
        return TimeRange(
            start=max(filter(None, (self.start, other.start)), default=None),
            end=min(filter(None, (self.end, other.end)), default=None),
        )


class BaseFilters(BaseModel):
    source_type: list[DocumentSource] | None = None
    document_set: list[str] | None = None
    created_at_range: TimeRange | None = None
    updated_at_range: TimeRange | None = None
    tags: list[Tag] | None = None

    # Deprecated wire-compat alias for updated_at_range.start. Folded into
    # updated_at_range on validation and cleared; internal code must never read
    # it. Excluded from serialization so it doesn't propagate further.
    time_cutoff: datetime | None = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def _fold_legacy_time_cutoff(self) -> "BaseFilters":
        if self.time_cutoff is None:
            return self
        # An explicitly provided updated_at_range wins over the legacy alias.
        if self.updated_at_range is None:
            self.updated_at_range = TimeRange(start=self.time_cutoff)
        self.time_cutoff = None
        return self


class UserFileFilters(BaseModel):
    # Scopes search to user files tagged with a given project/persona in the
    # document index.
    # These are NOT simply the IDs of the current project or persona — they are
    # only set when the persona's/project's user files overflowed the LLM
    # context window and must be searched via vector DB instead of being loaded
    # directly into the prompt.
    project_id_filter: int | None = None
    persona_id_filter: int | None = None


class AssistantKnowledgeFilters(BaseModel):
    """Filters for knowledge attached to an assistant (persona).

    These filters scope search to documents/folders explicitly attached
    to the assistant. When present, only documents matching these criteria
    are searched (in addition to ACL filtering).
    """

    attached_document_ids: list[str] | None = None
    # Hierarchy node IDs (folders/spaces) attached to the assistant.
    # Matches chunks where ancestor_hierarchy_node_ids contains any of these.
    hierarchy_node_ids: list[int] | None = None


class CCPairAccessMode(str, Enum):
    # Some chunks do not have cc_pair_ids yet, so results use the old ACL
    # filter. The cc-pair filter is built only to hide guarded pairs
    # (SYNC_RESTRICTED, or awaiting a first permission sync) from it.
    BACKFILL_PENDING = "backfill_pending"
    ENFORCE = "enforce"


class CCPairAccessFilter(BaseModel):
    """Query-time access by cc-pair. A chunk is visible if it is in an open
    pair, or in an ACL pair and public or matching user_acl. Chunks with no
    cc-pair (user files) fall back to the old ACL filter."""

    mode: CCPairAccessMode
    open_cc_pair_ids: list[int]
    acl_cc_pair_ids: list[int]
    # The user's user_email: and external_group: entries. No group: entries,
    # since group access comes from open_cc_pair_ids.
    user_acl: list[str]
    # Guarded pairs that grant the user nothing: SYNC_RESTRICTED pairs, and
    # pairs awaiting a first permission sync, whose chunks can still be
    # public. The old ACL filter cannot express this, so it hides their chunks
    # unless an open or ACL pair of the chunk grants access.
    hidden_restricted_cc_pair_ids: list[int] = []


class UserAccessFilters(BaseModel):
    # NOTE: These strings must be formatted in the same way as the output of
    # DocumentAccess::to_acl.
    access_control_list: list[str]
    cc_pair_access: CCPairAccessFilter | None
    # Personal index (stack B): content pairs whose documents are candidates
    # for this user before the first listing of their user pair. Only a path
    # that runs the re-check on what it returns may use them.
    recheck_candidate_cc_pair_ids: list[int] = []


class IndexFilters(BaseFilters, UserFileFilters, AssistantKnowledgeFilters):
    # NOTE: These strings must be formatted in the same way as the output of
    # DocumentAccess::to_acl.
    access_control_list: list[str] | None
    # Only read when access_control_list is not None.
    cc_pair_access: CCPairAccessFilter | None = None
    tenant_id: str | None = None
    # Document-set scope (NAMES, not IDs) applied as a standalone AND clause,
    # distinct from `document_set` (a part of the OR-ed knowledge scope). The
    # Search UI sets it from FORCED_DOCUMENT_SET_NAMES; chat sets it from the
    # request's sets when the agent has its own knowledge. None = no restriction.
    forced_document_set: list[str] | None = None
    # Personal index: the user's exclusion set, documents that the source
    # recently answered REVOKED for this user. The index leaves them out, so a
    # search after a revocation fills its results with other documents.
    excluded_document_ids: list[str] | None = None
    # Personal index (stack B): content pairs whose chunks are ORed into the
    # access clause (see UserAccessFilters). Only read when
    # access_control_list is not None.
    recheck_candidate_cc_pair_ids: list[int] | None = None


class BasicChunkRequest(BaseModel):
    query: str

    hybrid_alpha: float | None = None

    recency_bias_multiplier: float = 1.0

    limit: int | None = None


class ChunkSearchRequest(BasicChunkRequest):
    user_selected_filters: BaseFilters | None = None


class ChunkIndexRequest(BasicChunkRequest):
    filters: IndexFilters

    query_keywords: list[str] | None = None


class ContextExpansionType(str, Enum):
    NOT_RELEVANT = "not_relevant"
    MAIN_SECTION_ONLY = "main_section_only"
    INCLUDE_ADJACENT_SECTIONS = "include_adjacent_sections"
    FULL_DOCUMENT = "full_document"


class InferenceChunk(BaseChunk):
    document_id: str
    source_type: DocumentSource
    semantic_identifier: str
    title: str | None  # Separate from Semantic Identifier though often same
    boost: int
    score: float | None
    hidden: bool
    is_relevant: bool | None = None
    relevance_explanation: str | None = None
    # TODO(andrei): Ideally we could improve this to where each value is just a
    # list of strings.
    metadata: dict[str, str | list[str]]
    # Matched sections in the chunk. Matches are wrapped in <hi>TEXT</hi>
    # to specify that a set of words should be highlighted. For example:
    # ["<hi>the</hi> <hi>answer</hi> is 42", "he couldn't find an <hi>answer</hi>"]
    match_highlights: list[str]
    doc_summary: str
    chunk_context: str
    source_types: tuple[DocumentSource, ...] | None = None

    updated_at: datetime | None
    primary_owners: list[str] | None = None
    secondary_owners: list[str] | None = None
    large_chunk_reference_ids: list[int] = Field(default_factory=list)

    is_federated: bool = False

    file_id: str | None = None

    @property
    def unique_id(self) -> str:
        return f"{self.document_id}__{self.chunk_id}"

    def __repr__(self) -> str:
        blurb_words = self.blurb.split()
        short_blurb = ""
        for word in blurb_words:
            if not short_blurb:
                short_blurb = word
                continue
            if len(short_blurb) > 25:
                break
            short_blurb += " " + word
        return f"Inference Chunk: {self.document_id} - {short_blurb}..."

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, InferenceChunk):
            return False
        return (self.document_id, self.chunk_id) == (other.document_id, other.chunk_id)

    def __hash__(self) -> int:
        return hash((self.document_id, self.chunk_id))

    def __lt__(self, other: Any) -> bool:
        if not isinstance(other, InferenceChunk):
            return NotImplemented
        if self.score is None:
            if other.score is None:
                return self.chunk_id > other.chunk_id
            return True
        if other.score is None:
            return False
        if self.score == other.score:
            return self.chunk_id > other.chunk_id
        return self.score < other.score

    def __gt__(self, other: Any) -> bool:
        if not isinstance(other, InferenceChunk):
            return NotImplemented
        if self.score is None:
            return False
        if other.score is None:
            return True
        if self.score == other.score:
            return self.chunk_id < other.chunk_id
        return self.score > other.score


class InferenceChunkUncleaned(InferenceChunk):
    metadata_suffix: str | None

    def to_inference_chunk(self) -> InferenceChunk:
        # Create a dict of all fields except 'metadata_suffix'
        # Assumes the cleaning has already been applied and just needs to translate to the right type
        inference_chunk_data = {
            k: v
            for k, v in self.model_dump().items()
            if k != "metadata_suffix"  # May be other fields to throw out in the future
        }
        return InferenceChunk(**inference_chunk_data)


class InferenceSection(BaseModel):
    """Section list of chunks with a combined content. A section could be a single chunk, several
    chunks from the same document or the entire document."""

    center_chunk: InferenceChunk
    chunks: list[InferenceChunk]
    combined_content: str


class SearchDoc(BaseModel):
    document_id: str
    chunk_ind: int
    semantic_identifier: str
    link: str | None = None
    blurb: str
    source_type: DocumentSource
    boost: int
    # Whether the document is hidden when doing a standard search
    # since a standard search will never find a hidden doc, this can only ever
    # be `True` when doing an admin search
    hidden: bool
    metadata: dict[str, str | list[str]]
    score: float | None = None
    is_relevant: bool | None = None
    relevance_explanation: str | None = None
    # Matched sections in the doc. Matches are wrapped in <hi>TEXT</hi>
    # to specify that a set of words should be highlighted. For example:
    # ["<hi>the</hi> <hi>answer</hi> is 42", "the answer is <hi>42</hi>""]
    match_highlights: list[str]
    source_types: tuple[DocumentSource, ...] | None = None
    updated_at: datetime | None = None
    primary_owners: list[str] | None = None
    secondary_owners: list[str] | None = None
    is_internet: bool = False
    # Mirrors `InferenceChunk.is_federated`: found at the source, not in the index.
    is_federated: bool = False

    # Mirrors `InferenceChunk.file_id`. Only present once sections have been
    # run through `populate_file_ids_on_sections`.
    file_id: str | None = None

    @classmethod
    def from_chunks_or_sections(
        cls,
        items: "Sequence[InferenceChunk | InferenceSection] | None",
    ) -> list["SearchDoc"]:
        """Convert a sequence of InferenceChunk or InferenceSection objects to SearchDoc objects."""
        if not items:
            return []

        search_docs = [
            cls(
                document_id=(
                    chunk := (
                        item.center_chunk
                        if isinstance(item, InferenceSection)
                        else item
                    )
                ).document_id,
                chunk_ind=chunk.chunk_id,
                semantic_identifier=chunk.semantic_identifier or "Unknown",
                link=chunk.source_links[0] if chunk.source_links else None,
                blurb=chunk.blurb,
                source_type=chunk.source_type,
                source_types=chunk.source_types,
                boost=chunk.boost,
                hidden=chunk.hidden,
                metadata=chunk.metadata,
                score=chunk.score,
                match_highlights=chunk.match_highlights,
                updated_at=chunk.updated_at,
                primary_owners=chunk.primary_owners,
                secondary_owners=chunk.secondary_owners,
                is_internet=False,
                is_federated=chunk.is_federated,
                file_id=chunk.file_id,
            )
            for item in items
        ]

        return search_docs  # ty: ignore[invalid-return-type]

    @classmethod
    def from_saved_search_doc(cls, saved_search_doc: "SavedSearchDoc") -> "SearchDoc":
        """Convert a SavedSearchDoc to SearchDoc by dropping the db_doc_id field."""
        saved_search_doc_data = saved_search_doc.model_dump()
        saved_search_doc_data.pop("db_doc_id", None)
        return cls(**saved_search_doc_data)

    def model_dump(  # ty: ignore[invalid-method-override]
        self, *args: list, **kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        initial_dict = super().model_dump(
            *args,
            **kwargs,  # ty: ignore[invalid-argument-type]
        )
        initial_dict["updated_at"] = (
            self.updated_at.isoformat() if self.updated_at else None
        )
        return initial_dict


def new_or_changed[K](
    documents: Mapping[K, SearchDoc], earlier: Mapping[K, SearchDoc]
) -> dict[K, SearchDoc]:
    """The documents that `earlier` lacks, or holds another copy of: what a
    step adds to the documents of its run's earlier steps."""
    return {
        key: document
        for key, document in documents.items()
        if (known := earlier.get(key)) is not document and known != document
    }


class RecheckNoticeReason(str, Enum):
    # Timeout, rate limit, server error, or past the time budget.
    UNKNOWN = "UNKNOWN"
    # The user's sign-in for the source expired or was revoked: show Reconnect.
    CREDENTIAL_ERROR = "CREDENTIAL_ERROR"
    REVOKED = "REVOKED"
    # Stack C: a SYNC_CHECK target, and the user has no connection.
    NOT_CONNECTED = "NOT_CONNECTED"
    # Stack B: the user's first listing for the connector is still running,
    # so results of its content pair can be missing. Never has a count.
    FIRST_LISTING = "FIRST_LISTING"


class RecheckNotice(BaseModel):
    """Personal index: results of one connector that the re-check left out,
    and why. It has no title, link or text, because the source did not
    confirm that the user may read those documents."""

    source: DocumentSource
    connector_id: int
    connector_name: str
    integration_id: int
    reason: RecheckNoticeReason
    # None when a count would tell the user how many documents they cannot
    # read exist (stack B window).
    document_count: int | None


class SearchDocsResponse(BaseModel):
    type: Literal["search_result"] = "search_result"
    queries: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    time_filter_start: datetime | None = None
    time_filter_end: datetime | None = None
    search_docs: list[SearchDoc]
    # Maps the citation number to the document id
    # Since these are no longer just links on the frontend but instead document cards, mapping it to the
    # document id is  the most staightforward way.
    citation_mapping: dict[int, str]

    # None uses all retrieved documents; an empty list selects no documents.
    displayed_docs: list[SearchDoc] | None = None
    # open_url only: the requested URLs that these documents answer.
    opened_urls: list[str] = Field(default_factory=list)
    # Personal index: documents that the source did not confirm for the user.
    recheck_notices: list[RecheckNotice] = Field(default_factory=list)


class SavedSearchDoc(SearchDoc):
    db_doc_id: int
    score: float | None = 0.0

    @classmethod
    def from_search_doc(
        cls, search_doc: SearchDoc, db_doc_id: int = 0
    ) -> "SavedSearchDoc":
        """IMPORTANT: careful using this and not providing a db_doc_id If db_doc_id is not
        provided, it won't be able to actually fetch the saved doc and info later on. So only skip
        providing this if the SavedSearchDoc will not be used in the future"""
        search_doc_data = search_doc.model_dump()
        search_doc_data["score"] = search_doc_data.get("score") or 0.0
        return cls(**search_doc_data, db_doc_id=db_doc_id)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SavedSearchDoc":
        """Create SavedSearchDoc from serialized dictionary data (e.g., from database JSON)"""
        return cls(**data)

    @classmethod
    def from_url(cls, url: str) -> "SavedSearchDoc":
        """Create a SavedSearchDoc from a URL for internet search documents.

        Uses the INTERNET_SEARCH_DOC_ prefix for document_id to match the format
        used by inference sections created from internet content.
        """
        return cls(
            # db_doc_id can be a filler value since these docs are not saved to the database.
            db_doc_id=0,
            document_id=WEB_SEARCH_PREFIX + url,
            chunk_ind=0,
            semantic_identifier=url,
            link=url,
            blurb="",
            source_type=DocumentSource.WEB,
            boost=1,
            hidden=False,
            metadata={},
            score=0.0,
            is_relevant=None,
            relevance_explanation=None,
            match_highlights=[],
            updated_at=None,
            primary_owners=None,
            secondary_owners=None,
            is_internet=True,
        )

    def __lt__(self, other: Any) -> bool:
        if not isinstance(other, SavedSearchDoc):
            return NotImplemented
        self_score = self.score if self.score is not None else 0.0
        other_score = other.score if other.score is not None else 0.0
        return self_score < other_score


class SavedSearchDocWithContent(SavedSearchDoc):
    """Used for endpoints that need to return the actual contents of the retrieved
    section in addition to the match_highlights."""

    content: str


class PersonaSearchInfo(BaseModel):
    """Snapshot of persona data needed by the search pipeline.

    Extracted from the ORM Persona before the DB session is released so that
    SearchTool and search_pipeline never lazy-load relationships post-commit.
    """

    document_set_names: list[str]
    search_start_date: datetime | None
    attached_document_ids: list[str]
    hierarchy_node_ids: list[int]


class SearchCycle(BaseModel):
    """One internal_search cycle this turn, as context for the next decision."""

    cycle_number: int
    queries: list[str]
    searched_sources: list[str]


class DocumentTimeField(StrEnum):
    CREATED_AT = "created_at"
    UPDATED_AT = "updated_at"


class TimeFilter(BaseModel):
    """The document date the conversation scopes on (created vs updated) and
    the inclusive (start, end) window; either bound may be None (open)."""

    field: DocumentTimeField
    start: datetime | None = None
    end: datetime | None = None

    def apply_to(self, filters: BaseFilters) -> BaseFilters:
        """Return a copy of `filters` with this window intersected onto the
        matching range field, so the inferred window can narrow but never widen
        a caller-selected restriction. A disjoint inferred window is dropped —
        the explicit range wins over silently matching nothing."""
        filters = filters.model_copy()
        window = TimeRange(start=self.start, end=self.end)
        if self.field is DocumentTimeField.CREATED_AT:
            merged = window.intersect(filters.created_at_range)
            if not merged.is_empty():
                filters.created_at_range = merged
        else:
            merged = window.intersect(filters.updated_at_range)
            if not merged.is_empty():
                filters.updated_at_range = merged
        return filters
