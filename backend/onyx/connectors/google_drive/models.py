from collections.abc import Callable
from enum import Enum
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_serializer,
    field_validator,
    model_validator,
)

from onyx.connectors.google_utils.shared_constants import (
    GoogleCredentialKind,
    GoogleDriveFileType,
)
from onyx.connectors.interfaces import ConnectorCheckpoint
from onyx.connectors.models import DocumentTypeLabel, ListingPayload
from onyx.utils.threadpool_concurrency import ThreadSafeDict, ThreadSafeSet


class GDriveMimeType(str, Enum):
    DOC = "application/vnd.google-apps.document"
    SPREADSHEET = "application/vnd.google-apps.spreadsheet"
    SPREADSHEET_OPEN_FORMAT = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    SPREADSHEET_MS_EXCEL = "application/vnd.ms-excel"
    PDF = "application/pdf"
    WORD_DOC = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    PPT = "application/vnd.google-apps.presentation"
    FORM = "application/vnd.google-apps.form"
    POWERPOINT = (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    )
    PLAIN_TEXT = "text/plain"
    MARKDOWN = "text/markdown"


class ImpersonationError(Exception):
    """Raised when the service account cannot impersonate a user."""

    def __init__(self, user_email: str, original: Exception) -> None:
        super().__init__(f"Cannot impersonate '{user_email}'")
        self.user_email = user_email
        self.original = original


class UserRemovedError(ImpersonationError):
    """Raised when the impersonation failure is confirmed to be a deleted/suspended user."""


def make_user_removal_checker(
    user_email: str,
    get_fresh_emails: Callable[[], list[str]] | None = None,
) -> Callable[[], bool]:
    """Return a callable that checks whether user_email was removed from the workspace.

    The Admin SDK callback is fired at most once regardless of how many times
    the returned callable is invoked.
    """
    checked = False
    user_removed = False

    def is_user_removed() -> bool:
        nonlocal checked, user_removed
        if not checked:
            checked = True
            if get_fresh_emails is not None:
                try:
                    user_removed = user_email not in get_fresh_emails()
                except Exception:
                    pass
        return user_removed

    return is_user_removed


class DriveBatchResult(BaseModel):
    """Files read in a batch request, and the errors of the reads that failed,
    keyed by the caller's key."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    files: dict[str, GoogleDriveFileType] = Field(default_factory=dict)
    errors: dict[str, Exception] = Field(default_factory=dict)


TOKEN_EXPIRATION_TIME = 3600


class RetrievedDriveFile(BaseModel):
    """
    Describes a file that has been retrieved from google drive.
    user_email is the email of the user that the file was retrieved
    by impersonating. If an error worthy of being reported is encountered,
    error should be set and later propagated as a ConnectorFailure.
    """

    drive_file: GoogleDriveFileType

    user_email: str

    parent_id: str | None = None

    error: Exception | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)


class DriveListingPayload(ListingPayload):
    retriever_email: str
    drive_file: dict[str, Any] | None = None
    reader_emails: list[str] = Field(default_factory=list)
    folder_path: list[str] | None = None


class ListingPartitionKind(str, Enum):
    """What one partition of the parallel listing lists."""

    SHARED_DRIVE = "shared_drive"
    MY_DRIVE = "my_drive"
    SHARED_WITH_USER = "shared_with_user"
    FOLDER_SUBTREE = "folder_subtree"


class ListingPartition(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: ListingPartitionKind
    key: str


class ListingShardKind(str, Enum):
    FILES = "files"
    FOLDERS = "folders"
    SUBTREE = "subtree"


class ListingShard(BaseModel):
    """One listing of a partition over the modifiedTime range [t0, t1), in
    whole milliseconds. The ranges of a partition's open shards do not
    overlap, and together they cover what is still to list."""

    id: int
    partition: ListingPartition
    principal: str
    kind: ListingShardKind = ListingShardKind.FILES
    t0: int
    t1: int
    page_token: str | None = None
    newest_ms: int | None = None
    exact: bool = True
    frontier_ms: int | None = None
    frontier_ids: list[str] = []
    # True when more files share the frontier time than the shard keeps ids
    # for. A page that starts at that time cannot split. A page that starts
    # later can, because it needs no ids.
    frontier_overflow: bool = False
    # False when a page had a file older than the frontier. A later page
    # then cannot split.
    in_order: bool = True
    kept_files: int = 0
    kept_since_ms: int | None = None
    skip_ids: list[str] = []
    owner_filter: str | None = None
    drive_filter: str | None = None
    shortcuts_only: bool = False
    open_end: bool = False
    folder_id: str | None = None
    shortcut_path: list[str] = []


class UnlistedParent(BaseModel):
    """A parent folder that no folder listing yielded, and who can try to
    read it. The first read is as the user who listed the child's shared
    drive, or as the owner of a My Drive child: that user can usually read
    the folder. Then each user who saw a child, in turn."""

    drive_id: str | None = None
    owner: str | None = None
    readers: list[int] = []


class DriveListingState(BaseModel):
    """Checkpoint of the parallel sharded listing (the service account flow).
    Its size follows the drives, the users and the open shards, not the
    files."""

    window_t0: int
    window_t1: int
    pending_partitions: list[ListingPartition] = []
    started_partitions: list[tuple[ListingPartition, str, bool]] = []
    shards: dict[int, ListingShard] = {}
    next_shard_id: int = 0
    # Coverage: drives (complete listings only) and owners whose listing has
    # begun. A copy of their files on another path is dropped.
    listed_drive_ids: set[str] = set()
    listed_owners: set[str] = set()
    concurrency_limit: int | None = None
    docs_by_type: dict[DocumentTypeLabel, int] = {}
    bytes_by_type: dict[DocumentTypeLabel, int] = {}
    open_end: bool = False
    folders_covered_by_drive: dict[str, str] = {}
    reader_emails: list[str] = []
    unresolved_parents: dict[str, UnlistedParent] = {}
    _reader_ids: dict[str, int] = PrivateAttr(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _readers_from_old_checkpoint(cls, data: Any) -> Any:
        """A checkpoint from before ``unresolved_parents`` kept the readers of
        each parent as emails, or as one email."""
        if not isinstance(data, dict) or "unresolved_parent_emails" not in data:
            return data
        data = dict(data)
        old: dict[str, str | list[str]] = data.pop("unresolved_parent_emails") or {}
        reader_emails: list[str] = list(data.get("reader_emails") or [])
        parents: dict[str, Any] = dict(data.get("unresolved_parents") or {})
        for parent_id, emails in old.items():
            readers: list[int] = []
            for email in [emails] if isinstance(emails, str) else emails:
                if email not in reader_emails:
                    reader_emails.append(email)
                readers.append(reader_emails.index(email))
            parents[parent_id] = UnlistedParent(readers=readers)
        data["reader_emails"] = reader_emails
        data["unresolved_parents"] = parents
        return data

    def add_parent_reader(
        self,
        parent_id: str,
        email: str,
        drive_id: str | None = None,
        owner: str | None = None,
    ) -> None:
        """Records ``email`` as a user who saw a child of the parent. The
        first child that names a drive or an owner sets the hint for the
        first read."""
        if len(self._reader_ids) != len(self.reader_emails):
            self._reader_ids = {
                reader: index for index, reader in enumerate(self.reader_emails)
            }
        reader_id = self._reader_ids.get(email)
        if reader_id is None:
            reader_id = len(self.reader_emails)
            self.reader_emails.append(email)
            self._reader_ids[email] = reader_id
        parent = self.unresolved_parents.setdefault(parent_id, UnlistedParent())
        if reader_id not in parent.readers:
            parent.readers.append(reader_id)
        if parent.drive_id is None and parent.owner is None:
            parent.drive_id = drive_id
            parent.owner = None if drive_id else owner

    def parent_reader_emails(self, parent: UnlistedParent) -> list[str]:
        return [self.reader_emails[reader_id] for reader_id in parent.readers]

    # Folder id -> the user who listed it, for folders yielded with no parent
    # because that user cannot see the parent. A later copy with the parent,
    # or a read after the listing, yields the folder again with it.
    parentless_folder_emails: dict[str, str] = {}
    folder_names: dict[str, tuple[str, str | None]] = {}
    drive_names: dict[str, str] = {}
    my_drive_root_ids: dict[str, str] = {}
    drive_member_emails: dict[str, list[str]] = {}

    @property
    def is_done(self) -> bool:
        return not self.pending_partitions and not self.shards

    @property
    def total_docs(self) -> int:
        return sum(self.docs_by_type.values())


class GoogleDriveCheckpoint(ConnectorCheckpoint):
    """The listing of one connector call. A checkpoint of the serial listing
    that came before parses with its old keys ignored, and the next call
    lists again from its window start."""

    retrieved_drive_file_ids: set[str] = set()

    drive_ids_to_retrieve: list[str] | None = None
    folder_ids_to_retrieve: list[str] | None = None

    user_emails: list[str] | None = None

    organizer_email_by_drive_id: dict[str, str] = {}

    incomplete_drive_ids: set[str] = set()

    # Users whose impersonation failed this run. Their files are not covered by
    # an owner pass, so other users' listings must not drop them.
    failed_impersonation_emails: set[str] = set()

    unreachable_target_ids: set[str] = set()

    denied_listing_emails: set[str] = set()

    listing: DriveListingState | None = None

    seen_hierarchy_node_raw_ids: ThreadSafeSet[str] = Field(
        default_factory=ThreadSafeSet
    )

    fully_walked_hierarchy_node_raw_ids: ThreadSafeSet[str] = Field(
        default_factory=ThreadSafeSet
    )

    failed_folder_ids_by_email: ThreadSafeDict[str, ThreadSafeSet[str]] = Field(
        default_factory=ThreadSafeDict
    )

    @field_serializer("seen_hierarchy_node_raw_ids")
    def serialize_seen_hierarchy(
        self, seen_hierarchy_node_raw_ids: ThreadSafeSet[str], _info: Any
    ) -> set[str]:
        return seen_hierarchy_node_raw_ids.copy()

    @field_serializer("fully_walked_hierarchy_node_raw_ids")
    def serialize_fully_walked_hierarchy(
        self, fully_walked_hierarchy_node_raw_ids: ThreadSafeSet[str], _info: Any
    ) -> set[str]:
        return fully_walked_hierarchy_node_raw_ids.copy()

    @field_validator("seen_hierarchy_node_raw_ids", mode="before")
    def validate_seen_hierarchy(cls, v: Any) -> ThreadSafeSet[str]:
        if isinstance(v, ThreadSafeSet):
            return v
        if isinstance(v, set):
            return ThreadSafeSet(v)
        if isinstance(v, list):
            return ThreadSafeSet(set(v))  # ty: ignore[invalid-return-type]
        return ThreadSafeSet()

    @field_validator("fully_walked_hierarchy_node_raw_ids", mode="before")
    def validate_fully_walked_hierarchy(cls, v: Any) -> ThreadSafeSet[str]:
        if isinstance(v, ThreadSafeSet):
            return v
        if isinstance(v, set):
            return ThreadSafeSet(v)
        if isinstance(v, list):
            return ThreadSafeSet(set(v))  # ty: ignore[invalid-return-type]
        return ThreadSafeSet()

    @field_serializer("failed_folder_ids_by_email")
    def serialize_failed_folder_ids_by_email(
        self,
        failed_folder_ids_by_email: ThreadSafeDict[str, ThreadSafeSet[str]],
        _info: Any,
    ) -> dict[str, set[str]]:
        return {
            k: inner.copy() for k, inner in failed_folder_ids_by_email.copy().items()
        }

    @field_validator("failed_folder_ids_by_email", mode="before")
    def validate_failed_folder_ids_by_email(
        cls, v: Any
    ) -> ThreadSafeDict[str, ThreadSafeSet[str]]:
        if isinstance(v, ThreadSafeDict):
            return v
        if isinstance(v, dict):
            return ThreadSafeDict(
                {k: ThreadSafeSet(set(vals)) for k, vals in v.items()}
            )
        return ThreadSafeDict()


class GoogleDriveAuth(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: GoogleCredentialKind
    primary_admin_email: str
    refreshed_credential_json: dict[str, str] | None = None


class GoogleDirectoryUser(BaseModel):
    is_admin: bool
    is_delegated_admin: bool


class GoogleSharedDrive(BaseModel):
    id: str
    name: str


class GoogleGroupMember(BaseModel):
    email: str | None
    type: str | None
