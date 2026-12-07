import hashlib
import json
import sys
from collections.abc import Sequence
from datetime import datetime
from enum import Enum
from typing import Any, Literal, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializeAsAny,
    field_validator,
    model_validator,
)

from onyx.access.models import ExternalAccess
from onyx.configs.constants import INDEX_SEPARATOR, RETURN_SEPARATOR, DocumentSource
from onyx.db.enums import HierarchyNodeType, IndexModelStatus
from onyx.utils.text_processing import make_url_compatible, shorten


class InputType(str, Enum):
    LOAD_STATE = "load_state"  # e.g. loading a current full state or a save state, such as from a file
    POLL = "poll"  # e.g. calling an API to get all documents in the last hour
    EVENT = "event"  # e.g. registered an endpoint as a listener, and processing connector events
    SLIM_RETRIEVAL = "slim_retrieval"


class ConnectorMissingCredentialError(PermissionError):
    def __init__(self, connector_name: str) -> None:
        connector_name = connector_name or "Unknown"
        super().__init__(
            f"{connector_name} connector missing credentials, was load_credentials called?"
        )


class SectionType(str, Enum):
    """Discriminator for Section subclasses."""

    TEXT = "text"
    IMAGE = "image"
    TABULAR = "tabular"


class Section(BaseModel):
    """Base section class with common attributes"""

    type: SectionType
    link: str | None = None
    text: str | None = None
    image_file_id: str | None = None
    heading: str | None = None

    def materialize_text(self) -> str:
        """This section's content as text. Subclasses with non-inline content
        (e.g. file-backed tabular data) override this to fetch it on demand."""
        return self.text or ""


class TextSection(Section):
    """Section containing text content"""

    type: Literal[SectionType.TEXT] = SectionType.TEXT
    text: str

    def __sizeof__(self) -> int:
        return sys.getsizeof(self.text) + sys.getsizeof(self.link)


class ImageSection(Section):
    """Section containing an image reference"""

    type: Literal[SectionType.IMAGE] = SectionType.IMAGE
    image_file_id: str

    def __sizeof__(self) -> int:
        return sys.getsizeof(self.image_file_id) + sys.getsizeof(self.link)


class TabularSection(Section):
    """Tabular data — a csv/tsv file or one xlsx sheet rendered as CSV. The CSV is
    always staged in the file store (`csv_file_id`) and streamed a row at a time
    at chunk time, so a large sheet never sits on the worker heap."""

    type: Literal[SectionType.TABULAR] = SectionType.TABULAR
    csv_file_id: str  # file store id of the staged CSV
    link: str

    def __sizeof__(self) -> int:
        return sys.getsizeof(self.csv_file_id) + sys.getsizeof(self.link)

    def materialize_text(self) -> str:
        """Read the staged CSV from the file store on demand. The indexing path
        streams the CSV row by row at chunk time and does not call this; only
        non-streaming consumers (the no-vector-db plaintext path) do."""
        from onyx.file_store.file_store import get_default_file_store

        with get_default_file_store().read_file(
            self.csv_file_id, use_tempfile=True
        ) as raw:
            return raw.read().decode("utf-8", errors="replace")


class BasicExpertInfo(BaseModel):
    """Basic Information for the owner of a document, any of the fields can be left as None
    Display fallback goes as follows:
    - first_name + (optional middle_initial) + last_name
    - display_name
    - email
    - first_name
    """

    display_name: str | None = None
    first_name: str | None = None
    middle_initial: str | None = None
    last_name: str | None = None
    email: str | None = None

    def get_semantic_name(self) -> str:
        if self.first_name and self.last_name:
            name_parts = [self.first_name]
            if self.middle_initial:
                name_parts.append(self.middle_initial + ".")
            name_parts.append(self.last_name)
            return " ".join([name_part.capitalize() for name_part in name_parts])

        if self.display_name:
            return self.display_name

        if self.email:
            return self.email

        if self.first_name:
            return self.first_name.capitalize()

        return "Unknown"

    def get_email(self) -> str | None:
        return self.email or None

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, BasicExpertInfo):
            return False
        return (
            self.display_name,
            self.first_name,
            self.middle_initial,
            self.last_name,
            self.email,
        ) == (
            other.display_name,
            other.first_name,
            other.middle_initial,
            other.last_name,
            other.email,
        )

    def __hash__(self) -> int:
        return hash(
            (
                self.display_name,
                self.first_name,
                self.middle_initial,
                self.last_name,
                self.email,
            )
        )

    def __sizeof__(self) -> int:
        size = sys.getsizeof(self.display_name)
        size += sys.getsizeof(self.first_name)
        size += sys.getsizeof(self.middle_initial)
        size += sys.getsizeof(self.last_name)
        size += sys.getsizeof(self.email)
        return size

    @classmethod
    def from_dict(cls, model_dict: dict[str, Any]) -> "BasicExpertInfo":
        first_name = cast(str, model_dict.get("FirstName"))
        last_name = cast(str, model_dict.get("LastName"))
        email = cast(str, model_dict.get("Email"))
        display_name = cast(str, model_dict.get("Name"))

        # Check if all fields are None
        if (
            first_name is None
            and last_name is None
            and email is None
            and display_name is None
        ):
            raise ValueError("No identifying information found for user")

        return cls(
            first_name=first_name,
            last_name=last_name,
            email=email,
            display_name=display_name,
        )


class DocumentBase(BaseModel):
    """Used for Onyx ingestion api, the ID is inferred before use if not provided"""

    id: str | None = None
    sections: Sequence[TextSection | ImageSection | TabularSection]
    source: DocumentSource | None = None
    semantic_identifier: str  # displayed in the UI as the main identifier for the doc
    # TODO(andrei): Ideally we could improve this to where each value is just a
    # list of strings.
    metadata: dict[str, str | list[str]]

    @field_validator("metadata", mode="before")
    @classmethod
    def _coerce_metadata_values(cls, v: dict[str, Any]) -> dict[str, str | list[str]]:
        return {
            key: [str(item) for item in val] if isinstance(val, list) else str(val)
            for key, val in v.items()
        }

    # UTC time
    doc_updated_at: datetime | None = None
    # UTC source creation time.
    doc_created_at: datetime | None = None
    chunk_count: int | None = None

    # Owner, creator, etc.
    primary_owners: list[BasicExpertInfo] | None = None
    # Assignee, space owner, etc.
    secondary_owners: list[BasicExpertInfo] | None = None
    # title is used for search whereas semantic_identifier is used for displaying in the UI
    # different because Slack message may display as #general but general should not be part
    # of the search, at least not in the same way as a document title should be for like Confluence
    # The default title is semantic_identifier though unless otherwise specified
    title: str | None = None
    from_ingestion_api: bool = False
    # Anything else that may be useful that is specific to this particular connector type that other
    # parts of the code may need. If you're unsure, this can be left as None
    additional_info: Any = None

    # only filled in EE for connectors w/ permission sync enabled
    external_access: ExternalAccess | None = None
    doc_metadata: dict[str, Any] | None = None

    # Parent hierarchy node raw ID - the folder/space/page containing this document
    # If None, document's hierarchy position is unknown or connector doesn't support hierarchy
    parent_hierarchy_raw_node_id: str | None = None

    # Resolved database ID of the parent hierarchy node
    # Set during docfetching after hierarchy nodes are cached
    parent_hierarchy_node_id: int | None = None

    file_id: str | None = None

    # The file's type and size as the source reports them, for the admin breakdown.
    source_mime_type: str | None = None
    # Bounded to what the BigInteger column holds.
    source_size_bytes: int | None = Field(default=None, ge=0, le=2**63 - 1)

    def get_title_for_document_index(
        self,
    ) -> str | None:
        # If title is explicitly empty, return a None here for embedding purposes
        if self.title == "":
            return None
        replace_chars = set(RETURN_SEPARATOR)
        title = self.semantic_identifier if self.title is None else self.title
        for char in replace_chars:
            title = title.replace(char, " ")
        title = title.strip()
        return title

    def get_metadata_str_attributes(self) -> list[str] | None:
        if not self.metadata:
            return None
        # Combined string for the key/value for easy filtering
        return convert_metadata_dict_to_list_of_strings(self.metadata)

    def __sizeof__(self) -> int:
        size = sys.getsizeof(self.id)
        for section in self.sections:
            size += sys.getsizeof(section)
        size += sys.getsizeof(self.source)
        size += sys.getsizeof(self.semantic_identifier)
        size += sys.getsizeof(self.doc_updated_at)
        size += sys.getsizeof(self.chunk_count)

        if self.primary_owners is not None:
            for primary_owner in self.primary_owners:
                size += sys.getsizeof(primary_owner)
        else:
            size += sys.getsizeof(self.primary_owners)

        if self.secondary_owners is not None:
            for secondary_owner in self.secondary_owners:
                size += sys.getsizeof(secondary_owner)
        else:
            size += sys.getsizeof(self.secondary_owners)

        size += sys.getsizeof(self.title)
        size += sys.getsizeof(self.from_ingestion_api)
        size += sys.getsizeof(self.additional_info)
        return size

    def get_text_content(self) -> str:
        return " ".join([section.text for section in self.sections if section.text])

    def content_hash(self) -> str:
        """MD5 fingerprint of indexable content.

        Used as a fallback dedup gate for connectors that don't supply doc_updated_at
        (e.g. web connector). Computed before image summarization runs, so LLM-generated
        image summaries are intentionally excluded — they are non-deterministic and
        unavailable at this point in the pipeline.

        Covers: title, text section bodies, image_file_ids (connector-assigned, stable),
        doc_metadata (sorted keys), primary and secondary owners (sorted by email).
        Excludes: semantic_identifier (deterministically derived from other fields).
        """
        parts = []
        for s in self.sections:
            if isinstance(s, TextSection) and s.text:
                parts.append(s.text)
            elif isinstance(s, ImageSection) and s.image_file_id:
                parts.append(f"[img:{s.image_file_id}]")

        def _owner_key(o: BasicExpertInfo) -> str:
            return o.email or o.display_name or o.first_name or ""

        owners = json.dumps(
            [o.model_dump() for o in sorted(self.primary_owners or [], key=_owner_key)]
            + [
                o.model_dump()
                for o in sorted(self.secondary_owners or [], key=_owner_key)
            ]
        )
        meta = json.dumps(self.doc_metadata or {}, sort_keys=True)
        raw = f"{self.title or ''}||{' '.join(parts)}||{meta}||{owners}"
        return hashlib.md5(raw.encode(), usedforsecurity=False).hexdigest()


def convert_metadata_dict_to_list_of_strings(
    metadata: dict[str, str | list[str]],
) -> list[str]:
    """Converts a metadata dict to a list of strings.

    Each string is a key-value pair separated by the INDEX_SEPARATOR. If a key
    points to a list of values, each value generates a unique pair.

    NOTE: Whatever formatting strategy is used here to generate a key-value
    string must be replicated when constructing query filters.

    Args:
        metadata: The metadata dict to convert where values can be either a
            string or a list of strings.

    Returns:
        A list of strings where each string is a key-value pair separated by the
            INDEX_SEPARATOR.
    """
    attributes: list[str] = []
    for k, v in metadata.items():
        if isinstance(v, list):
            attributes.extend([k + INDEX_SEPARATOR + vi for vi in v])
        else:
            attributes.append(k + INDEX_SEPARATOR + v)
    return attributes


def convert_metadata_list_of_strings_to_dict(
    metadata_list: list[str],
) -> dict[str, str | list[str]]:
    """
    Converts a list of strings to a metadata dict. The inverse of
    convert_metadata_dict_to_list_of_strings.

    Assumes the input strings are formatted as in the output of
    convert_metadata_dict_to_list_of_strings.

    The schema of the output metadata dict is suboptimal yet bound to legacy
    code. Ideally each key would just point to a list of strings, where each
    list might contain just one element.

    Args:
        metadata_list: The list of strings to convert to a metadata dict.

    Returns:
        A metadata dict where values can be either a string or a list of
            strings.
    """
    metadata: dict[str, str | list[str]] = {}
    for item in metadata_list:
        key, value = item.split(INDEX_SEPARATOR, 1)
        if key in metadata:
            # We have already seen this key therefore it must point to a list.
            if isinstance(metadata[key], list):
                cast(list[str], metadata[key]).append(value)
            else:
                metadata[key] = [cast(str, metadata[key]), value]
        else:
            metadata[key] = value
    return metadata


class Document(DocumentBase):
    """Used for Onyx ingestion api, the ID is required"""

    id: str
    source: DocumentSource

    def to_short_descriptor(self) -> str:
        """Used when logging the identity of a document"""
        return f"ID: '{self.id}'; Semantic ID: '{self.semantic_identifier}'"

    @classmethod
    def from_base(cls, base: DocumentBase) -> "Document":
        return cls(
            id=(
                make_url_compatible(base.id)
                if base.id
                else "ingestion_api_" + make_url_compatible(base.semantic_identifier)
            ),
            sections=base.sections,
            source=base.source or DocumentSource.INGESTION_API,
            semantic_identifier=base.semantic_identifier,
            metadata=base.metadata,
            doc_updated_at=base.doc_updated_at,
            doc_created_at=base.doc_created_at,
            primary_owners=base.primary_owners,
            secondary_owners=base.secondary_owners,
            title=base.title,
            from_ingestion_api=base.from_ingestion_api,
            file_id=base.file_id,
            source_mime_type=base.source_mime_type,
            source_size_bytes=base.source_size_bytes,
        )

    def __sizeof__(self) -> int:
        size = super().__sizeof__()
        size += sys.getsizeof(self.id)
        size += sys.getsizeof(self.source)
        return size


class IndexingDocument(Document):
    """Document with processed sections for indexing"""

    processed_sections: list[Section] = []

    def get_total_char_length(self) -> int:
        """Get the total character length of the document including processed sections"""
        title_len = len(self.title or self.semantic_identifier)

        # Use processed_sections if available, otherwise fall back to original sections
        if self.processed_sections:
            section_len = sum(
                len(section.text) if section.text is not None else 0
                for section in self.processed_sections
            )
        else:
            section_len = sum(
                len(section.text) if section.text is not None else 0
                for section in self.sections
                if isinstance(section, (TextSection, TabularSection))
            )

        return title_len + section_len


class SlimDocument(BaseModel):
    id: str
    external_access: ExternalAccess | None = None
    parent_hierarchy_raw_node_id: str | None = None
    # UTC source creation time.
    doc_created_at: datetime | None = None


class ListingPayload(BaseModel):
    """What a connector's listing knows about one document that its conversion
    step needs. A connector that needs one defines a subclass.

    A stub loaded from JSON holds this base class, with the subclass fields
    kept as extra fields. The connector reads them with ``as_type``."""

    model_config = ConfigDict(extra="allow")

    def as_type[P: "ListingPayload"](self, payload_type: type[P]) -> P:
        """This payload as the connector's subclass."""
        if isinstance(self, payload_type):
            return self
        return payload_type.model_validate(self.model_dump())


class ResolveTarget(BaseModel):
    """One document for `Resolver.resolve_targets` to fetch and convert."""

    document_id: str
    document_link: str | None = None
    listing_payload: SerializeAsAny[ListingPayload] | None = None


class SlimDocumentStub(SlimDocument):
    """A listed document whose content is not fetched yet. It has what a
    later step needs to decide if the document changed and to fetch it.
    Pruning and permission sync read only the ``SlimDocument`` fields."""

    # UTC source modification time.
    doc_updated_at: datetime | None = None
    mime_type: str | None = None
    # None when the source lists no size.
    size_bytes: int | None = None
    listing_payload: SerializeAsAny[ListingPayload] | None = None


class HierarchyNode(BaseModel):
    """
    Hierarchy node yielded by connectors.

    This is the Pydantic model used by connectors, distinct from the
    SQLAlchemy HierarchyNode model in db/models.py. The connector runner
    layer converts this to the DB model when persisting to Postgres.
    """

    # Raw identifier from the source system
    # e.g., "1h7uWUR2BYZjtMfEXFt43tauj-Gp36DTPtwnsNuA665I" for Google Drive
    raw_node_id: str

    # Raw ID of parent node, or None for SOURCE-level children (direct children of the source root)
    raw_parent_id: str | None = None

    # Human-readable name for display
    display_name: str

    # Link to view this node in the source system
    link: str | None = None

    # What kind of structural node this is (folder, space, page, etc.)
    node_type: HierarchyNodeType

    # If this hierarchy node represents a document (e.g., Confluence page),
    # The db model stores that doc's document_id. This gets set during docprocessing
    # after the document row is created. Matching is done by raw_node_id matching document.id.
    # so, we don't allow connectors to specify this as it would be unused
    # document_id: str | None = None

    # External access information for the node
    external_access: ExternalAccess | None = None


class IndexAttemptMetadata(BaseModel):
    connector_id: int
    credential_id: int
    batch_num: int | None = None
    attempt_id: int | None = None
    request_id: str | None = None

    # Work in progress: will likely contain metadata about cc pair / index attempt
    structured_id: str | None = None


class DocumentTypeLabel(str, Enum):
    """The document types a corpus count reports. One vocabulary for every
    source, so counts compare across connectors and fleet telemetry can carry
    them. A source maps its own file types onto these."""

    DOCUMENT = "document"
    SPREADSHEET = "spreadsheet"
    PRESENTATION = "presentation"
    PDF = "pdf"
    TEXT = "text"
    IMAGE = "image"
    OTHER = "other"


class ListingCounts(BaseModel):
    """What a listing found, by document type. ``partial`` means the listing
    could not reach a part of the source, so the real total is at least this."""

    docs_by_type: dict[DocumentTypeLabel, int] = {}
    bytes_by_type: dict[DocumentTypeLabel, int] = {}
    partial: bool = False


class ConnectorCheckpoint(BaseModel):
    # TODO: maybe move this to something disk-based to handle extremely large checkpoints?
    has_more: bool

    def __str__(self) -> str:
        """String representation of the checkpoint, with truncation for large checkpoint content."""
        MAX_CHECKPOINT_CONTENT_CHARS = 1000

        content_str = self.model_dump_json()
        if len(content_str) > MAX_CHECKPOINT_CONTENT_CHARS:
            content_str = content_str[: MAX_CHECKPOINT_CONTENT_CHARS - 3] + "..."
        return content_str


class DocumentFailure(BaseModel):
    document_id: str
    document_link: str | None = None
    # Users known to have read access to the document, in the order to try
    # them. A connector that impersonates users tries them when it fetches
    # the document again. None: no user is known.
    reader_hints: list[str] | None = None
    # The connector's own listing or indexing found the document, so it is in
    # the connector's scope. Only then may a connector read it as users other
    # than its admin: a retry can name any document id.
    in_connector_scope: bool = False


class EntityFailure(BaseModel):
    entity_id: str
    missed_time_range: tuple[datetime, datetime] | None = None


class ConnectorFailure(BaseModel):
    failed_document: DocumentFailure | None = None
    failed_entity: EntityFailure | None = None
    failure_message: str
    exception: Exception | None = Field(default=None, exclude=True)

    model_config = {"arbitrary_types_allowed": True}

    @model_validator(mode="before")
    def check_failed_fields(cls, values: dict) -> dict:
        failed_document = values.get("failed_document")
        failed_entity = values.get("failed_entity")
        if (failed_document is None and failed_entity is None) or (
            failed_document is not None and failed_entity is not None
        ):
            raise ValueError(
                "Exactly one of 'failed_document' or 'failed_entity' must be specified."
            )
        return values


class ConnectorStopSignal(Exception):
    """A custom exception used to signal a stop in processing."""


class OnyxMetadata(BaseModel):
    # Careful overriding the document_id, may cause visual issues in the UI.
    # Kept here for API based use cases mostly
    document_id: str | None = None
    source_type: DocumentSource | None = None
    link: str | None = None
    file_display_name: str | None = None
    primary_owners: list[BasicExpertInfo] | None = None
    secondary_owners: list[BasicExpertInfo] | None = None
    doc_updated_at: datetime | None = None
    title: str | None = None


class DocExtractionContext(BaseModel):
    index_name: str
    cc_pair_id: int
    connector_id: int
    credential_id: int
    source: DocumentSource
    earliest_index_time: float
    from_beginning: bool
    is_primary: bool
    should_fetch_permissions_during_indexing: bool
    search_settings_status: IndexModelStatus
    doc_extraction_complete_batch_num: int | None


class DocIndexingContext(BaseModel):
    batches_done: int
    total_failures: int
    net_doc_change: int
    total_chunks: int


# A check row's summary is this many characters or fewer.
MAX_ROW_SUMMARY_LENGTH: int = 40


class CheckRowText(BaseModel):
    """The text a capability check's row shows, as on ``ValidationError``: a
    ``summary`` line and up to three lines of ``description``."""

    model_config = ConfigDict(frozen=True)

    summary: str
    description: str


def counted(count: int | str, noun: str, plural: str) -> str:
    """``count`` with its noun: "1 repository", "3 repositories", "100+
    repositories"."""
    return f"{count} {noun if str(count) == '1' else plural}"


def fit_summary(prefix: str, name: str, suffix: str = "") -> str:
    """``prefix``, ``name`` and ``suffix``, with the name cut to fit a row's
    summary."""
    room: int = MAX_ROW_SUMMARY_LENGTH - len(prefix) - len(suffix)
    return f"{prefix}{shorten(name, room)}{suffix}"
