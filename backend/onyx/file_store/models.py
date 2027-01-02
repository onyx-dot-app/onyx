import base64
import threading
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Literal, NotRequired, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from typing_extensions import TypedDict  # noreorder

from onyx.configs.chat_configs import SESSION_FILE_NAME_MAX_CHARS
from onyx.configs.constants import FileOrigin
from onyx.db.enums import UserFileStatus
from onyx.prompts.chat_prompts import SESSION_FILE_LINE


class _LazyContent:
    """Own one loader and cache shared by copied file descriptors.

    Two threads racing on first access must not both call the loader: that
    would fetch the same bytes from object storage twice. The lock protects
    the shared cache, including reads through copies of the descriptor.
    """

    def __init__(self, loader: Callable[[], bytes]) -> None:
        self._loader: Callable[[], bytes] = loader
        self._lock: threading.Lock = threading.Lock()
        self._content: bytes | None = None

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        return self

    def read(self) -> bytes:
        with self._lock:
            if self._content is None:
                self._content = self._loader()
            return self._content

    @property
    def loaded(self) -> bool:
        return self._content is not None


class ModelImage(BaseModel):
    """The bytes that a model gets for an attached image, or why it gets none.
    Both are None when the file cannot be read."""

    model_config = ConfigDict(frozen=True)

    content: bytes | None = None
    # The sizes before and after, when `content` is a reduced copy.
    reduction: str | None = None
    problem: str | None = None


class SharedModelImages:
    """What a model gets for one attached image, by size. The copies of a
    descriptor share it, as they share `_LazyContent`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._images: dict[str, ModelImage] = {}

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        return self

    def get(self, size: str, load: Callable[[], ModelImage]) -> ModelImage:
        with self._lock:
            image = self._images.get(size)
            if image is None:
                image = self._images[size] = load()
            return image


def install_lazy_content_loader(
    instance: BaseModel, loader: Callable[[], bytes]
) -> None:
    """Attach shared resource ownership outside serialized descriptor fields.

    The model's __getattribute__ calls maybe_materialize_lazy_content when
    content is accessed. object.__setattr__ stores the resource in __dict__
    without adding a Pydantic field, so model_dump does not include it.
    """
    object.__setattr__(instance, "_lazy_content", _LazyContent(loader))


def maybe_materialize_lazy_content(instance: BaseModel) -> None:
    """Read shared content without copying loaders, locks, or cached bytes."""
    fields: dict[str, Any] = object.__getattribute__(instance, "__dict__")
    resource: object | None = fields.get("_lazy_content")
    if isinstance(resource, _LazyContent) and not fields.get(
        "_lazy_materialized", False
    ):
        BaseModel.__setattr__(instance, "content", resource.read())
        object.__setattr__(instance, "_lazy_materialized", True)


class ChatFileType(str, Enum):
    # Image types only contain the binary data
    IMAGE = "image"
    DOC = "document"
    # Plain text only contain the text
    PLAIN_TEXT = "plain_text"
    TABULAR = "tabular"
    # A tool output file with no text, such as audio: no reader decodes it.
    BINARY = "binary"

    def is_text_file(self) -> bool:
        return self in (
            ChatFileType.PLAIN_TEXT,
            ChatFileType.DOC,
            ChatFileType.TABULAR,
        )

    def use_metadata_only(self) -> bool:
        """File types where we can ignore the file content
        and only use the metadata."""
        return self == ChatFileType.TABULAR


class FileDescriptor(TypedDict):
    """NOTE: is a `TypedDict` so it can be used as a type hint for a JSONB column
    in Postgres"""

    id: str
    type: ChatFileType
    name: NotRequired[str | None]
    user_file_id: NotRequired[str | None]
    # A file that a tool returned, on the assistant message of its turn. Its
    # text is in the saved tool result, so it is never an attachment.
    tool_output: NotRequired[bool]


class UserFileMetadata(BaseModel):
    """Immutable file fields captured before concurrent content loading."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: UUID
    file_id: str
    name: str
    file_type: str
    token_count: int | None
    # SKIPPED files are kept but never indexed, so search cannot find them.
    status: UserFileStatus | None = None


class ChatFileInput(BaseModel):
    descriptor: FileDescriptor
    token_count: int
    content_pending: bool
    # False for SKIPPED user files, which search cannot find.
    indexed: bool = True


class InMemoryChatFile(BaseModel):
    file_id: str
    content: bytes
    file_type: ChatFileType
    filename: str | None = None

    @classmethod
    def lazy_from_descriptor(
        cls,
        *,
        file_id: str,
        file_type: "ChatFileType",
        filename: str | None,
        loader: Callable[[], bytes],
    ) -> "InMemoryChatFile":
        """Construct an instance whose ``content`` bytes are loaded only on
        first access.

        Eager construction (``InMemoryChatFile(file_id=..., content=...)``) is
        unchanged. Lazy instances start with ``content=b""`` and a stashed
        loader; the first read of ``.content`` invokes the loader and memoizes
        the result.
        """
        inst = cls(
            file_id=file_id,
            content=b"",
            file_type=file_type,
            filename=filename,
        )
        install_lazy_content_loader(inst, loader)
        return inst

    def __getattribute__(self, name: str):
        if name == "content":
            maybe_materialize_lazy_content(self)
        return object.__getattribute__(self, name)

    def to_base64(self) -> str:
        if self.file_type == ChatFileType.IMAGE:
            return base64.b64encode(self.content).decode()
        else:
            raise RuntimeError(
                "Should not be trying to convert a non-image file to base64"
            )

    def to_file_descriptor(self) -> FileDescriptor:
        return {
            "id": str(self.file_id),
            "type": self.file_type,
            "name": self.filename,
            "user_file_id": str(self.file_id) if self.file_id else None,
        }


class StoredFileFacts(BaseModel):
    """What decides the document a stored connector file gives, besides its
    id and its metadata entry."""

    model_config = ConfigDict(frozen=True)

    display_name: str
    file_type: str
    # None for files saved before uploads recorded a hash.
    content_sha256: str | None


class ArtifactText(BaseModel):
    """The text of a published file version (utils.py:get_or_extract_artifact_text),
    by page when its format has pages (extract_file_text.py:PagedText)."""

    pages: list[str]
    paged: bool
    truncated: bool


class ChatLoadedFile(InMemoryChatFile):
    content_text: str | None
    token_count: int
    content_pending: bool = False
    # False for SKIPPED user files, which search cannot find.
    indexed: bool = True

    def model_post_init(self, _context: Any) -> None:
        # Outside the fields, as the lazy content is: no dump includes it.
        object.__setattr__(self, "_model_images", SharedModelImages())

    @property
    def model_images(self) -> SharedModelImages:
        images: SharedModelImages = object.__getattribute__(self, "__dict__")[
            "_model_images"
        ]
        return images

    @property
    def content_loaded(self) -> bool:
        """Whether reading `content` needs no storage read."""
        lazy = object.__getattribute__(self, "__dict__").get("_lazy_content")
        return not isinstance(lazy, _LazyContent) or lazy.loaded

    @classmethod
    def lazy_loaded(
        cls,
        *,
        file_id: str,
        file_type: ChatFileType,
        filename: str | None,
        content_text: str | None,
        token_count: int,
        loader: Callable[[], bytes],
        content_pending: bool = False,
        indexed: bool = True,
    ) -> "ChatLoadedFile":
        """Keep supplied text and token counts; load bytes on first content access."""
        inst = cls(
            file_id=file_id,
            content=b"",
            file_type=file_type,
            filename=filename,
            content_text=content_text,
            token_count=token_count,
            content_pending=content_pending,
            indexed=indexed,
        )
        install_lazy_content_loader(inst, loader)
        return inst


class ContextFileMetadata(BaseModel):
    """Metadata for a context-injected file to enable citation support."""

    file_id: str
    filename: str
    file_content: str


class FileToolMetadata(BaseModel):
    """Lightweight metadata for exposing files to the FileReaderTool.

    Used when files cannot be loaded directly into context (project too large
    or persona-attached user_files without direct-load path). The LLM receives
    a listing of these so it knows which files it can read via ``read_file``.
    """

    file_id: str
    filename: str
    approx_char_count: int

    indexed: bool = True


class ExtractedContextFiles(BaseModel):
    """Result of attempting to load user files (from a project or persona) into context."""

    file_texts: list[str]
    image_files: list[ChatLoadedFile]
    use_as_search_filter: bool
    total_token_count: int
    # Full text and titles used to construct citations for injected files.
    file_metadata: list[ContextFileMetadata]
    uncapped_token_count: int | None
    file_metadata_for_tool: list[FileToolMetadata] = []


class PresignedRequest(BaseModel):
    """A short-lived request for one object and one method. The client needs
    no storage credentials."""

    model_config = ConfigDict(frozen=True)

    url: str
    method: Literal["GET", "PUT"]
    # The client must send these headers unchanged. The signature covers most
    # of them, so a changed or missing header fails the request.
    headers: dict[str, str]
    expires_at: datetime


class PresignedUpload(BaseModel):
    model_config = ConfigDict(frozen=True)

    pending_upload_id: str
    file_id: str
    request: PresignedRequest


class StoredObjectStat(BaseModel):
    size: int
    # Hex SHA-256, when the store keeps one for the object.
    sha256: str | None


class PendingPresignedUpload(BaseModel):
    """What finalize_presigned_upload checks the uploaded object against.
    Kept in the cache backend, so no file_record row exists before finalize."""

    file_id: str
    display_name: str | None
    file_origin: FileOrigin
    file_type: str
    bucket_name: str
    object_key: str
    size: int
    sha256: str


class SessionFileSource(str, Enum):
    CHAT = "chat"
    TOOL = "tool"
    PROJECT = "project"
    AGENT = "agent"


class SessionFile(BaseModel):
    """A file that a chat's agent can use. `file_id` is the ID that
    `GET /chat/file/{file_id}` accepts: the user file's ID, or the stored
    file's ID for a chat attachment without a user file."""

    model_config = ConfigDict(frozen=True)

    file_id: str
    filename: str
    source: SessionFileSource

    def prompt_line(self) -> str:
        # A name with line breaks would break the one-line format.
        filename = " ".join(self.filename.split())
        if len(filename) > SESSION_FILE_NAME_MAX_CHARS:
            filename = filename[: SESSION_FILE_NAME_MAX_CHARS - 1] + "…"
        return SESSION_FILE_LINE.format(
            file_id=self.file_id, filename=filename, source=self.source.value
        )
