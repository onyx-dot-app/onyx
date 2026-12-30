import copy
import itertools
import json
import os
import re
import sys
import time
import zlib
from collections import deque
from collections.abc import (
    Callable,
    Collection,
    Generator,
    Iterable,
    Iterator,
    Sequence,
)
from contextlib import closing
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple, cast
from urllib.parse import ParseResult, parse_qs, urlparse

from more_itertools import chunked
from typing_extensions import override

from onyx.cache.factory import get_cache_backend
from onyx.configs.app_configs import (
    GOOGLE_DRIVE_CONNECTOR_SIZE_THRESHOLD,
    GOOGLE_DRIVE_CONVERSION_WORKERS,
    INDEX_BATCH_SIZE,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
    InsufficientPermissionsError,
    UnexpectedValidationError,
)
from onyx.connectors.google_drive.constants import (
    DRIVE_FOLDER_TYPE,
    DRIVE_RESOURCE_KEY_FIELD,
)
from onyx.connectors.google_drive.doc_conversion import (
    _FALLBACK_BINARY_WEB_VIEW_LINK_TEMPLATE,
    _FALLBACK_WEB_VIEW_LINK_TEMPLATES,
    MAX_RETRIEVER_EMAILS,
    WEB_VIEW_LINK_KEY,
    LazyEmails,
    PermissionSyncContext,
    ReaderOrder,
    build_folder_path,
    build_slim_document,
    build_slim_document_stub,
    convert_drive_item_to_document,
    drive_file_size,
    drive_file_skip_reason,
    onyx_document_id_from_drive_file,
)
from onyx.connectors.google_drive.drive_access import (
    DriveMember,
    PrincipalType,
    internal_principals_of,
    list_drive_members,
    list_group_member_emails,
    select_drive_organizer,
)
from onyx.connectors.google_drive.file_retrieval import (
    PERMISSION_FULL_DESCRIPTION,
    DriveFileFieldType,
    get_external_access_for_folder,
    get_files_by_web_view_links_batch,
    get_folder_metadata,
    has_link_only_permission,
    owner_email,
)
from onyx.connectors.google_drive.models import (
    DriveBatchResult,
    DriveListingPayload,
    DriveListingState,
    GoogleDriveCheckpoint,
    ImpersonationError,
    ListingPartition,
    ListingPartitionKind,
    RetrievedDriveFile,
    UnlistedParent,
    make_user_removal_checker,
)
from onyx.connectors.google_drive.parallel_listing import (
    FolderTargetPlan,
    ParallelDriveLister,
    drive_document_type,
    extend_window,
    open_window_end,
    retry_transient,
    window_ms,
)
from onyx.connectors.google_drive.source_operations import (
    GOOGLE_CONNECTION_ERRORS,
    DriveCorpus,
    GoogleDriveHttpError,
    GoogleDriveRefreshError,
    GoogleDriveSourceOperations,
    attach_integration_token_source,
    attach_source_api_limiter,
    is_transient_google_error,
    read_template_content,
)
from onyx.connectors.google_utils.google_utils import (
    TRANSIENT_CONNECTION_ERRORS,
    get_file_owners,
)
from onyx.connectors.google_utils.shared_constants import (
    DB_CREDENTIALS_PRIMARY_ADMIN_KEY,
    MISSING_SCOPES_ERROR_STR,
    ONYX_SCOPE_INSTRUCTIONS,
    SLIM_BATCH_SIZE,
    GoogleCredentialKind,
    GoogleDriveFileType,
)
from onyx.connectors.interfaces import (
    CheckpointedConnectorWithPermSync,
    CheckpointedSlimConnector,
    CheckpointOutput,
    GenerateSlimDocumentOutput,
    NormalizationResult,
    PermissionRecheckConnector,
    Resolver,
    SecondsSinceUnixEpoch,
    SlimCheckpointOutput,
    SlimConnector,
    SlimConnectorWithPermSync,
    SourceApiLimiter,
)
from onyx.connectors.models import (
    ConnectorFailure,
    ConnectorMissingCredentialError,
    ConnectorStopSignal,
    Document,
    DocumentFailure,
    EntityFailure,
    HierarchyNode,
    ListingCounts,
    ResolveTarget,
    SlimDocument,
)
from onyx.connectors.personal_index.models import AccessResult, DocumentAccessCheck
from onyx.db.enums import CCPairRole, HierarchyNodeType
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder
from onyx.utils.threadpool_concurrency import (
    BoundedParallelRunner,
    ThreadSafeDict,
    ThreadSafeSet,
    run_functions_tuples_in_parallel,
)

if TYPE_CHECKING:
    # The token source reads the database; connector modules must not
    # import it at load time.
    from onyx.connectors.personal_index.token_source import IntegrationTokenSource

logger = setup_logger()
# TODO: Improve this by using the batch utility: https://googleapis.github.io/google-api-python-client/docs/batch.html
# All file retrievals could be batched and made at once

DRIVE_CONVERSION_BATCH_SIZE = 50
# Files converting at once. Each conversion makes one to three Drive calls
# (download or export, Docs API, permissions.list), so this sets the requests
# in flight. At up to CONNECTOR_MAX_EXTRACTED_TEXT_CHARS (~10 MB) a document,
# it also bounds resident documents. Against Google's latency, past 32 the
# conversions' parsing (one core, under the GIL) limits a run, not the calls.
DRIVE_CONVERSION_WORKERS: int = GOOGLE_DRIVE_CONVERSION_WORKERS
# Conversions submitted and not yet yielded. Waiting ones hold only metadata.
DRIVE_CONVERSION_MAX_IN_FLIGHT: int = 2 * DRIVE_CONVERSION_WORKERS
DRIVE_FETCH_WORKERS = 8

# Listed files read ahead of conversion so conversions spread over users. Each
# holds only metadata.
DRIVE_INTERLEAVE_LOOKAHEAD = 2000


# Upper bound on the dedup set. Drive file ids measure ~119 bytes per entry with
# deep_getsizeof, so this holds it near 95 MB, well under
# CHECKPOINT_SIZE_LIMIT_BYTES.
MAX_DEDUP_DRIVE_FILE_IDS = 800_000

_MAX_FOLDER_PATH_DEPTH = 50

_DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
_DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"

# Upper bound on the folder names a listing keeps in its checkpoint. An entry
# measures about 100 bytes, so this holds the map near 40 MB beside the dedup
# set, under CHECKPOINT_SIZE_LIMIT_BYTES. Past the cap, a file under a folder
# that is not in the map gets no stored path, and conversion builds it.
MAX_LISTED_FOLDER_NAMES = 400_000


def extract_str_list_from_comma_str(string: str | None) -> list[str]:
    if not string:
        return []
    return [s.strip() for s in string.split(",") if s.strip()]


def extract_ids_from_urls(urls: list[str]) -> list[str]:
    return [urlparse(url).path.strip("/").split("/")[-1] for url in urls]


def _extract_drive_file_id(parsed: ParseResult) -> str | None:
    """Extract the file id from a Drive/Docs URL.

    Covers `?id=<id>`, `/d/<id>/...`, and the multi-account `/u/<N>/d/<id>/...` form.
    """
    id_query_param = parse_qs(parsed.query).get("id", [None])[0]
    if id_query_param:
        return id_query_param

    path_parts = parsed.path.split("/")
    for i, part in enumerate(path_parts):
        if part == "d" and i + 1 < len(path_parts):
            return path_parts[i + 1]
    return None


def _candidate_document_ids_from_file_id(file_id: str) -> list[str]:
    """Every canonical Document.id a Drive file id could have been indexed under.

    A file id is globally unique, so at most one of the native Doc/Sheet/Slide forms
    and the uploaded-binary form is ever indexed; the caller matches whichever exists.
    """
    native_doc_links = [
        template.format(file_id)
        for template in _FALLBACK_WEB_VIEW_LINK_TEMPLATES.values()
    ]
    uploaded_binary_link = _FALLBACK_BINARY_WEB_VIEW_LINK_TEMPLATE.format(file_id)

    candidates: list[str] = []
    for link in [*native_doc_links, uploaded_binary_link]:
        doc_id = onyx_document_id_from_drive_file({WEB_VIEW_LINK_KEY: link}).rstrip("/")
        if doc_id not in candidates:
            candidates.append(doc_id)
    return candidates


def _clean_requested_drive_ids(
    requested_drive_ids: set[str],
    requested_folder_ids: set[str],
    all_drive_ids_available: set[str],
) -> tuple[list[str], list[str]]:
    invalid_requested_drive_ids = requested_drive_ids - all_drive_ids_available
    filtered_folder_ids = requested_folder_ids - all_drive_ids_available
    if invalid_requested_drive_ids:
        logger.warning(
            "Some shared drive IDs were not found. IDs: %s", invalid_requested_drive_ids
        )
        logger.warning("Checking for folder access instead...")
        filtered_folder_ids.update(invalid_requested_drive_ids)

    valid_requested_drive_ids = requested_drive_ids - invalid_requested_drive_ids
    return sorted(valid_requested_drive_ids), sorted(filtered_folder_ids)


# Folders one step of the read of unlisted parents reads, and the most nodes
# it holds before it yields them.
PARENT_READ_BATCH_SIZE = 500


class _FolderRead(NamedTuple):
    """The result of a read of one unlisted folder."""

    node: HierarchyNode | None
    parent_id: str | None
    reader: str | None
    drive_id: str | None


def _take[T](pending: dict[str, T], count: int) -> dict[str, T]:
    """Removes up to ``count`` entries from ``pending`` and returns them."""
    taken: dict[str, T] = {}
    for key in list(itertools.islice(pending, count)):
        taken[key] = pending.pop(key)
    return taken


def _rotated_readers(
    drive_file: GoogleDriveFileType, payload: DriveListingPayload
) -> list[str]:
    """The users who can read the file, starting at a place set by a hash of
    the file id. This spreads reads over the users with no shared state. The
    listing user stays in the list, so it is the fallback on 403/404."""
    readers = list(dict.fromkeys([*payload.reader_emails, payload.retriever_email]))
    start = zlib.crc32(str(drive_file.get("id", "")).encode()) % len(readers)
    rotated = readers[start:] + readers[:start]
    # Conversion tries at most MAX_RETRIEVER_EMAILS users. Keep the listing
    # user (and a slot for the admin) inside that limit.
    head = [r for r in rotated if r != payload.retriever_email]
    return head[: MAX_RETRIEVER_EMAILS - 2] + [payload.retriever_email]


_PERMISSION_FIELDS = f"id, {PERMISSION_FULL_DESCRIPTION}, permissionIds"


def _has_permission_fields(drive_file: GoogleDriveFileType) -> bool:
    return "permissions" in drive_file or "permissionIds" in drive_file


_PERMISSION_LIST_FIELDS = f"nextPageToken, {PERMISSION_FULL_DESCRIPTION}"


def _missing_permission_ids(
    permissions: Iterable[dict[str, Any]], permission_ids: Iterable[str]
) -> set[str]:
    return set(permission_ids) - {str(p.get("id")) for p in permissions}


def _has_every_permission(drive_file: GoogleDriveFileType) -> bool:
    """Whether the file's fields hold its permissions, one for each id the
    file lists. Drive can leave out `permissions`, or some of them, and give
    only their ids."""
    return _is_complete(drive_file, drive_file.get("permissions") or [])


def _is_complete(
    drive_file: GoogleDriveFileType, permissions: Iterable[dict[str, Any]]
) -> bool:
    """Whether ``permissions`` are all of the file's permissions: one for
    each id the file lists. A shared drive file always has the drive's
    members, so a read with no member permission is not complete. Converting
    it would leave out the drive's members."""
    permissions = list(permissions)
    if not permissions or _missing_permission_ids(
        permissions, drive_file.get("permissionIds") or []
    ):
        return False
    return not drive_file.get("driveId") or any(
        detail.get("permissionType") == "member"
        for permission in permissions
        for detail in permission.get("permissionDetails") or []
    )


def _permission_read_failure(
    target: ResolveTarget,
    drive_file: GoogleDriveFileType,
    error: Exception | None,
    readers: list[str],
) -> ConnectorFailure:
    """The failure of a file whose permissions could not all be read. The file
    is not indexed with less access than it has. A later attempt reads it
    again."""
    return ConnectorFailure(
        failed_document=DocumentFailure(
            document_id=target.document_id,
            document_link=drive_file.get(WEB_VIEW_LINK_KEY) or target.document_link,
            reader_hints=list(dict.fromkeys(readers)),
        ),
        failure_message=(
            f"Could not read every permission of {drive_file.get('name')}"
            + (f": {error}" if error is not None else "")
        ),
        exception=error,
    )


def _remember_folder_name(
    listing: DriveListingState, folder_id: str, name: str, parent_id: str | None
) -> None:
    """Keeps a listed folder's name and parent for the stub folder paths, up
    to MAX_LISTED_FOLDER_NAMES folders."""
    if (
        folder_id in listing.folder_names
        or len(listing.folder_names) < MAX_LISTED_FOLDER_NAMES
    ):
        listing.folder_names[folder_id] = (name, parent_id)


def _get_parent_id_from_file(drive_file: GoogleDriveFileType) -> str | None:
    """Extract the first parent ID from a drive file."""
    parents = drive_file.get("parents")
    if parents and len(parents) > 0:
        return parents[0]  # files have a unique parent
    return None


def _is_shared_drive_root(folder: GoogleDriveFileType) -> bool:
    """
    Check if a folder is a verified shared drive root.

    For shared drives, we can verify using driveId:
    - If driveId is set and folder_id == driveId AND no parents, it's the shared drive root
    - If driveId is set but folder_id != driveId with empty parents, it's a permission issue

    Returns True only for verified shared drive roots.
    """
    folder_id = folder.get("id")
    drive_id = folder.get("driveId")
    parents = folder.get("parents", [])

    # Must have no parents to be a root
    if parents:
        return False

    return bool(drive_id and folder_id == drive_id)


def _stop_or_report_progress(
    callback: IndexingHeartbeatInterface | None, tag: str
) -> None:
    """Raises on a stop signal, since a slim walk cut short reads as deletions."""
    if callback is None:
        return
    if callback.should_stop():
        raise RuntimeError(f"{tag}: Stop signal detected")
    callback.progress(tag, 1)


_FALLBACK_READERS_KEY_PREFIX = "google_drive_reindex_fallback_readers"
_MAX_REMEMBERED_FALLBACK_READERS = 200
_FALLBACK_READERS_TTL_SECONDS = 30 * 24 * 60 * 60


def _another_reader_may_read(error: Exception) -> bool:
    """Whether a failed read of a file can work as another user: the user
    was denied the file, or could not be impersonated."""
    if isinstance(error, GoogleDriveRefreshError):
        return True
    return isinstance(error, GoogleDriveHttpError) and error.access_denied


def _retrieval_failure(retrieved_file: RetrievedDriveFile) -> ConnectorFailure:
    logger.error(
        "retrieval failure, user: %s, parent drive/folder: %s, error: %s",
        retrieved_file.user_email,
        retrieved_file.parent_id,
        retrieved_file.error,
    )
    return ConnectorFailure(
        failed_entity=EntityFailure(
            entity_id=retrieved_file.drive_file.get("id", "drive_listing"),
        ),
        failure_message=(
            f"retrieval failure, user: {retrieved_file.user_email}, "
            f"parent drive/folder: {retrieved_file.parent_id}, "
            f"error: {retrieved_file.error}"
        ),
        exception=retrieved_file.error,
    )


def _count_listed_file(
    state: DriveListingState, drive_file: GoogleDriveFileType
) -> None:
    """Adds a file that passed the metadata check to the running count."""
    label = drive_document_type(drive_file.get("mimeType") or "")
    state.docs_by_type[label] = state.docs_by_type.get(label, 0) + 1
    size = drive_file_size(drive_file)
    if size is not None:
        state.bytes_by_type[label] = state.bytes_by_type.get(label, 0) + size


def _drop_listing_state(checkpoint: GoogleDriveCheckpoint) -> None:
    """Clears what a listing recorded, so the attempt lists again from its
    window start. Documents are keyed by id, so a file listed twice is
    stored once. The hierarchy nodes already sent stay recorded."""
    checkpoint.listing = None
    # The claims of the old listing would make the new one drop those files.
    checkpoint.retrieved_drive_file_ids = set()
    checkpoint.drive_ids_to_retrieve = None
    checkpoint.folder_ids_to_retrieve = None
    checkpoint.user_emails = None
    checkpoint.organizer_email_by_drive_id = {}
    checkpoint.incomplete_drive_ids = set()
    checkpoint.failed_impersonation_emails = set()
    checkpoint.unreachable_target_ids = set()
    checkpoint.denied_listing_emails = set()


def _listing_done(checkpoint: GoogleDriveCheckpoint) -> bool:
    return checkpoint.listing is not None and checkpoint.listing.is_done


def _converted(
    results: Iterable[Document | ConnectorFailure | None],
) -> Iterator[Document | ConnectorFailure]:
    """The conversion results to yield; None is a file with nothing to index."""
    return (result for result in results if result is not None)


def _interleave_by_user(
    files: Iterator[RetrievedDriveFile], lookahead: int
) -> Iterator[RetrievedDriveFile]:
    """The files of `files`, taken round-robin across their retriever users,
    reading at most `lookahead` files ahead.

    Partitions list one after another, each as one user. Taken in order, every
    conversion in flight acts as that one user and meets Google's per-user
    quotas (the Docs API allows 300 reads a minute per user) long before the
    project's. Interleaved, the conversions spread over the users of every
    partition listed so far. A connector call converts everything it lists
    before it returns, so the order does not change what the checkpoint
    records."""
    queues: dict[str, deque[RetrievedDriveFile]] = {}
    turns: deque[str] = deque()
    buffered = 0
    exhausted = False
    while True:
        while not exhausted and buffered < lookahead:
            retrieved_file = next(files, None)
            if retrieved_file is None:
                exhausted = True
                break
            queue = queues.get(retrieved_file.user_email)
            if queue is None:
                queue = queues[retrieved_file.user_email] = deque()
                turns.append(retrieved_file.user_email)
            queue.append(retrieved_file)
            buffered += 1
        if not turns:
            return
        user_email = turns.popleft()
        queue = queues[user_email]
        yield queue.popleft()
        buffered -= 1
        if queue:
            turns.append(user_email)
        else:
            del queues[user_email]


# The personal index re-check. Each socket operation of its batch request
# waits at most this long. The caller abandons the call after its own time
# budget; this bounds how long the abandoned thread keeps running.
_ACCESS_CHECK_TIMEOUT_SECONDS = 5.0
# A Drive file id. A document id whose id does not match is not checked.
_DRIVE_FILE_ID = re.compile(r"^[A-Za-z0-9_-]+$")
# 403 reasons of a token that lacks a scope.
_MISSING_SCOPE_REASONS = frozenset(
    {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}
)
# 403 reasons that say nothing about the one file: the Drive API is off in
# the project, the Workspace blocks the app, or a quota (not a rate limit).
_NOT_A_FILE_DENIAL_REASONS = frozenset(
    {
        "accessNotConfigured",
        "SERVICE_DISABLED",
        "domainPolicy",
        "dailyLimitExceeded",
        "quotaExceeded",
    }
)


def _drive_file_id_from_document_id(document_id: str) -> str | None:
    file_id = _extract_drive_file_id(urlparse(document_id))
    if file_id is None or not _DRIVE_FILE_ID.match(file_id):
        return None
    return file_id


def _raise_if_token_refused(error: Exception) -> None:
    """Raises the credential error for an error of a call with the user's
    token: Google refused the token (401, or a token that google-auth
    refused), or the token lacks a scope (403)."""
    if isinstance(error, GoogleDriveRefreshError):
        raise CredentialExpiredError(
            f"Google refused the user's access token: {error}"
        ) from error
    if not isinstance(error, GoogleDriveHttpError):
        return
    if error.status_code == 401:
        raise CredentialExpiredError(
            "Google refused the user's access token (401)."
        ) from error
    if error.status_code == 403 and _MISSING_SCOPE_REASONS.intersection(error.reasons):
        raise CredentialInvalidError(
            "The user's Google grant lacks a scope that the index needs."
        ) from error


def _file_access_result(error: Exception) -> AccessResult:
    """The re-check answer for a file whose files.get failed. A refused
    token raises a credential error: it says nothing about the file."""
    _raise_if_token_refused(error)
    if not isinstance(error, GoogleDriveHttpError):
        return AccessResult.UNKNOWN
    if error.rate_limited or error.status_code >= 500:
        return AccessResult.UNKNOWN
    if error.status_code == 404:
        return AccessResult.REVOKED
    # A 403 with no reason says nothing about the file: UNKNOWN still drops
    # the chunk, but does not start the revoke task.
    if (
        error.status_code == 403
        and error.reasons
        and not _NOT_A_FILE_DENIAL_REASONS.intersection(error.reasons)
    ):
        return AccessResult.REVOKED
    return AccessResult.UNKNOWN


class UnreachableTargetsError(RuntimeError):
    """A requested drive or folder could not be listed by anyone."""


class GoogleDriveConnector(
    SlimConnector,
    SlimConnectorWithPermSync,
    CheckpointedSlimConnector[GoogleDriveCheckpoint],
    CheckpointedConnectorWithPermSync[GoogleDriveCheckpoint],
    Resolver,
    PermissionRecheckConnector,
):
    slim_listing_honors_indexing_start = True
    listing_payload_type = DriveListingPayload

    # Personal index. drive.readonly covers the metadata, the downloads and
    # exports, and the Docs and Forms API reads. It is a restricted scope.
    personal_index_scopes: ClassVar[tuple[str, ...]] = (_DRIVE_READONLY_SCOPE,)
    # Drive shows every reader of a file the same content.
    same_content_for_every_reader: ClassVar[bool] = True
    # Google caps a batch request at 100 calls.
    recheck_batch_size: ClassVar[int] = 100
    # With an admin content credential on the template, a user pair only
    # lists the files that the user's token sees: My Drive, shared with me,
    # and the shared drives that the user is a member of.
    supports_listing_only: ClassVar[bool] = True

    @classmethod
    def personal_index_scope_covers(cls, granted: str, needed: str) -> bool:
        # The full drive scope gives all that drive.readonly gives.
        return granted == needed or (
            granted == _DRIVE_SCOPE and needed == _DRIVE_READONLY_SCOPE
        )

    def __init__(
        self,
        include_shared_drives: bool = False,
        include_my_drives: bool = False,
        include_files_shared_with_me: bool = False,
        shared_drive_urls: str | None = None,
        my_drive_emails: str | None = None,
        shared_folder_urls: str | None = None,
        specific_user_emails: str | None = None,
        exclude_domain_link_only: bool = False,
        batch_size: int = INDEX_BATCH_SIZE,  # noqa: ARG002
        # Read by capability checks only; the kind comes from the credential.
        credential_kind: GoogleCredentialKind | None = None,  # noqa: ARG002
        folder_paths: list[str] | None = None,
        include_shared: bool | None = None,
        follow_shortcuts: bool | None = None,
        only_org_public: bool | None = None,
        continue_on_failure: bool | None = None,
    ) -> None:
        if folder_paths is not None:
            logger.warning(
                "The 'folder_paths' parameter is deprecated. Use 'shared_folder_urls' instead."
            )
        if include_shared is not None:
            logger.warning(
                "The 'include_shared' parameter is deprecated. Use 'include_files_shared_with_me' instead."
            )
        if follow_shortcuts is not None:
            logger.warning("The 'follow_shortcuts' parameter is deprecated.")
        if only_org_public is not None:
            logger.warning("The 'only_org_public' parameter is deprecated.")
        if continue_on_failure is not None:
            logger.warning("The 'continue_on_failure' parameter is deprecated.")

        if not any(
            (
                include_shared_drives,
                include_my_drives,
                include_files_shared_with_me,
                shared_folder_urls,
                my_drive_emails,
                shared_drive_urls,
            )
        ):
            raise ConnectorValidationError(
                "Nothing to index. Please specify at least one of the following: "
                "include_shared_drives, include_my_drives, include_files_shared_with_me, "
                "shared_folder_urls, or my_drive_emails"
            )

        specific_requests_made = False
        if bool(shared_drive_urls) or bool(my_drive_emails) or bool(shared_folder_urls):
            specific_requests_made = True
        self.specific_requests_made = specific_requests_made

        self.include_files_shared_with_me = (
            False if specific_requests_made else include_files_shared_with_me
        )
        self.include_my_drives = False if specific_requests_made else include_my_drives
        self.include_shared_drives = (
            False if specific_requests_made else include_shared_drives
        )

        shared_drive_url_list = extract_str_list_from_comma_str(shared_drive_urls)
        self._requested_shared_drive_ids = set(
            extract_ids_from_urls(shared_drive_url_list)
        )

        self._requested_my_drive_emails = set(
            extract_str_list_from_comma_str(my_drive_emails)
        )

        shared_folder_url_list = extract_str_list_from_comma_str(shared_folder_urls)
        self._requested_folder_ids = set(extract_ids_from_urls(shared_folder_url_list))
        self._specific_user_emails = extract_str_list_from_comma_str(
            specific_user_emails
        )
        self.exclude_domain_link_only = exclude_domain_link_only

        self._primary_admin_email: str | None = None
        # A pair of a personal index template (set_personal_index_role).
        self._template_pair = False

        self._ops: GoogleDriveSourceOperations | None = None
        self._is_service_account = False
        # Personal index: the user's token. Set in place of load_credentials.
        self._integration_token_source: IntegrationTokenSource | None = None

        # Cache of known My Drive root IDs (user_email -> root_id)
        # Used to verify if a folder with no parents is actually a My Drive root
        # Thread-safe because multiple impersonation threads access this concurrently
        self._my_drive_root_id_cache: ThreadSafeDict[str, str] = ThreadSafeDict()
        # Shared drive id -> every in-domain user member, read only when the
        # members the listing stored cannot read the drive. Not checkpointed.
        self._all_drive_member_emails: ThreadSafeDict[str, list[str]] = ThreadSafeDict()

        self.allow_images = False

        self.size_threshold = GOOGLE_DRIVE_CONNECTOR_SIZE_THRESHOLD

    @override
    def set_source_api_limiter(self, limiter: SourceApiLimiter) -> None:
        self.source_api_limiter = limiter
        if self._ops is not None:
            attach_source_api_limiter(self._ops, limiter)

    def set_allow_images(self, value: bool) -> None:
        self.allow_images = value

    @property
    def primary_admin_email(self) -> str:
        """The admin of a credential, or the user of an OAuth credential or a
        personal index token. A token's user is read from Drive at the first
        use, so a re-check makes no extra call."""
        if (
            self._primary_admin_email is None
            and self._integration_token_source is not None
        ):
            self._primary_admin_email = self.ops.authenticate().primary_admin_email
        if self._primary_admin_email is None:
            raise RuntimeError(
                "Primary admin email missing, should not call this property before calling load_credentials"
            )
        return self._primary_admin_email

    @property
    def google_domain(self) -> str:
        return self.primary_admin_email.split("@")[-1]

    def _credentials_missing(self) -> bool:
        return self._ops is None or (
            self._primary_admin_email is None and self._integration_token_source is None
        )

    @property
    def ops(self) -> GoogleDriveSourceOperations:
        if self._ops is None:
            raise RuntimeError(
                "Source operations missing, should not call this property before calling load_credentials"
            )
        return self._ops

    @property
    def is_service_account(self) -> bool:
        return self._is_service_account

    @classmethod
    @override
    def normalize_url(cls, url: str) -> NormalizationResult:
        """Normalize a Google Drive URL to candidate Document.id values.

        The pasted URL often doesn't encode the file's type, so the canonical
        Document.id could take any of several forms; emit them all as candidates and
        let resolution match whichever is indexed. `normalized_url` is a single best
        guess for callers that don't consult the candidate list.
        """
        parsed = urlparse(url)
        netloc = parsed.netloc.lower()

        if not netloc.startswith(("docs.google.com", "drive.google.com")):
            return NormalizationResult(normalized_url=None, use_default=False)

        file_id = _extract_drive_file_id(parsed)
        if not file_id:
            return NormalizationResult(normalized_url=None, use_default=False)

        # Best guess: keep the pasted URL's type if it has one; a ?id= link has none.
        if parse_qs(parsed.query).get("id"):
            normalized = onyx_document_id_from_drive_file(
                {
                    WEB_VIEW_LINK_KEY: _FALLBACK_BINARY_WEB_VIEW_LINK_TEMPLATE.format(
                        file_id
                    )
                }
            ).rstrip("/")
        else:
            normalized = onyx_document_id_from_drive_file(
                {WEB_VIEW_LINK_KEY: url, "id": file_id}
            ).rstrip("/")
        return NormalizationResult(
            normalized_url=normalized,
            candidate_document_ids=_candidate_document_ids_from_file_id(file_id),
        )

    # TODO: ensure returned new_creds_dict is actually persisted when this is called?
    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, str] | None:
        try:
            self._primary_admin_email = credentials[DB_CREDENTIALS_PRIMARY_ADMIN_KEY]
        except KeyError:
            raise ValueError("Credentials json missing primary admin key")

        self._ops = GoogleDriveSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.GOOGLE_DRIVE.value, credentials
            )
        )
        if self.source_api_limiter is not None:
            attach_source_api_limiter(self._ops, self.source_api_limiter)
        if self._template_pair:
            read_template_content(self._ops)
        auth = self._ops.authenticate()
        self._is_service_account = auth.kind == GoogleCredentialKind.SERVICE_ACCOUNT

        # Service account connectors don't have a specific setting determining whether
        # to include "shared with me" for each user, so we default to true unless the connector
        # is in specific folders/drives mode. Shared files are listed only for users whose My Drive
        # is listed, so this does nothing if the connector is set to only index shared drives.
        if self._is_service_account and not self.specific_requests_made:
            self.include_files_shared_with_me = True

        return auth.refreshed_credential_json

    @override
    def set_personal_index_role(self, role: CCPairRole) -> None:
        """A template pair reads what every reader of a file sees. The
        CONTENT pair runs on an admin credential, which can be an editor:
        without this it would store the suggested edits of a Google Doc,
        which a viewer does not see."""
        self._template_pair = role in (CCPairRole.USER, CCPairRole.CONTENT)
        if self._template_pair and self._ops is not None:
            read_template_content(self._ops)

    @override
    def personal_index_workspace(self) -> str | None:
        """The Google Workspace domain of the credential's admin, or of the
        user of a sign-in. A user of another domain lists nothing that the
        content pair indexed."""
        return self.google_domain.lower()

    @override
    def set_integration_token_source(
        self, token_source: "IntegrationTokenSource"
    ) -> None:
        """Personal index: run as the user of the token, in place of
        load_credentials. The gateway gets an OAuth credential that reads the
        token from the source, so the connector lists, downloads and checks
        only what the user can see, and never impersonates."""
        self._integration_token_source = token_source
        self._primary_admin_email = None
        self._is_service_account = False
        self._ops = GoogleDriveSourceOperations(
            # Never read: the token source replaces the credential.
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.GOOGLE_DRIVE.value, {}
            )
        )
        attach_integration_token_source(self._ops, token_source)
        if self.source_api_limiter is not None:
            attach_source_api_limiter(self._ops, self.source_api_limiter)

    @override
    def check_document_access(
        self,
        checks: Sequence[DocumentAccessCheck],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        """One batched files.get per recheck_batch_size files, as the user. A
        document id with no Drive file id stays UNKNOWN."""
        results = dict.fromkeys(
            (check.document_id for check in checks), AccessResult.UNKNOWN
        )
        document_ids_by_file_id: dict[str, list[str]] = {}
        for check in checks:
            file_id = _drive_file_id_from_document_id(check.document_id)
            if file_id is None:
                logger.warning(
                    "No Drive file id in document id %s; its access is unknown.",
                    check.document_id,
                )
                continue
            document_ids_by_file_id.setdefault(file_id, []).append(check.document_id)
        for file_id, result in self._check_files_access(
            list(document_ids_by_file_id), deadline_monotonic
        ).items():
            for document_id in document_ids_by_file_id[file_id]:
                results[document_id] = result
        return results

    @override
    def check_hierarchy_node_access(
        self,
        raw_node_ids: Sequence[str],
        *,
        deadline_monotonic: float | None = None,
    ) -> dict[str, AccessResult]:
        """A Drive node's raw id is its folder's file id (a shared drive's
        root folder has the drive's id), so folders take the same check as
        files."""
        results = dict.fromkeys(raw_node_ids, AccessResult.UNKNOWN)
        file_ids = [node_id for node_id in results if _DRIVE_FILE_ID.match(node_id)]
        results.update(self._check_files_access(file_ids, deadline_monotonic))
        return results

    def _check_files_access(
        self, file_ids: list[str], deadline_monotonic: float | None
    ) -> dict[str, AccessResult]:
        """GRANTED for a file the user can read and that is not in the trash.
        REVOKED for a 404, or a 403 about the file. UNKNOWN for a rate limit,
        a server error, a timeout or a lost connection, and for the batches
        left at ``deadline_monotonic``. A refused token raises
        CredentialExpiredError or CredentialInvalidError."""
        if self._integration_token_source is None:
            raise RuntimeError(
                "The access check runs on a personal index token: call "
                "set_integration_token_source first."
            )
        results: dict[str, AccessResult] = {}
        for batch in chunked(file_ids, self.recheck_batch_size):
            if (
                deadline_monotonic is not None
                and time.monotonic() >= deadline_monotonic
            ):
                break
            try:
                answer = self.ops.check_files_access(
                    file_ids=batch, timeout_seconds=_ACCESS_CHECK_TIMEOUT_SECONDS
                )
            except (CredentialExpiredError, CredentialInvalidError):
                raise
            except Exception as error:
                _raise_if_token_refused(error)
                logger.warning(
                    "The Drive access check of %s files failed: %s", len(batch), error
                )
                results.update(dict.fromkeys(batch, AccessResult.UNKNOWN))
                continue
            for file_id in batch:
                drive_file = answer.files.get(file_id)
                error = answer.errors.get(file_id)
                if drive_file is not None:
                    results[file_id] = (
                        AccessResult.REVOKED
                        if drive_file.get("trashed")
                        else AccessResult.GRANTED
                    )
                elif error is not None:
                    results[file_id] = _file_access_result(error)
                else:
                    results[file_id] = AccessResult.UNKNOWN
        return results

    def _get_all_user_emails(self) -> list[str]:
        if self._integration_token_source is not None:
            # A personal index token acts only as its user.
            return [self.primary_admin_email]
        if self._specific_user_emails:
            return self._specific_user_emails

        user_emails = [self.primary_admin_email]

        # Only fetch additional users if using service account
        if not self._is_service_account:
            return user_emails

        # Get admins first since they're more likely to have access to most files
        for is_admin in [True, False]:
            query = "isAdmin=true" if is_admin else "isAdmin=false"
            for email in self.ops.list_user_emails(query=query):
                if email not in user_emails:
                    user_emails.append(email)
        return user_emails

    def _get_my_drive_root_id(self, user_email: str) -> str | None:
        """
        Get the My Drive root folder ID for a user.

        Uses a cache to avoid repeated API calls. Returns None if the user
        doesn't have access to Drive APIs or the call fails.
        """
        if user_email in self._my_drive_root_id_cache:
            return self._my_drive_root_id_cache[user_email]

        try:
            root_id = self.ops.get_root_folder_id(user_email=user_email)
            self._my_drive_root_id_cache[user_email] = root_id
            return root_id
        except Exception:
            return None

    def _is_my_drive_root(
        self, folder: GoogleDriveFileType, retriever_email: str
    ) -> bool:
        """
        Check if a folder is a My Drive root.

        For My Drive folders (no driveId), we verify by comparing the folder ID
        to the actual My Drive root ID obtained via files().get(fileId='root').
        """
        folder_id = folder.get("id")
        drive_id = folder.get("driveId")
        parents = folder.get("parents", [])

        if parents:
            return False

        if drive_id:
            return False

        root_id = self._get_my_drive_root_id(retriever_email)
        if root_id and folder_id == root_id:
            return True

        admin_root_id = self._get_my_drive_root_id(self.primary_admin_email)
        if admin_root_id and folder_id == admin_root_id:
            return True

        return False

    def _folder_node(
        self,
        folder: GoogleDriveFileType,
        permission_sync_context: PermissionSyncContext | None,
        raw_id: str | None = None,
        reader_email: str | None = None,
    ) -> HierarchyNode:
        """``reader_email`` is a user who can see the folder. Its permissions
        are read as that user, then as the admin."""
        external_access = (
            get_external_access_for_folder(
                folder,
                permission_sync_context.google_domain,
                self.ops,
                reader_email or self.primary_admin_email,
                self.primary_admin_email,
            )
            if permission_sync_context
            else None
        )
        return HierarchyNode(
            raw_node_id=raw_id or folder["id"],
            raw_parent_id=_get_parent_id_from_file(folder),
            display_name=folder.get("name", "Unknown Folder"),
            link=folder.get("webViewLink"),
            node_type=HierarchyNodeType.FOLDER,
            external_access=external_access,
        )

    def _listed_folder_node(
        self,
        folder: RetrievedDriveFile,
        permission_sync_context: PermissionSyncContext | None,
    ) -> HierarchyNode:
        """The node of a listed folder. Without a permission sync context, the
        node has no access value, so the stored access stays. A listing
        without permissions gives no permission ids: they are read as the
        user who listed the folder. If that read fails, the node also has no
        access value: an unread access is never written as no access."""
        drive_file = folder.drive_file
        if permission_sync_context is not None and "permissionIds" not in drive_file:
            try:
                fields = self.ops.get_file(
                    user_email=folder.user_email,
                    file_id=drive_file["id"],
                    fields="id, permissionIds",
                )
            except Exception as e:
                logger.warning(
                    "Could not read the permissions of folder %s: %s",
                    drive_file.get("id"),
                    e,
                )
                fields = None
            if fields is None:
                return self._folder_node(drive_file, None)
            drive_file = {
                **drive_file,
                "permissionIds": fields.get("permissionIds") or [],
            }
        return self._folder_node(
            drive_file, permission_sync_context, reader_email=folder.user_email
        )

    def _get_folder_metadata(
        self,
        folder_id: str,
        retriever_email: str,
        field_type: DriveFileFieldType,
        failed_folder_ids_by_email: (
            ThreadSafeDict[str, ThreadSafeSet[str]] | None
        ) = None,
    ) -> GoogleDriveFileType | None:
        """
        Fetch metadata for a folder by ID.

        Important: When a user has access to a shared folder but NOT its parent,
        the Google Drive API returns the folder metadata WITHOUT the parent info.
        To handle this, if the retriever gets a folder without parents, we also
        try with admin who may have better access and can see the parent chain.
        """
        best_folder: GoogleDriveFileType | None = None

        for email in {retriever_email, self.primary_admin_email}:
            failed_ids = (
                failed_folder_ids_by_email.get(email)
                if failed_folder_ids_by_email
                else None
            )
            if failed_ids and folder_id in failed_ids:
                continue

            folder = retry_transient(get_folder_metadata)(
                self.ops, email, folder_id, field_type
            )

            if not folder:
                logger.debug("Failed to fetch folder %s using %s", folder_id, email)
                continue

            logger.debug("Successfully fetched folder %s using %s", folder_id, email)

            if folder.get("parents"):
                return folder

            # Folder has no parents - could be a root OR user lacks access to parent
            # Keep this as a fallback but try admin to see if they can see parents
            if failed_folder_ids_by_email is not None:
                failed_folder_ids_by_email.setdefault(email, ThreadSafeSet()).add(
                    folder_id
                )
                logger.debug(
                    "Folder %s has no parents for %s; later walks skip it",
                    folder_id,
                    email,
                )
            if best_folder is None:
                best_folder = folder
                logger.debug(
                    "Folder %s has no parents when fetched by %s, will try admin to check for parent access",
                    folder_id,
                    email,
                )

        if best_folder:
            logger.debug(
                "Successfully fetched folder %s but no parents found", folder_id
            )
            return best_folder

        logger.debug(
            "All attempts failed to fetch folder %s (tried %s and %s)",
            folder_id,
            retriever_email,
            self.primary_admin_email,
        )
        return None

    def _get_shared_drive_name(
        self, drive_id: str, reader_emails: Iterable[str]
    ) -> str | None:
        """The name of a shared drive, read as each user in order and then as
        the admin. None when no user can see the drive."""
        for email in ReaderOrder(reader_emails, [self.primary_admin_email]):
            name = self.ops.get_shared_drive_name(user_email=email, drive_id=drive_id)
            if name:
                return name
        return None

    def _domain_user_emails(self, members: Iterable[DriveMember]) -> list[str]:
        return [
            member.email
            for member in members
            if member.principal_type is PrincipalType.USER
            and member.email
            and member.email.split("@")[-1].lower() == self.google_domain.lower()
        ]

    def _drive_member_emails(self, drive_id: str) -> list[str]:
        """Every in-domain user member of a shared drive, read one time for
        each connector. A failed read is not kept, so a later call reads
        again."""
        emails = self._all_drive_member_emails.get(drive_id)
        if emails is not None:
            return emails
        try:
            members = list_drive_members(self.ops, drive_id)
        except GoogleDriveHttpError as error:
            # Only a denial means "no members to try". A rate limit or a
            # server error raises, or the files would go to weaker readers.
            if not error.access_denied:
                raise
            logger.warning("Cannot read members of drive %s: %s", drive_id, error)
            return []
        emails = self._domain_user_emails(members)
        self._all_drive_member_emails[drive_id] = emails
        return emails

    def _drive_readers(
        self,
        drive_id: str,
        first: Sequence[str],
        last: Sequence[str],
        checkpoint: GoogleDriveCheckpoint | None,
    ) -> ReaderOrder:
        """Who reads a shared drive's name or folders, in order: ``first``,
        then the drive's other members, then ``last`` and the admin. The
        full member list is read from the API only when each user in
        ``first`` fails, because the listing stores at most
        MAX_RETRIEVER_EMAILS members."""
        if not self.is_service_account:
            return ReaderOrder(last, [self.primary_admin_email])

        def more_members() -> list[str]:
            return [
                email
                for email in self._drive_member_emails(drive_id)
                if self._may_impersonate(email, checkpoint)
            ]

        return ReaderOrder(
            first, LazyEmails(more_members), last, [self.primary_admin_email]
        )

    def _listing_drive_readers(
        self,
        checkpoint: GoogleDriveCheckpoint,
        drive_id: str,
        lister_emails: Sequence[str],
    ) -> ReaderOrder:
        """`_drive_readers` during a listing: the drive's organizer and the
        members the listing stored come first, and the users who listed the
        file last. Those users can have the file by a share and not see the
        drive."""
        first: list[str] = []
        if self.is_service_account:
            organizer = checkpoint.organizer_email_by_drive_id.get(drive_id)
            if organizer is not None:
                first.append(organizer)
            if checkpoint.listing is not None:
                first.extend(
                    member
                    for member in checkpoint.listing.drive_member_emails.get(
                        drive_id, []
                    )
                    if self._may_impersonate(member, checkpoint)
                )
        return self._drive_readers(drive_id, first, lister_emails, checkpoint)

    def _read_hidden_parent(
        self, checkpoint: GoogleDriveCheckpoint, retrieved_file: RetrievedDriveFile
    ) -> None:
        """A shared drive file listed with no parent: the user who listed it
        cannot see its folder, for example a user who got the file by a
        share. Reads the parent as users who can see the drive and puts it
        in the file, so the file's folder path does not change with the
        listing that claimed the file first. The file keeps no parent when
        no user can read one."""
        drive_file = retrieved_file.drive_file
        drive_id = drive_file.get("driveId")
        file_id = drive_file.get("id")
        if (
            not drive_id
            or not isinstance(file_id, str)
            or _get_parent_id_from_file(drive_file)
            or drive_file.get("mimeType") == DRIVE_FOLDER_TYPE
        ):
            return
        lister = retrieved_file.user_email
        for email in self._listing_drive_readers(checkpoint, drive_id, [lister]):
            if email == lister:
                continue
            try:
                read = self.ops.get_file(
                    user_email=email,
                    file_id=file_id,
                    fields="parents",
                    resource_key=drive_file.get(DRIVE_RESOURCE_KEY_FIELD),
                )
            except GoogleDriveHttpError as error:
                # get_file answers None for a denial. A rate limit or a
                # server error that outlasted the retries raises.
                if not error.access_denied:
                    raise
                logger.warning(
                    "Cannot read the parent of Drive file %s as %s: %s",
                    file_id,
                    email,
                    error,
                )
                continue
            parents = (read or {}).get("parents")
            if parents:
                drive_file["parents"] = parents
                return

    def get_all_drive_ids(self) -> set[str]:
        return self._get_all_drives_for_user(self.primary_admin_email)

    def _get_all_drives_for_user(self, user_email: str) -> set[str]:
        logger.info(
            "Getting all drives for user %s with service account: %s",
            user_email,
            self._is_service_account,
        )
        all_drive_ids: set[str] = set(
            self.ops.list_drives(
                user_email=user_email,
                use_domain_admin_access=self._is_service_account,
            )
        )

        if not all_drive_ids:
            logger.warning(
                "No drives found even though indexing shared drives was requested."
            )

        return all_drive_ids

    def _run_inventory(self, checkpoint: GoogleDriveCheckpoint) -> None:
        checkpoint.user_emails = self._get_all_user_emails()
        drive_ids, folder_ids = self._compute_retrieval_ids()
        checkpoint.drive_ids_to_retrieve = drive_ids
        checkpoint.folder_ids_to_retrieve = folder_ids
        logger.info(
            "Listing inventory: %s users, %s drives, %s folders",
            len(checkpoint.user_emails),
            len(drive_ids),
            len(folder_ids),
        )

    def _choose_drive_principal(
        self,
        drive_id: str,
        checkpoint: GoogleDriveCheckpoint,
        busy: Collection[str] = (),
    ) -> tuple[str | None, bool]:
        """The email to list a drive as, and whether its listing is complete.
        Members in ``busy`` already list another drive, so they come last."""
        try:
            members = list_drive_members(self.ops, drive_id)
        except GoogleDriveHttpError as error:
            # Only a denial means "fall back"; a server error must fail the
            # run, or a prune would delete the drive's documents.
            if not error.access_denied:
                raise
            logger.warning("Cannot read members of drive %s: %s", drive_id, error)
            members = []
        if checkpoint.listing is not None:
            checkpoint.listing.drive_member_emails[drive_id] = self._domain_user_emails(
                members
            )[:MAX_RETRIEVER_EMAILS]

        def _can_list(email: str) -> bool:
            if not self._may_impersonate(email, checkpoint):
                return False
            return self.ops.can_list_drive(user_email=email, drive_id=drive_id)

        choice = select_drive_organizer(
            drive_id=drive_id,
            members=members,
            google_domain=self.google_domain,
            expand_group=self._expand_group,
            can_list_drive=_can_list,
            busy=busy,
        )
        if choice.email is not None:
            return choice.email, choice.complete

        # Membership was unreadable or names nobody we can impersonate. The
        # admin may still be able to list it, so try it.
        if _can_list(self.primary_admin_email):
            logger.warning(
                "Drive %s: no impersonable member; listing as the admin. "
                "Limited-access folders may be missed.",
                drive_id,
            )
            return self.primary_admin_email, False
        logger.warning("Drive %s: no principal can list it; skipping.", drive_id)
        return None, False

    def _expand_group(self, group_email: str) -> list[str]:
        return list_group_member_emails(self.ops, group_email)

    def _find_target_viewer(
        self, target_id: str, checkpoint: GoogleDriveCheckpoint
    ) -> tuple[str, GoogleDriveFileType] | None:
        candidates = [self.primary_admin_email, *(checkpoint.user_emails or [])]
        seen: set[str] = set()
        for email in candidates:
            if email in seen or not self._may_impersonate(email, checkpoint):
                continue
            seen.add(email)
            metadata = self.ops.probe_target(user_email=email, target_id=target_id)
            if metadata is not None:
                return email, metadata
        return None

    def _target_principals(
        self,
        target_id: str,
        viewer: str,
        metadata: GoogleDriveFileType,
        checkpoint: GoogleDriveCheckpoint,
    ) -> list[str]:
        drive_id = metadata.get("driveId")
        if drive_id:
            email, _complete = self._choose_drive_principal(drive_id, checkpoint)
            if email is not None:
                return [email]
        else:
            owner = owner_email(metadata)
            if (
                owner is not None
                and owner.endswith(f"@{self.google_domain.lower()}")
                and self._may_impersonate(owner, checkpoint)
            ):
                return [owner]

        logger.info(
            "Requested target %s has no guaranteed principal; crawling it as "
            "each in-domain user on its permission list (best effort).",
            target_id,
        )
        principals = internal_principals_of(
            self.ops,
            viewer,
            target_id,
            self.google_domain,
            self._expand_group,
        )
        if principals is None:
            principals = list(checkpoint.user_emails or [])
        return sorted(
            email
            for email in set(principals) | {viewer}
            if self._may_impersonate(email, checkpoint)
        )

    def _impersonation_gate(
        self, email: str, checkpoint: GoogleDriveCheckpoint
    ) -> Generator[RetrievedDriveFile, None, bool]:
        """Check that `email` can call the Drive API before listing as them.

        A user without Drive access (401) or removed from the workspace is
        skipped quietly; any other impersonation failure is reported. Either
        way the user is recorded as failed so no listing relies on their pass.
        """
        try:
            # The default retry runs ~17 minutes; a user without Drive access
            # should not cost that on every run.
            retry_builder(tries=3, delay=1)(self.ops.get_root_folder_id)(
                user_email=email
            )
        except GoogleDriveHttpError as error:
            if error.status_code != 401:
                raise
            logger.warning("User '%s' does not have access to the drive APIs.", email)
            checkpoint.failed_impersonation_emails.add(email)
            return False
        except GoogleDriveRefreshError as error:
            yield from self._impersonation_failed(email, error, checkpoint)
            return False
        return True

    def _impersonation_failed(
        self,
        email: str,
        error: GoogleDriveRefreshError,
        checkpoint: GoogleDriveCheckpoint,
    ) -> Iterator[RetrievedDriveFile]:
        checkpoint.failed_impersonation_emails.add(email)
        is_user_removed = make_user_removal_checker(email, self._get_all_user_emails)
        if is_user_removed():
            logger.warning(
                "User '%s' confirmed removed from workspace, skipping.", email
            )
            return
        logger.warning("User '%s' impersonation failed. Error: %s", email, error)
        yield RetrievedDriveFile(
            drive_file={},
            user_email=email,
            error=ImpersonationError(email, error),
        )

    def _may_impersonate(
        self, email: str, checkpoint: GoogleDriveCheckpoint | None
    ) -> bool:
        """Whether a principal may be used this run. specific_user_emails
        limits the connector to acting as those users, so an organizer or
        owner outside that list is not a candidate, the admin included.
        With no checkpoint (conversion from a stub), only that limit
        applies."""
        if checkpoint is not None and email in checkpoint.failed_impersonation_emails:
            return False
        if not self._specific_user_emails:
            return True
        users = (
            checkpoint.user_emails
            if checkpoint is not None
            else self._specific_user_emails
        )
        return email.lower() in {user.lower() for user in users or []}

    def _my_drive_partition_emails(
        self, checkpoint: GoogleDriveCheckpoint
    ) -> list[str]:
        users = checkpoint.user_emails or []
        if self.include_my_drives:
            return list(users)
        requested = {email.lower() for email in self._requested_my_drive_emails}
        return [email for email in users if email.lower() in requested]

    @classmethod
    def _admit_file(
        cls,
        checkpoint: GoogleDriveCheckpoint,
        drive_file: GoogleDriveFileType,
        exact: bool,
    ) -> bool:
        """Whether to yield a file. An exact file (listed by the partition that
        owns it) is never added to the dedup set, but it is still skipped if a
        shortcut already brought it in earlier in the run."""
        if exact:
            return drive_file.get("id") not in checkpoint.retrieved_drive_file_ids
        return cls._claim_file(checkpoint, drive_file)

    @staticmethod
    def _claim_file(
        checkpoint: GoogleDriveCheckpoint, drive_file: GoogleDriveFileType
    ) -> bool:
        """Record a file in the dedup set. False if it was already yielded.

        Only files without an exact partition go through here. Past the cap
        the set stops growing and duplicates are yielded again; each costs a
        re-download, which is cheaper than failing the sync.
        """
        file_id = drive_file.get("id") or drive_file.get(WEB_VIEW_LINK_KEY)
        if not isinstance(file_id, str):
            return True
        seen_file_ids: set[str] = checkpoint.retrieved_drive_file_ids
        if file_id in seen_file_ids:
            return False
        if len(seen_file_ids) < MAX_DEDUP_DRIVE_FILE_IDS:
            seen_file_ids.add(file_id)
            if len(seen_file_ids) == MAX_DEDUP_DRIVE_FILE_IDS:
                logger.warning(
                    "Reached the %s file dedup cap; later duplicates will be "
                    "re-yielded to indexing.",
                    MAX_DEDUP_DRIVE_FILE_IDS,
                )
        return True

    def _compute_retrieval_ids(self) -> tuple[list[str], list[str]]:
        """Sorted shared drive ids and folder ids this connector should list.

        A requested drive id that drives.list does not return is treated as a
        folder, since the user may have pasted a folder URL as a drive.
        """
        if self._requested_shared_drive_ids or self._requested_folder_ids:
            return _clean_requested_drive_ids(
                requested_drive_ids=self._requested_shared_drive_ids,
                requested_folder_ids=self._requested_folder_ids,
                all_drive_ids_available=self.get_all_drive_ids(),
            )
        if self.include_shared_drives:
            return sorted(self.get_all_drive_ids()), []
        return [], []

    def _listing_skip_reason(self, drive_file: GoogleDriveFileType) -> str | None:
        """The metadata check for a listed file. Every listing applies it, so
        pruning removes the documents of files that indexing skips."""
        return drive_file_skip_reason(
            drive_file,
            allow_images=self.allow_images,
            size_threshold=self.size_threshold,
            has_raw_file_callback=True,
            exclude_domain_link_only=self.exclude_domain_link_only,
        )

    def _convert_retrieved_files_to_documents(
        self,
        drive_files_iter: Iterator[RetrievedDriveFile],
        checkpoint: GoogleDriveCheckpoint,
        listing: DriveListingState,
        include_permissions: bool,
    ) -> Iterator[Document | ConnectorFailure | HierarchyNode]:
        """Converts listed files to documents. The listing's stream also holds
        folders, which become hierarchy nodes. No file waits for its folder:
        docfetching gives a document a STUB parent until the folder arrives.

        The one step of inline indexing after the listing: it takes the
        listing's file stream as it is, so the conversion loop can change
        without a change to the listing.
        """
        permission_sync_context = (
            PermissionSyncContext(
                primary_admin_email=self.primary_admin_email,
                google_domain=self.google_domain,
            )
            if include_permissions
            else None
        )
        # Files whose parents are not recorded yet. Metadata only.
        files_batch: list[RetrievedDriveFile] = []
        folders_batch: list[RetrievedDriveFile] = []
        with BoundedParallelRunner[Document | ConnectorFailure | None](
            max_workers=DRIVE_CONVERSION_WORKERS,
            max_in_flight=DRIVE_CONVERSION_MAX_IN_FLIGHT,
        ) as runner:
            for retrieved_file in drive_files_iter:
                yield from _converted(runner.ready())
                if retrieved_file.error is not None:
                    yield _retrieval_failure(retrieved_file)
                    continue
                if retrieved_file.drive_file.get("mimeType") == DRIVE_FOLDER_TYPE:
                    folders_batch.append(retrieved_file)
                elif self._listing_skip_reason(retrieved_file.drive_file) is not None:
                    continue
                else:
                    self._read_hidden_parent(checkpoint, retrieved_file)
                    files_batch.append(retrieved_file)
                    yield from _converted(
                        runner.submit(
                            self._convert_retrieved_file_to_document,
                            retrieved_file,
                            permission_sync_context,
                            self._file_path_readers(checkpoint, retrieved_file),
                        )
                    )
                if len(folders_batch) + len(files_batch) >= DRIVE_CONVERSION_BATCH_SIZE:
                    yield from self._listed_folder_nodes(
                        listing,
                        checkpoint,
                        folders_batch,
                        files_batch,
                        permission_sync_context,
                    )
                    folders_batch = []
                    files_batch = []

            yield from self._listed_folder_nodes(
                listing,
                checkpoint,
                folders_batch,
                files_batch,
                permission_sync_context,
            )
            yield from _converted(runner.drain())

    def _file_path_readers(
        self, checkpoint: GoogleDriveCheckpoint, retrieved_file: RetrievedDriveFile
    ) -> Iterable[str]:
        drive_id = retrieved_file.drive_file.get("driveId")
        if not drive_id:
            return ()
        return self._listing_drive_readers(
            checkpoint, drive_id, [retrieved_file.user_email]
        )

    def _convert_retrieved_file_to_document(
        self,
        retrieved_file: RetrievedDriveFile,
        permission_sync_context: PermissionSyncContext | None,
        path_readers: Iterable[str] = (),
    ) -> Document | ConnectorFailure | None:
        """
        Converts a single retrieved file to a document.
        """
        return self._convert_drive_file(
            retrieved_file.drive_file,
            [retrieved_file.user_email, self.primary_admin_email]
            + get_file_owners(retrieved_file.drive_file, self.primary_admin_email),
            permission_sync_context,
            path_readers=path_readers,
        )

    def _convert_drive_file(
        self,
        drive_file: GoogleDriveFileType,
        retriever_emails: list[str],
        permission_sync_context: PermissionSyncContext | None,
        folder_path: list[str] | None = None,
        path_readers: Iterable[str] = (),
    ) -> Document | ConnectorFailure | None:
        try:
            return convert_drive_item_to_document(
                self.ops,
                self.allow_images,
                self.size_threshold,
                permission_sync_context,
                retriever_emails,
                drive_file,
                self.raw_file_callback,
                folder_path,
                path_readers,
            )
        except Exception as e:
            logger.exception(
                "Error extracting document: %s from Google Drive",
                drive_file.get("name"),
            )
            return ConnectorFailure(
                failed_entity=EntityFailure(
                    entity_id=drive_file.get("id", "unknown"),
                ),
                failure_message=(
                    f"Error extracting document: {drive_file.get('name')}"
                ),
                exception=e,
            )

    def resolve_targets(
        self,
        targets: list[ResolveTarget],
        include_permissions: bool = False,
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        """Converts each target from the file fields its listing stored, with
        no metadata fetch and no ancestor walk. A target without them goes
        through `reindex`."""
        if self._credentials_missing():
            raise RuntimeError(
                "Credentials missing, should not call this method before calling load_credentials"
            )
        # Permission sync and the link-only filter read the file's
        # permissions. The listing does not ask for them: with them a page
        # holds 100 files, and without them several hundred. So they are read
        # here, for the batch. A shared drive file skips the batch read:
        # conversion reads its permissions with permissions.list.
        need_permissions = include_permissions or self.exclude_domain_link_only
        payloads: list[tuple[ResolveTarget, DriveListingPayload]] = []
        unlisted: list[ResolveTarget] = []
        for target in targets:
            payload = target.listing_payload
            if isinstance(payload, DriveListingPayload) and payload.drive_file:
                permitted = self._permitted_payload(payload)
                if permitted is None:
                    # This run may not act as the listing user. `reindex`
                    # reads the file as the admin.
                    unlisted.append(target)
                else:
                    payloads.append((target, permitted))
            else:
                unlisted.append(target)

        permission_fields = (
            self._read_permission_fields([payload for _, payload in payloads])
            if need_permissions
            else {}
        )
        listed: list[
            tuple[ResolveTarget, GoogleDriveFileType, list[str], DriveListingPayload]
        ] = []
        for target, payload in payloads:
            drive_file = dict(cast(GoogleDriveFileType, payload.drive_file))
            if (
                need_permissions
                and not _has_permission_fields(drive_file)
                and not drive_file.get("driveId")
            ):
                fields = permission_fields.get(str(drive_file.get("id")))
                if fields is None:
                    # No user could read its permissions. `reindex` reads the
                    # file as the admin.
                    unlisted.append(target)
                    continue
                drive_file.update(fields)
            readers = _rotated_readers(drive_file, payload)
            if self.primary_admin_email not in readers:
                readers.append(self.primary_admin_email)
            listed.append((target, drive_file, readers, payload))
        if unlisted:
            yield from super().resolve_targets(unlisted, include_permissions)

        permission_sync_context = (
            PermissionSyncContext(
                primary_admin_email=self.primary_admin_email,
                google_domain=self.google_domain,
            )
            if include_permissions
            else None
        )
        results = cast(
            list[Document | ConnectorFailure | None],
            run_functions_tuples_in_parallel(
                [
                    (
                        self._convert_listed_file_or_fail,
                        (target, drive_file, readers, permission_sync_context, payload),
                    )
                    for target, drive_file, readers, payload in listed
                ],
                max_workers=DRIVE_CONVERSION_WORKERS,
            ),
        )
        for result in results:
            if result is not None:
                yield result

    def _permitted_payload(
        self, payload: DriveListingPayload
    ) -> DriveListingPayload | None:
        """The payload with only the readers this run may act as. An earlier
        listing stored the readers, and the connector's user limit can have
        changed since. None when the listing user is not one of them."""
        if not self._may_impersonate(payload.retriever_email, None):
            return None
        return payload.model_copy(
            update={
                "reader_emails": [
                    email
                    for email in payload.reader_emails
                    if self._may_impersonate(email, None)
                ]
            }
        )

    def _convert_listed_file_or_fail(
        self,
        target: ResolveTarget,
        drive_file: GoogleDriveFileType,
        readers: list[str],
        permission_sync_context: PermissionSyncContext | None,
        payload: DriveListingPayload,
    ) -> Document | ConnectorFailure | None:
        """`_convert_listed_file`, where an error fails only this target. The
        other targets of the batch still convert."""
        try:
            return self._convert_listed_file(
                target, drive_file, readers, permission_sync_context, payload
            )
        except Exception as e:
            logger.exception(
                "Error converting Drive file %s from its listing",
                drive_file.get("name"),
            )
            return ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=target.document_id,
                    document_link=drive_file.get(WEB_VIEW_LINK_KEY)
                    or target.document_link,
                    reader_hints=list(
                        dict.fromkeys([payload.retriever_email, *readers])
                    ),
                ),
                failure_message=(
                    f"Error converting Drive file {drive_file.get('name')}: {e}"
                ),
                exception=e,
            )

    def _convert_listed_file(
        self,
        target: ResolveTarget,
        drive_file: GoogleDriveFileType,
        readers: list[str],
        permission_sync_context: PermissionSyncContext | None,
        payload: DriveListingPayload,
    ) -> Document | ConnectorFailure | None:
        # Permission sync and the link-only filter need every permission. Drive
        # can give only some of them, or only their ids.
        if (
            permission_sync_context is not None or self.exclude_domain_link_only
        ) and not _has_every_permission(drive_file):
            file_readers = [payload.retriever_email, *readers]
            try:
                completed = self._read_file_permissions(drive_file, file_readers)
            except Exception as e:
                return _permission_read_failure(target, drive_file, e, file_readers)
            if completed is None:
                return _permission_read_failure(target, drive_file, None, file_readers)
            drive_file = completed
        if self.exclude_domain_link_only and has_link_only_permission(drive_file):
            return None
        folder_path = payload.folder_path
        if folder_path is None:
            # The listing did not have every folder on the way. Build the
            # path from the listing user's view: the user that reads the
            # content can be another one. The folders and the drive name are
            # read as the users who can read the file first, for example the
            # drive's members, and then as the drive's other members.
            drive_id = drive_file.get("driveId")
            folder_path = build_folder_path(
                drive_file,
                self.ops,
                payload.retriever_email,
                path_readers=(
                    self._drive_readers(
                        drive_id,
                        payload.reader_emails,
                        [payload.retriever_email],
                        None,
                    )
                    if drive_id
                    else ()
                ),
            )
        return self._convert_drive_file(
            drive_file, readers, permission_sync_context, folder_path
        )

    def _read_file_permissions(
        self, drive_file: GoogleDriveFileType, readers: Sequence[str]
    ) -> GoogleDriveFileType | None:
        """The file with every one of its permissions, read with
        permissions.list as each reader in turn: the listing user first, as
        on the inline path, since a drive member that only views the file
        cannot read them. A reader that is denied passes to the next one.

        None when the readers read only some of the permissions, or a shared
        drive file's permissions could not be read at all. Conversion would
        give such a document less access than it has: for a shared drive
        file, it would leave out the drive's members. A My Drive file that no
        reader can read the permissions of is returned as it is, so it is
        converted as on the inline path (owned outside the domain).

        A shared drive file has no permission ids here: one permissions.list
        read that ends with no error and holds the drive's members gives all
        of its permissions. A read with no member permission, an empty one
        included, counts as a failed read."""
        file_id = str(drive_file.get("id"))
        found: dict[str, dict[str, Any]] = {
            str(p.get("id")): p for p in drive_file.get("permissions") or []
        }
        for reader in dict.fromkeys(readers):
            try:
                permissions = list(
                    self.ops.list_file_permissions(
                        user_email=reader,
                        file_id=file_id,
                        fields=_PERMISSION_LIST_FIELDS,
                    )
                )
            except GoogleDriveRefreshError:
                continue
            except GoogleDriveHttpError as error:
                if not error.access_denied:
                    raise
                continue
            for permission in permissions:
                found[str(permission.get("id"))] = permission
            if _is_complete(drive_file, found.values()):
                return {**drive_file, "permissions": list(found.values())}
        if found or drive_file.get("driveId"):
            return None
        return drive_file

    def _read_permission_fields(
        self, payloads: list[DriveListingPayload]
    ) -> dict[str, GoogleDriveFileType]:
        """The permission fields of the listed files that have none, by file
        id. One batch request for each listing user. A file whose read failed
        is not in the result.

        Shared drive files are left out: Drive never gives their
        `permissions`, so conversion reads them with permissions.list, and a
        files.get here would only spend quota."""
        ids_by_user: dict[str, list[str]] = {}
        for payload in payloads:
            drive_file = payload.drive_file or {}
            file_id = drive_file.get("id")
            if (
                isinstance(file_id, str)
                and not _has_permission_fields(drive_file)
                and not drive_file.get("driveId")
            ):
                ids_by_user.setdefault(payload.retriever_email, []).append(file_id)
        fields: dict[str, GoogleDriveFileType] = {}
        for user_email, file_ids in ids_by_user.items():
            try:
                result = self.ops.batch_get_files(
                    user_email=user_email,
                    file_ids_by_key={file_id: file_id for file_id in file_ids},
                    fields=_PERMISSION_FIELDS,
                )
            except GoogleDriveRefreshError as error:
                # The listing user cannot be impersonated now. Its files go
                # through `reindex`, which reads them as the admin.
                logger.warning(
                    "Could not read the permissions of %s Drive files as %s: %s",
                    len(file_ids),
                    user_email,
                    error,
                )
                continue
            fields.update(result.files)
            if result.errors:
                logger.warning(
                    "Could not read the permissions of %s Drive files as %s",
                    len(result.errors),
                    user_email,
                )
        return fields

    def _load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: GoogleDriveCheckpoint,
        include_permissions: bool,
    ) -> CheckpointOutput[GoogleDriveCheckpoint]:
        """
        Entrypoint for the connector; first run is with an empty checkpoint.
        """
        if self._credentials_missing():
            raise RuntimeError(
                "Credentials missing, should not call this method before calling load_credentials"
            )

        logger.info(
            "Loading from checkpoint, num retrieved ids: %s",
            len(checkpoint.retrieved_drive_file_ids),
        )
        checkpoint = copy.deepcopy(checkpoint)
        try:
            listing = self._plan_listing(checkpoint, start, end)
            with closing(
                self._fetch_drive_items(
                    checkpoint, include_permissions=include_permissions, inline=True
                )
            ) as listed_files:
                yield from self._convert_retrieved_files_to_documents(
                    _interleave_by_user(listed_files, DRIVE_INTERLEAVE_LOOKAHEAD),
                    checkpoint,
                    listing,
                    include_permissions,
                )
            if listing.is_done:
                for parents in self._resolve_unlisted_parents(
                    checkpoint, include_permissions
                ):
                    yield from parents
        except Exception as e:
            if self._integration_token_source is not None:
                _raise_if_token_refused(e)
            if MISSING_SCOPES_ERROR_STR in str(e):
                raise PermissionError(ONYX_SCOPE_INSTRUCTIONS) from e
            raise e

        logger.info(
            "num drive files retrieved: %s", len(checkpoint.retrieved_drive_file_ids)
        )
        if listing.is_done:
            checkpoint.has_more = False
        return checkpoint

    @override
    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: GoogleDriveCheckpoint,
    ) -> CheckpointOutput[GoogleDriveCheckpoint]:
        return self._load_from_checkpoint(
            start, end, checkpoint, include_permissions=False
        )

    @override
    def load_from_checkpoint_with_perm_sync(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: GoogleDriveCheckpoint,
    ) -> CheckpointOutput[GoogleDriveCheckpoint]:
        return self._load_from_checkpoint(
            start, end, checkpoint, include_permissions=True
        )

    def _reindex_readers(self, hints: Sequence[str] | None) -> list[str]:
        """The hinted users, other than the admin, that this run may read a
        file as, in order. Only a service account can act as another user,
        and only as a user of its domain."""
        if not hints or not self.is_service_account:
            return []
        admin = self.primary_admin_email.lower()
        domain = self.google_domain.lower()
        return [
            email
            for email in dict.fromkeys(hint.lower() for hint in hints)
            if email != admin
            and email.rsplit("@", 1)[-1] == domain
            and self._may_impersonate(email, None)
        ]

    def _read_links_as(
        self, user_email: str, links: list[str], field_type: DriveFileFieldType
    ) -> DriveBatchResult:
        """The files of ``links`` that ``user_email`` can read. A user that
        cannot be impersonated fails each of its links. For a hinted user,
        any other error of the whole batch fails only its links too, so the
        files that the admin read still convert."""
        try:
            return get_files_by_web_view_links_batch(
                self.ops, user_email, links, field_type
            )
        except ConnectorStopSignal:
            raise
        except Exception as error:
            if user_email == self.primary_admin_email and not isinstance(
                error, GoogleDriveRefreshError
            ):
                raise
            logger.warning("Reindex cannot read as %s: %s", user_email, error)
            return DriveBatchResult(errors=dict.fromkeys(links, error))

    def _read_files_for_reindex(
        self,
        links: list[str],
        reader_hints: dict[str, list[str] | None],
        field_type: DriveFileFieldType,
    ) -> tuple[list[RetrievedDriveFile], dict[str, Exception], dict[str, set[str]]]:
        """Reads each file as the admin, then as each hinted user in turn,
        until a read works. Each round reads every file one user tries in a
        single batch. Returns the files read, each with the user that read
        it, the last error of each link no user could read, and the users
        tried for each link."""
        admin_result = self._read_links_as(self.primary_admin_email, links, field_type)
        retrieved = [
            RetrievedDriveFile(drive_file=file, user_email=self.primary_admin_email)
            for file in admin_result.files.values()
        ]
        errors = dict(admin_result.errors)
        tried = {link: {self.primary_admin_email.lower()} for link in links}
        pending = {
            link: deque(self._reindex_readers(reader_hints.get(link)))
            for link, error in errors.items()
            if _another_reader_may_read(error)
        }
        user_batches = 1
        while True:
            links_by_user: dict[str, list[str]] = {}
            for link, readers in list(pending.items()):
                if readers:
                    reader = readers.popleft()
                    tried[link].add(reader)
                    links_by_user.setdefault(reader, []).append(link)
                else:
                    del pending[link]
            if not links_by_user:
                break
            user_batches += len(links_by_user)
            results = cast(
                list[DriveBatchResult],
                run_functions_tuples_in_parallel(
                    [
                        (self._read_links_as, (email, user_links, field_type))
                        for email, user_links in links_by_user.items()
                    ],
                    max_workers=DRIVE_FETCH_WORKERS,
                ),
            )
            for email, result in zip(links_by_user, results, strict=True):
                for link, file in result.files.items():
                    retrieved.append(
                        RetrievedDriveFile(drive_file=file, user_email=email)
                    )
                    errors.pop(link, None)
                    pending.pop(link, None)
                # Only a denial says something about the file. Any other
                # error of one user, such as an impersonation or a transient
                # failure, keeps the earlier error, and the file goes to the
                # next reader.
                errors.update(
                    {
                        link: error
                        for link, error in result.errors.items()
                        if isinstance(error, GoogleDriveHttpError)
                        and error.access_denied
                    }
                )
        logger.info(
            "Reindex read %s of %s files in %s per-user batch reads",
            len(retrieved),
            len(links),
            user_batches,
        )
        return retrieved, errors, tried

    @property
    def _fallback_readers_key(self) -> str:
        return f"{_FALLBACK_READERS_KEY_PREFIX}:{self.google_domain.lower()}"

    def _remembered_fallback_readers(self) -> list[str]:
        """The users that read files in earlier fallbacks of this domain, most
        recent first. Empty when the cache cannot be read: the order only
        makes the fallback faster."""
        try:
            raw = get_cache_backend().get(self._fallback_readers_key)
            if raw is None:
                return []
            loaded = json.loads(raw)
        except Exception:
            logger.warning("Cannot read the remembered reindex readers", exc_info=True)
            return []
        if not isinstance(loaded, list):
            return []
        return [email for email in loaded if isinstance(email, str)]

    def _remember_fallback_readers(self, emails: list[str]) -> None:
        if not emails:
            return
        remembered = list(
            dict.fromkeys([*emails, *self._remembered_fallback_readers()])
        )[:_MAX_REMEMBERED_FALLBACK_READERS]
        try:
            get_cache_backend().set(
                self._fallback_readers_key,
                json.dumps(remembered),
                ex=_FALLBACK_READERS_TTL_SECONDS,
            )
        except Exception:
            logger.warning(
                "Cannot remember the reindex readers %s", emails, exc_info=True
            )

    def _fallback_readers(self) -> list[str]:
        """Every user this run may act as, the users that read files in
        earlier fallbacks first."""
        users = [
            email.lower()
            for email in self._get_all_user_emails()
            if self._may_impersonate(email, None)
        ]
        known = set(users)
        first = [
            email for email in self._remembered_fallback_readers() if email in known
        ]
        return list(dict.fromkeys([*first, *users]))

    def _read_as_every_user(
        self,
        links: list[str],
        tried: dict[str, set[str]],
        field_type: DriveFileFieldType,
        read_errors: dict[str, Exception],
    ) -> Iterator[list[tuple[str, RetrievedDriveFile]]]:
        """Reads the files no known reader could read as every user, each user
        with one batch of the files still unread that it has not tried.
        Yields the files that each group of parallel users read, with their
        links, so they convert while the fallback goes on, and reports progress
        after each group.

        A read that fails for another reason than a denial, such as a rate
        limit that outlasted its retries, says nothing about the file: that
        user goes again after every other user. A file still unread then gets
        that error in ``read_errors``."""
        remaining = set(links)
        users = self._fallback_readers()
        calls_made = 0
        retry: list[tuple[str, list[str]]] = []

        def read_group(
            calls: list[tuple[str, list[str]]], last_pass: bool
        ) -> list[tuple[str, RetrievedDriveFile]]:
            nonlocal calls_made
            calls_made += sum(len(user_links) for _, user_links in calls)
            results = cast(
                list[DriveBatchResult],
                run_functions_tuples_in_parallel(
                    [
                        (self._read_links_as, (email, user_links, field_type))
                        for email, user_links in calls
                    ],
                    max_workers=DRIVE_FETCH_WORKERS,
                ),
            )
            found: list[tuple[str, RetrievedDriveFile]] = []
            for (email, _), result in zip(calls, results, strict=True):
                for link, file in result.files.items():
                    if link in remaining:
                        remaining.discard(link)
                        read_errors.pop(link, None)
                        found.append(
                            (
                                link,
                                RetrievedDriveFile(drive_file=file, user_email=email),
                            )
                        )
                failed = [
                    link
                    for link, error in result.errors.items()
                    if not _another_reader_may_read(error)
                ]
                for link in failed:
                    read_errors[link] = result.errors[link]
                if failed and not last_pass:
                    retry.append((email, failed))
            if found:
                self._remember_fallback_readers(
                    [retrieved.user_email for _, retrieved in found]
                )
            self.report_reindex_progress()
            return found

        for group in chunked(users, DRIVE_FETCH_WORKERS):
            if not remaining:
                break
            calls = [
                (email, user_links)
                for email in group
                if (
                    user_links := sorted(
                        link for link in remaining if email not in tried.get(link, ())
                    )
                )
            ]
            if calls and (found := read_group(calls, last_pass=False)):
                yield found
        for group in chunked(list(retry), DRIVE_FETCH_WORKERS):
            calls = [
                (email, user_links)
                for email, failed_links in group
                if (user_links := sorted(set(failed_links) & remaining))
            ]
            if calls and (found := read_group(calls, last_pass=True)):
                yield found
        logger.info(
            "Reindex fallback read %s of %s files with %s file reads over %s "
            "users; %s users went again",
            len(links) - len(remaining),
            len(links),
            calls_made,
            len(users),
            len(retry),
        )

    def _convert_reindexed_files(
        self,
        read_files: list[RetrievedDriveFile],
        parents: GoogleDriveCheckpoint,
        include_permissions: bool,
    ) -> Iterator[Document | ConnectorFailure | HierarchyNode]:
        """The folders of the files, then their documents, each read as the
        user that read the file. ``parents`` is shared by the steps of one
        reindex, so a folder an earlier step yielded is not read again: a
        later reader that cannot see its parent would yield it with none."""
        permission_sync_context = (
            PermissionSyncContext(
                primary_admin_email=self.primary_admin_email,
                google_domain=self.google_domain,
            )
            if include_permissions
            else None
        )

        retrieved_files = [
            retrieved
            for retrieved in read_files
            if self._listing_skip_reason(retrieved.drive_file) is None
        ]

        listing = parents.listing
        if listing is None:
            raise RuntimeError("Bug: the reindex parent checkpoint has no listing")
        for retrieved in retrieved_files:
            if parent_id := _get_parent_id_from_file(retrieved.drive_file):
                listing.add_parent_reader(
                    parent_id,
                    retrieved.user_email,
                    drive_id=retrieved.drive_file.get("driveId"),
                    owner=owner_email(retrieved.drive_file),
                )
        for nodes in self._resolve_unlisted_parents(parents, include_permissions):
            yield from nodes

        func_with_args = [
            (
                self._convert_retrieved_file_to_document,
                (rf, permission_sync_context),
            )
            for rf in retrieved_files
        ]
        results = cast(
            list[Document | ConnectorFailure | None],
            run_functions_tuples_in_parallel(
                func_with_args, max_workers=DRIVE_FETCH_WORKERS
            ),
        )
        for result in results:
            if result is not None:
                yield result

    @override
    def reindex(
        self,
        errors: list[ConnectorFailure],
        include_permissions: bool = False,
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        """Reads each file as the admin, then, for a failure in the
        connector's scope, as its known readers, then, for a service account,
        as every user. Documents are yielded after each step, so the caller
        indexes them while the next step reads."""
        if self._credentials_missing():
            raise RuntimeError(
                "Credentials missing, should not call this method before calling load_credentials"
            )

        logger.info("Reindexing %s docs from errors", len(errors))
        doc_ids = [
            failure.failed_document.document_id
            for failure in errors
            if failure.failed_document
        ]
        field_type = (
            DriveFileFieldType.WITH_PERMISSIONS
            if include_permissions or self.exclude_domain_link_only
            else DriveFileFieldType.STANDARD
        )
        # Only a document in the connector's scope is read as another user:
        # a retry can name any document id.
        in_scope = {
            failure.failed_document.document_id
            for failure in errors
            if failure.failed_document and failure.failed_document.in_connector_scope
        }
        reader_hints = {
            failure.failed_document.document_id: failure.failed_document.reader_hints
            for failure in errors
            if failure.failed_document
            and failure.failed_document.document_id in in_scope
        }
        read_files, read_errors, tried = self._read_files_for_reindex(
            doc_ids, reader_hints, field_type
        )
        parents = self.build_dummy_checkpoint()
        parents.listing = DriveListingState(window_t0=0, window_t1=0)
        yield from self._convert_reindexed_files(
            read_files, parents, include_permissions
        )

        unread = [
            link
            for link, error in read_errors.items()
            if link in in_scope and _another_reader_may_read(error)
        ]
        every_user_tried: set[str] = set()
        # Files some users could not be asked about, by the last such error.
        fallback_errors: dict[str, Exception] = {}
        if unread and self.is_service_account:
            every_user_tried.update(unread)
            for found in self._read_as_every_user(
                unread, tried, field_type, fallback_errors
            ):
                for link, _ in found:
                    read_errors.pop(link, None)
                yield from self._convert_reindexed_files(
                    [retrieved for _, retrieved in found],
                    parents,
                    include_permissions,
                )

        for doc_id, error in read_errors.items():
            if doc_id in fallback_errors:
                # Some user could not be asked, so a later retry may read it.
                error = fallback_errors[doc_id]
                message = (
                    "Some users of the domain could not be asked for the file "
                    f"during error resolution: {error}"
                )
            elif doc_id in every_user_tried:
                message = (
                    "No user of the domain could read the file during error "
                    f"resolution: {error}"
                )
            else:
                message = f"Failed to retrieve file during error resolution: {error}"
            yield ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=doc_id,
                    document_link=doc_id,
                    reader_hints=reader_hints.get(doc_id),
                ),
                failure_message=message,
                exception=error,
            )

    def _extract_slim_docs_from_google_drive(
        self,
        checkpoint: GoogleDriveCheckpoint,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
        include_permissions: bool = True,
        stub_failures: list[ConnectorFailure] | None = None,
    ) -> Generator[list[SlimDocument | HierarchyNode], None, None]:
        """Lists the files that indexing would index. With ``stub_failures``,
        the listing is for indexing: it yields ``SlimDocumentStub``s and adds a
        retrieval error to ``stub_failures``. Without it, a retrieval error is
        raised.

        The stub listing reads no file permissions: conversion reads them.
        With ``include_permissions`` it still gives the folder nodes their
        permissions, so a private folder never becomes a public node."""
        for_indexing = stub_failures is not None
        listing = self._plan_listing(checkpoint, start, end)
        drive_files = self._fetch_drive_items(
            checkpoint,
            include_permissions=include_permissions,
            permissions_read_later=for_indexing,
        )
        permission_sync_context = (
            PermissionSyncContext(
                primary_admin_email=self.primary_admin_email,
                google_domain=self.google_domain,
            )
            if include_permissions
            else None
        )
        file_permission_context = None if for_indexing else permission_sync_context
        files_batch: list[RetrievedDriveFile] = []
        folders_batch: list[RetrievedDriveFile] = []

        def _yield_slim_batch() -> list[SlimDocument | HierarchyNode]:
            """Process files batch and return items to yield (hierarchy nodes + slim docs)."""
            nonlocal files_batch, folders_batch

            hidden_parents = [
                (self._read_hidden_parent, (checkpoint, file))
                for file in files_batch
                if file.drive_file.get("driveId")
                and not _get_parent_id_from_file(file.drive_file)
            ]
            if hidden_parents:
                run_functions_tuples_in_parallel(
                    hidden_parents, max_workers=DRIVE_FETCH_WORKERS
                )

            # Hierarchy nodes of the new folders first
            new_ancestors = self._listed_folder_nodes(
                listing,
                checkpoint,
                folders_batch,
                files_batch,
                permission_sync_context,
            )

            # Build slim documents. With permissions, each may call permissions.list
            slim_docs = [
                doc
                for doc in cast(
                    list[SlimDocument | None],
                    run_functions_tuples_in_parallel(
                        [
                            (
                                (
                                    build_slim_document_stub
                                    if for_indexing
                                    else build_slim_document
                                ),
                                (
                                    self.ops,
                                    file.drive_file,
                                    file_permission_context,
                                    file.user_email,
                                    *(
                                        self._stub_listing_facts(
                                            checkpoint, listing, file
                                        )
                                        if for_indexing
                                        else ()
                                    ),
                                ),
                            )
                            for file in files_batch
                        ],
                        max_workers=DRIVE_FETCH_WORKERS,
                    ),
                )
                if doc
            ]

            # Combine: hierarchy nodes first, then slim docs
            result: list[SlimDocument | HierarchyNode] = []
            result.extend(new_ancestors)
            result.extend(slim_docs)
            files_batch = []
            folders_batch = []
            return result

        # Closed also when the caller fails or stops early, so the listing
        # threads stop now.
        with closing(drive_files):
            for file in drive_files:
                if file.error is not None:
                    if stub_failures is None:
                        raise file.error
                    stub_failures.append(_retrieval_failure(file))
                    continue
                if file.drive_file.get("mimeType") == DRIVE_FOLDER_TYPE:
                    folders_batch.append(file)
                    if len(folders_batch) >= SLIM_BATCH_SIZE:
                        yield _yield_slim_batch()
                    continue
                if self._listing_skip_reason(file.drive_file) is not None:
                    continue
                files_batch.append(file)

                if len(files_batch) >= SLIM_BATCH_SIZE:
                    yield _yield_slim_batch()
                    _stop_or_report_progress(
                        callback, "_extract_slim_docs_from_google_drive"
                    )

        if files_batch or folders_batch:
            yield _yield_slim_batch()
        if listing.is_done:
            for parents in self._resolve_unlisted_parents(
                checkpoint, include_permissions
            ):
                parent_batch: list[SlimDocument | HierarchyNode] = list(parents)
                yield parent_batch

    def _stub_listing_facts(
        self,
        checkpoint: GoogleDriveCheckpoint,
        listing: DriveListingState | None,
        file: RetrievedDriveFile,
    ) -> tuple[list[str] | None, list[str]]:
        """What the listing knows about a file beyond its own fields: its
        folder path, and the members of its shared drive."""
        if listing is None:
            return None, []
        drive_id = file.drive_file.get("driveId")
        members = listing.drive_member_emails.get(drive_id, []) if drive_id else []
        return self._listed_folder_path(checkpoint, listing, file), members

    def _listed_folder_path(
        self,
        checkpoint: GoogleDriveCheckpoint,
        listing: DriveListingState,
        file: RetrievedDriveFile,
    ) -> list[str] | None:
        """The folder names from the root to the file's parent, in the form of
        `build_folder_path`, from the folders the listing returned. None when
        a folder on the way is not listed yet. It reads each shared drive's
        name until a user can see the drive, and each user's My Drive root id
        once."""
        drive_file = file.drive_file
        drive_id = drive_file.get("driveId")
        if drive_id:
            root_name = listing.drive_names.get(drive_id)
            if root_name is None:
                root_name = self._get_shared_drive_name(
                    drive_id,
                    self._listing_drive_readers(
                        checkpoint, drive_id, [file.user_email]
                    ),
                )
                if root_name is not None:
                    listing.drive_names[drive_id] = root_name
                else:
                    # Not cached: a later file's reader can see the drive.
                    root_name = f"Shared Drive {drive_id}"
            root_id: str | None = drive_id
        else:
            owned = owner_email(drive_file) == file.user_email.lower()
            root_name = "My Drive" if owned else "Shared with me"
            root_id = listing.my_drive_root_ids.get(file.user_email)
            if root_id is None:
                root_id = self._get_my_drive_root_id(file.user_email)
                if root_id is not None:
                    listing.my_drive_root_ids[file.user_email] = root_id

        names: list[str] = []
        folder_id = _get_parent_id_from_file(drive_file)
        # Bounded, so folder metadata with a cycle cannot loop.
        for _ in range(_MAX_FOLDER_PATH_DEPTH):
            if folder_id is not None and folder_id == root_id:
                return [root_name, *reversed(names)]
            if folder_id is None:
                # A shared drive folder chain ends at the drive. One that ends
                # before it lacks a folder the listing user cannot see.
                return None if drive_id else [root_name, *reversed(names)]
            folder = listing.folder_names.get(folder_id)
            if folder is None:
                return None
            names.append(folder[0])
            folder_id = folder[1]
        return None

    def _listed_folder_nodes(
        self,
        listing: DriveListingState,
        checkpoint: GoogleDriveCheckpoint,
        folders: list[RetrievedDriveFile],
        files: list[RetrievedDriveFile],
        permission_sync_context: PermissionSyncContext | None,
    ) -> list[HierarchyNode]:
        """Hierarchy nodes for the listed folders that are new. Records each
        parent that is not yielded yet, with a user who can see its child.

        A user who cannot see a folder's parent gets the folder with no
        parent. A later copy that shows the parent yields the node again
        with it. A folder shared only by link, with link-only exclusion on,
        is a node only as the parent of another node: the read of unlisted
        parents yields it then."""
        seen = checkpoint.seen_hierarchy_node_raw_ids
        parentless = listing.parentless_folder_emails
        new_folders: list[RetrievedDriveFile] = []
        repaired: list[RetrievedDriveFile] = []
        for folder in folders:
            drive_file = folder.drive_file
            folder_id = drive_file["id"]
            if self.exclude_domain_link_only and has_link_only_permission(drive_file):
                continue
            if not seen.check_and_add(folder_id):
                new_folders.append(folder)
            elif folder_id in parentless and _get_parent_id_from_file(drive_file):
                del parentless[folder_id]
                repaired.append(folder)
        yielded = [*new_folders, *repaired]
        nodes = cast(
            list[HierarchyNode],
            run_functions_tuples_in_parallel(
                [
                    (
                        self._listed_folder_node,
                        (folder, permission_sync_context),
                    )
                    for folder in yielded
                ],
                max_workers=DRIVE_FETCH_WORKERS,
            ),
        )
        for folder in yielded:
            listing.unresolved_parents.pop(folder.drive_file["id"], None)
            _remember_folder_name(
                listing,
                folder.drive_file["id"],
                folder.drive_file.get("name", "Unknown"),
                _get_parent_id_from_file(folder.drive_file),
            )
        for folder in new_folders:
            if not _get_parent_id_from_file(folder.drive_file):
                parentless[folder.drive_file["id"]] = folder.user_email
        for item in [*yielded, *files]:
            parent_id = _get_parent_id_from_file(item.drive_file)
            if (
                parent_id
                and parent_id not in seen
                and parent_id not in checkpoint.fully_walked_hierarchy_node_raw_ids
            ):
                listing.add_parent_reader(
                    parent_id,
                    item.user_email,
                    drive_id=item.drive_file.get("driveId"),
                    owner=owner_email(item.drive_file),
                )
        return nodes

    def _parent_readers(
        self,
        checkpoint: GoogleDriveCheckpoint,
        listing: DriveListingState,
        parent: UnlistedParent,
    ) -> list[str]:
        """Who reads an unlisted parent, in order. First the user who listed
        its shared drive, or the in-domain owner of a My Drive child: that
        user can usually read the folder, so most parents take one call. Then
        every user who saw a child."""
        readers = listing.parent_reader_emails(parent)
        first: str | None = None
        if self.is_service_account:
            if parent.drive_id is not None:
                first = checkpoint.organizer_email_by_drive_id.get(parent.drive_id)
            elif (
                parent.owner is not None
                and parent.owner.endswith(f"@{self.google_domain.lower()}")
                and self._may_impersonate(parent.owner, checkpoint)
            ):
                first = parent.owner
        if first is None:
            return readers
        return [first, *(reader for reader in readers if reader != first)]

    def _resolve_unlisted_parents(
        self,
        checkpoint: GoogleDriveCheckpoint,
        include_permissions: bool,
    ) -> Iterator[list[HierarchyNode]]:
        """After the listing: reads what no folder listing gave. First the
        folders listed with no parent: a read as the lister or the admin can
        show the parent. Then the parents that no folder listing yielded, for
        example the folder of a file shared with a user who cannot see that
        folder, or a drive root, up the tree. Each folder is read once in this
        attempt. The reads stop at a folder already yielded and at a drive
        root. Yields the nodes in batches of at most PARENT_READ_BATCH_SIZE
        reads; the work left stays in the checkpoint."""
        listing = checkpoint.listing
        if listing is None:
            return
        permission_sync_context = (
            PermissionSyncContext(
                primary_admin_email=self.primary_admin_email,
                google_domain=self.google_domain,
            )
            if include_permissions
            else None
        )
        seen = checkpoint.seen_hierarchy_node_raw_ids
        walked = checkpoint.fully_walked_hierarchy_node_raw_ids
        if listing.parentless_folder_emails or listing.unresolved_parents:
            logger.info(
                "Reading %s folders listed with no parent and %s parent folders "
                "that no folder listing returned",
                len(listing.parentless_folder_emails),
                len(listing.unresolved_parents),
            )
        while listing.parentless_folder_emails:
            batch = _take(listing.parentless_folder_emails, PARENT_READ_BATCH_SIZE)
            nodes = [
                node
                for node in cast(
                    list[HierarchyNode | None],
                    run_functions_tuples_in_parallel(
                        [
                            (
                                self._read_parentless_folder,
                                (
                                    folder_id,
                                    email,
                                    checkpoint,
                                    permission_sync_context,
                                ),
                            )
                            for folder_id, email in batch.items()
                        ],
                        max_workers=DRIVE_FETCH_WORKERS,
                    ),
                )
                if node is not None
            ]
            for node in nodes:
                parent_id = node.raw_parent_id
                if parent_id and parent_id not in seen and parent_id not in walked:
                    listing.add_parent_reader(parent_id, batch[node.raw_node_id])
            # Also when no read gave a node: the consumer checks its stop
            # signal and reports progress for each batch.
            yield nodes
        while listing.unresolved_parents:
            batch = {
                folder_id: self._parent_readers(checkpoint, listing, parent)
                for folder_id, parent in _take(
                    listing.unresolved_parents, PARENT_READ_BATCH_SIZE
                ).items()
                if folder_id not in seen
            }
            results = cast(
                list[_FolderRead],
                run_functions_tuples_in_parallel(
                    [
                        (
                            self._read_unlisted_folder,
                            (
                                folder_id,
                                emails,
                                checkpoint,
                                permission_sync_context,
                            ),
                        )
                        for folder_id, emails in batch.items()
                    ],
                    max_workers=DRIVE_FETCH_WORKERS,
                ),
            )
            nodes = []
            for (folder_id, emails), read in zip(batch.items(), results, strict=True):
                if read.node is not None:
                    nodes.append(read.node)
                parent_id = read.parent_id
                if (
                    parent_id is not None
                    and read.reader is not None
                    and parent_id not in seen
                    and parent_id not in walked
                ):
                    # The user who read the folder first: that user can
                    # usually read its parent too.
                    for email in [read.reader, *emails]:
                        listing.add_parent_reader(
                            parent_id, email, drive_id=read.drive_id
                        )
                logger.debug(
                    "Read unlisted folder %s as %s of %s",
                    folder_id,
                    read.reader,
                    emails,
                )
            yield nodes

    def _read_parentless_folder(
        self,
        folder_id: str,
        email: str,
        checkpoint: GoogleDriveCheckpoint,
        permission_sync_context: PermissionSyncContext | None,
    ) -> HierarchyNode | None:
        """The node of a folder listed with no parent, when the lister or the
        admin can now see its parent. None leaves the folder at the root."""
        field_type = (
            DriveFileFieldType.WITH_PERMISSIONS
            if permission_sync_context
            else DriveFileFieldType.STANDARD
        )
        folder = self._get_folder_metadata(
            folder_id, email, field_type, checkpoint.failed_folder_ids_by_email
        )
        if folder is None or not _get_parent_id_from_file(folder):
            return None
        return self._folder_node(
            folder, permission_sync_context, raw_id=folder_id, reader_email=email
        )

    def _read_unlisted_folder(
        self,
        folder_id: str,
        emails: list[str],
        checkpoint: GoogleDriveCheckpoint,
        permission_sync_context: PermissionSyncContext | None,
    ) -> _FolderRead:
        """The node for one folder, and the parent to read next. Reads as each
        of ``emails`` and then as the admin, until one read shows the
        folder's parent or shows a drive root. A user who cannot see the
        parent gets the folder with no parent, so the reads go on to the next
        user. When no read shows the parent, the first read gives the node
        with no parent. A folder that no one can read is not marked as seen:
        a later child that names it adds readers for another try. A folder
        with no parent is not marked as seen either, for the same reason."""
        field_type = (
            DriveFileFieldType.WITH_PERMISSIONS
            if permission_sync_context
            else DriveFileFieldType.STANDARD
        )
        folder: GoogleDriveFileType | None = None
        email = ""
        parentless: tuple[GoogleDriveFileType, str] | None = None
        for reader in emails:
            read = self._get_folder_metadata(
                folder_id, reader, field_type, checkpoint.failed_folder_ids_by_email
            )
            if read is None:
                continue
            if (
                _get_parent_id_from_file(read)
                or _is_shared_drive_root(read)
                or self._is_my_drive_root(read, reader)
            ):
                folder, email = read, reader
                break
            if parentless is None:
                parentless = (read, reader)
        if folder is None and parentless is not None:
            if folder_id in checkpoint.seen_hierarchy_node_raw_ids:
                return _FolderRead(None, None, None, None)
            folder, email = parentless
            node = self._folder_node(
                folder, permission_sync_context, raw_id=folder_id, reader_email=email
            )
            return _FolderRead(node, None, email, folder.get("driveId"))
        if folder is None:
            # Documents under it keep their STUB parent.
            return _FolderRead(None, None, None, None)
        node = self._folder_node(
            folder, permission_sync_context, raw_id=folder_id, reader_email=email
        )
        if checkpoint.listing is not None:
            _remember_folder_name(
                checkpoint.listing,
                folder_id,
                folder.get("name", "Unknown"),
                node.raw_parent_id,
            )
        if checkpoint.seen_hierarchy_node_raw_ids.check_and_add(folder_id):
            return _FolderRead(None, None, None, None)
        drive_id = folder.get("driveId")
        if _is_shared_drive_root(folder):
            drive_name = self._get_shared_drive_name(
                folder_id,
                self._listing_drive_readers(checkpoint, folder_id, [email, *emails]),
            )
            if drive_name:
                node.display_name = drive_name
            node.node_type = HierarchyNodeType.SHARED_DRIVE
            checkpoint.fully_walked_hierarchy_node_raw_ids.add(folder_id)
            return _FolderRead(node, None, email, drive_id)
        if self._is_my_drive_root(folder, email):
            checkpoint.fully_walked_hierarchy_node_raw_ids.add(folder_id)
            return _FolderRead(node, None, email, drive_id)
        return _FolderRead(node, node.raw_parent_id, email, drive_id)

    def _retrieve_all_slim_docs_impl(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
        include_permissions: bool = True,
        for_pruning: bool = False,
        checkpoint: GoogleDriveCheckpoint | None = None,
        on_checkpoint: Callable[[GoogleDriveCheckpoint], None] | None = None,
    ) -> GenerateSlimDocumentOutput:
        """Runs the listing to its end in this process, one call at a time.
        ``for_pruning`` raises ``UnreachableTargetsError`` at the end when a
        requested target was not listed."""
        try:
            if checkpoint is None:
                checkpoint = self.build_dummy_checkpoint()
            # The shard engine lists [start, end). A file edited during the
            # listing moves past the end. Pruning reads a missing file as
            # deleted, and permission sync would keep its old permissions. So
            # a listing with no end from the caller finishes with a pass with
            # no upper bound, and it is complete only after that pass.
            last_pass = end is None
            while True:
                while not _listing_done(checkpoint):
                    yield from self._extract_slim_docs_from_google_drive(
                        checkpoint=checkpoint,
                        start=start,
                        end=end,
                        callback=callback,
                        include_permissions=include_permissions,
                    )
                    # The caller consumed every batch yielded so far before
                    # this resumed
                    if on_checkpoint and not _listing_done(checkpoint):
                        on_checkpoint(checkpoint)
                    # A pass ends after a budget even when every file was
                    # filtered or none changed, so it counts as progress
                    _stop_or_report_progress(callback, "_retrieve_all_slim_docs_impl")
                if not last_pass or checkpoint.listing is None:
                    break
                last_pass = False
                open_window_end(checkpoint.listing)
                # A file that the first pass claimed and that was edited after
                # it must be listed again, with its new permissions. The
                # claims of the last pass still dedup inside it.
                checkpoint.retrieved_drive_file_ids = set()
            if for_pruning and checkpoint.unreachable_target_ids:
                raise UnreachableTargetsError(
                    "Refusing to report a complete listing: requested targets "
                    f"{sorted(checkpoint.unreachable_target_ids)} are not visible "
                    "to any user."
                )
            logger.info("Drive slim doc retrieval complete")
        except Exception as e:
            if self._integration_token_source is not None:
                _raise_if_token_refused(e)
            if MISSING_SCOPES_ERROR_STR in str(e):
                raise PermissionError(ONYX_SCOPE_INSTRUCTIONS) from e
            raise

    @override
    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        return self._retrieve_all_slim_docs_impl(
            start=start,
            end=end,
            callback=callback,
            include_permissions=False,
            for_pruning=True,
        )

    def retrieve_all_slim_docs_perm_sync(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
        checkpoint: GoogleDriveCheckpoint | None = None,
        on_checkpoint: Callable[[GoogleDriveCheckpoint], None] | None = None,
    ) -> GenerateSlimDocumentOutput:
        """``checkpoint`` resumes a stopped crawl. ``on_checkpoint`` receives the
        crawl state at each point where it can resume without skipping files."""
        return self._retrieve_all_slim_docs_impl(
            start=start,
            end=end,
            callback=callback,
            include_permissions=True,
            checkpoint=checkpoint,
            on_checkpoint=on_checkpoint,
        )

    @override
    def retrieve_slim_docs_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: GoogleDriveCheckpoint,
        include_permissions: bool = False,
    ) -> SlimCheckpointOutput[GoogleDriveCheckpoint]:
        """One call of the slim listing, for indexing. The call ends only at
        its time or file budget (CALL_BUDGET_SECONDS, CALL_BUDGET_FILES). The
        returned checkpoint covers exactly the stubs this call yielded."""
        if self._credentials_missing():
            raise RuntimeError(
                "Credentials missing, should not call this method before calling load_credentials"
            )
        checkpoint = copy.deepcopy(checkpoint)
        failures: list[ConnectorFailure] = []
        try:
            # Closed also when the caller stops early, so the listing threads
            # stop now.
            with closing(
                self._extract_slim_docs_from_google_drive(
                    checkpoint=checkpoint,
                    start=start,
                    end=end,
                    include_permissions=include_permissions,
                    stub_failures=failures,
                )
            ) as batches:
                for batch in batches:
                    yield from failures
                    failures.clear()
                    yield from batch
            yield from failures
        except Exception as e:
            if self._integration_token_source is not None:
                _raise_if_token_refused(e)
            if MISSING_SCOPES_ERROR_STR in str(e):
                raise PermissionError(ONYX_SCOPE_INSTRUCTIONS) from e
            raise
        if _listing_done(checkpoint):
            checkpoint.has_more = False
        return checkpoint

    def _plan_listing(
        self,
        checkpoint: GoogleDriveCheckpoint,
        start: SecondsSinceUnixEpoch | None,
        end: SecondsSinceUnixEpoch | None,
    ) -> DriveListingState:
        """Sets up ``checkpoint.listing`` for this call and returns it. With
        no ``end``, a new listing ends now and a started one keeps its end.

        The first call plans the partitions: shared drives, then My Drives,
        then the files shared with each user, then the requested folders
        (including requested drive ids that are folders). An OAuth credential
        lists as its one user."""
        state = checkpoint.listing
        if state is None:
            # A new attempt, or a checkpoint of the serial listing that this
            # version removed. Its claims and progress do not apply, so the
            # attempt lists again from its window start.
            _drop_listing_state(checkpoint)
            # The serial listing could send a folder with no parent, and it
            # kept no record to repair that. Send each folder node again.
            checkpoint.seen_hierarchy_node_raw_ids = ThreadSafeSet()
        t0, t1 = window_ms(start or 0, time.time() if end is None else end)
        if state is not None and state.window_t0 != t0:
            logger.warning(
                "The listing window start changed from %s to %s; listing again "
                "from the start.",
                state.window_t0,
                t0,
            )
            state = None
            _drop_listing_state(checkpoint)
        if state is not None:
            if end is not None:
                extend_window(state, t1)
            return state

        self._run_inventory(checkpoint)
        partitions = [
            ListingPartition(kind=ListingPartitionKind.SHARED_DRIVE, key=drive_id)
            for drive_id in checkpoint.drive_ids_to_retrieve or []
        ]
        if self._is_service_account:
            user_emails = self._my_drive_partition_emails(checkpoint)
            shared_with_emails = (
                user_emails if self.include_files_shared_with_me else []
            )
        else:
            oauth_user = [self.primary_admin_email]
            user_emails = oauth_user if self.include_my_drives else []
            shared_with_emails = oauth_user if self.include_files_shared_with_me else []
        partitions.extend(
            ListingPartition(kind=ListingPartitionKind.MY_DRIVE, key=email)
            for email in user_emails
        )
        partitions.extend(
            ListingPartition(kind=ListingPartitionKind.SHARED_WITH_USER, key=email)
            for email in shared_with_emails
        )
        partitions.extend(
            ListingPartition(kind=ListingPartitionKind.FOLDER_SUBTREE, key=folder_id)
            for folder_id in checkpoint.folder_ids_to_retrieve or []
        )
        state = DriveListingState(
            window_t0=t0, window_t1=t1, pending_partitions=partitions
        )
        checkpoint.listing = state
        logger.info("Parallel listing: %s partitions planned", len(partitions))
        return state

    def _fetch_drive_items(
        self,
        checkpoint: GoogleDriveCheckpoint,
        include_permissions: bool = False,
        inline: bool = False,
        permissions_read_later: bool = False,
    ) -> Generator[RetrievedDriveFile, None, None]:
        """One call of the listing (``ParallelDriveLister``), for a service
        account and for OAuth. ``_plan_listing`` runs first. Counts the files
        that pass the metadata check. The engine asks for permissions only
        when ``include_permissions`` or the link-only filter needs them, and
        never with ``permissions_read_later`` (the stub listing: conversion
        reads them). With ``inline``, the caller converts each file in this
        call."""

        def choose_drive_principal(
            drive_id: str, busy: Collection[str]
        ) -> tuple[str | None, bool]:
            if not self._is_service_account:
                # The OAuth user is the only principal. Its drives come from
                # its own drives.list, so it is a member: the listing is
                # complete.
                return self.primary_admin_email, True
            return self._choose_drive_principal(drive_id, checkpoint, busy)

        def check_impersonation(email: str) -> tuple[bool, list[RetrievedDriveFile]]:
            if not self._is_service_account:
                return True, []
            failures: list[RetrievedDriveFile] = []
            gate = self._impersonation_gate(email, checkpoint)
            while True:
                try:
                    failures.append(next(gate))
                except StopIteration as stop:
                    return bool(stop.value), failures

        def impersonation_failed(
            email: str, error: GoogleDriveRefreshError
        ) -> list[RetrievedDriveFile]:
            if not self._is_service_account:
                # No other principal can list the OAuth user's files. A
                # partial listing would read as deleted files.
                raise error
            return list(self._impersonation_failed(email, error, checkpoint))

        def listing_denied(
            partition: ListingPartition, email: str, error: GoogleDriveHttpError
        ) -> list[RetrievedDriveFile]:
            if not self._is_service_account:
                # No other principal can list the OAuth user's files. A
                # denied page read as empty would read as deleted files.
                raise error
            logger.warning(
                "Drive denied the %s listing of %s as %s: %s",
                partition.kind.value,
                partition.key,
                email,
                error,
            )
            keyed_by_parent = partition.kind in (
                ListingPartitionKind.SHARED_DRIVE,
                ListingPartitionKind.FOLDER_SUBTREE,
            )
            if not keyed_by_parent:
                # The lister marks a denied drive or folder. A denied user
                # partition is marked here, so the counts are partial.
                checkpoint.denied_listing_emails.add(email)
            return [
                RetrievedDriveFile(
                    drive_file={},
                    user_email=email,
                    parent_id=partition.key if keyed_by_parent else None,
                    error=error,
                )
            ]

        def admit_file(drive_file: GoogleDriveFileType, exact: bool) -> bool:
            return self._admit_file(checkpoint, drive_file, exact)

        def plan_folder_target(
            folder_id: str, covered_drive_ids: Collection[str]
        ) -> FolderTargetPlan:
            def covered_drive(metadata: GoogleDriveFileType) -> str | None:
                drive_id = metadata.get("driveId")
                if isinstance(drive_id, str) and drive_id in covered_drive_ids:
                    return drive_id
                return None

            if not self._is_service_account:
                # The OAuth user is the only principal.
                metadata = self.ops.probe_target(
                    user_email=self.primary_admin_email, target_id=folder_id
                )
                if metadata is None:
                    return FolderTargetPlan()
                return FolderTargetPlan(
                    principals=[self.primary_admin_email],
                    covered_drive_id=covered_drive(metadata),
                )
            found = self._find_target_viewer(folder_id, checkpoint)
            if found is None:
                return FolderTargetPlan()
            viewer, metadata = found
            return FolderTargetPlan(
                principals=self._target_principals(
                    folder_id, viewer, metadata, checkpoint
                ),
                covered_drive_id=covered_drive(metadata),
            )

        lister = ParallelDriveLister(
            ops=self.ops,
            checkpoint=checkpoint,
            # Without permissions, Drive can serve 1000 files a page.
            field_type=(
                DriveFileFieldType.WITH_PERMISSIONS
                if (include_permissions or self.exclude_domain_link_only)
                and not permissions_read_later
                else DriveFileFieldType.STANDARD
            ),
            requested_shared_drive_ids=self._requested_shared_drive_ids,
            choose_drive_principal=choose_drive_principal,
            check_impersonation=check_impersonation,
            impersonation_failed=impersonation_failed,
            listing_denied=listing_denied,
            admit_file=admit_file,
            plan_folder_target=plan_folder_target,
            inline=inline,
            shared_with_all_drives=(
                not self._is_service_account
                and self.include_shared_drives
                and self.include_my_drives
                and self.include_files_shared_with_me
            ),
        )
        state = checkpoint.listing
        if state is None:
            raise RuntimeError("The listing has no state")
        with closing(lister.run()) as files:
            for file in files:
                if (
                    file.error is None
                    and self._listing_skip_reason(file.drive_file) is None
                ):
                    _count_listed_file(state, file.drive_file)
                yield file

    def validate_connector_settings(self) -> None:
        if self._ops is None:
            raise ConnectorMissingCredentialError(
                "Google Drive credentials not loaded."
            )

        if self._credentials_missing():
            raise ConnectorValidationError(
                "Primary admin email not found in credentials. Ensure DB_CREDENTIALS_PRIMARY_ADMIN_KEY is set."
            )

        try:
            next(
                self.ops.list_files(
                    variant=DriveCorpus.USER,
                    user_email=self.primary_admin_email,
                    fields="nextPageToken, files(id)",
                    page_size=1,
                    max_num_pages=1,
                ),
                None,
            )

            if self._is_service_account:
                # default is ~17mins of retries, don't do that here since this is called from
                # the UI
                retry_builder(tries=3, delay=0.1)(self.ops.get_root_folder_id)(
                    user_email=self.primary_admin_email
                )

        except GoogleDriveHttpError as e:
            status_code = e.status_code
            if e.rate_limited:
                # Google refused the call for its rate, after the retries.
                # The credential is fine, so the pair must not become
                # invalid.
                raise UnexpectedValidationError(
                    f"Google Drive refused the validation call for its rate: {e}"
                ) from e
            if status_code == 401:
                raise CredentialExpiredError(
                    "Invalid or expired Google Drive credentials (401)."
                )
            if is_transient_google_error(e):
                # A server error says nothing about the settings: the pair
                # must not be paused for it.
                raise UnexpectedValidationError(
                    f"Google Drive could not answer the validation call: {e}"
                ) from e
            elif status_code == 403:
                raise InsufficientPermissionsError(
                    "Google Drive app lacks required permissions (403). "
                    "Please ensure the necessary scopes are granted and Drive "
                    "apps are enabled."
                )
            else:
                raise ConnectorValidationError(
                    f"Unexpected Google Drive error (status={status_code}): {e}"
                )

        except (ConnectorStopSignal, CredentialExpiredError):
            # A token user's lookup (``primary_admin_email``) raises
            # CredentialExpiredError for a refused token.
            raise
        except Exception as e:
            if MISSING_SCOPES_ERROR_STR in str(e):
                raise InsufficientPermissionsError(
                    f"Google Drive credentials are missing required scopes. {ONYX_SCOPE_INSTRUCTIONS}"
                )
            if is_transient_google_error(e) or isinstance(
                e, (*GOOGLE_CONNECTION_ERRORS, *TRANSIENT_CONNECTION_ERRORS)
            ):
                raise UnexpectedValidationError(
                    f"Google Drive could not be reached for the validation call: {e}"
                ) from e
            raise ConnectorValidationError(
                f"Unexpected error during Google Drive validation: {e}"
            )

    def probe_directory_admin_permission(self) -> None:
        """Verify the configured primary admin can call the Workspace directory API.

        Required for permission sync, which calls
        `admin.directory.users.get` to enumerate Workspace users and groups.
        A 403 here predicts the same 403 in `_get_drive_members` mid-sync, so
        misconfigured connectors fail at creation time instead of generating a
        steady stream of `PermissionError` log lines on every group-sync tick.
        """
        try:
            self.ops.get_admin_user()
        except GoogleDriveHttpError as e:
            status_code = e.status_code
            if e.rate_limited:
                raise UnexpectedValidationError(
                    "The Google Workspace directory API refused the probe for "
                    f"its rate: {e}"
                ) from e
            if status_code == 403:
                raise InsufficientPermissionsError(
                    f"Primary admin {self.primary_admin_email} is not authorized "
                    "on the Google Workspace directory API. Reconnect the connector "
                    "with an account that has admin directory access."
                )
            if status_code == 401:
                raise CredentialExpiredError(
                    "Invalid or expired Google Drive credentials (401)."
                )
            raise ConnectorValidationError(
                f"Unexpected Google Workspace directory API error (status={status_code}): {e}"
            )
        except ConnectorStopSignal:
            raise
        except Exception as e:
            if MISSING_SCOPES_ERROR_STR in str(e):
                raise InsufficientPermissionsError(
                    f"Google Drive credentials are missing required scopes. {ONYX_SCOPE_INSTRUCTIONS} Full error: {e}"
                )
            raise ConnectorValidationError(
                f"Unexpected error during Google Workspace directory API probe: {e}"
            )

    @override
    def listing_counts(self, checkpoint: GoogleDriveCheckpoint) -> ListingCounts | None:
        state = checkpoint.listing
        if state is None:
            return None
        # A shared drive that was listed only in part, a requested drive or
        # folder that no user could reach, a user whose My Drive could not
        # be listed as them, or a user listing that Drive denied leaves files
        # out of the count.
        failed_users = {
            email.lower() for email in checkpoint.failed_impersonation_emails
        }
        unlisted_my_drives = any(
            email.lower() in failed_users
            for email in self._my_drive_partition_emails(checkpoint)
        )
        return ListingCounts(
            docs_by_type=state.docs_by_type,
            bytes_by_type=state.bytes_by_type,
            partial=bool(
                checkpoint.incomplete_drive_ids
                or checkpoint.unreachable_target_ids
                or unlisted_my_drives
                or checkpoint.denied_listing_emails
            ),
        )

    @override
    def build_dummy_checkpoint(self) -> GoogleDriveCheckpoint:
        return GoogleDriveCheckpoint(retrieved_drive_file_ids=set(), has_more=True)

    @override
    def validate_checkpoint_json(self, checkpoint_json: str) -> GoogleDriveCheckpoint:
        return GoogleDriveCheckpoint.model_validate_json(checkpoint_json)


def get_credentials_from_env(email: str, oauth: bool) -> dict:
    if oauth:
        raw_credential_string = os.environ["GOOGLE_DRIVE_OAUTH_CREDENTIALS_JSON_STR"]
    else:
        raw_credential_string = os.environ["GOOGLE_DRIVE_SERVICE_ACCOUNT_JSON_STR"]

    refried_credential_string = json.dumps(json.loads(raw_credential_string))

    DB_CREDENTIALS_DICT_TOKEN_KEY = "google_tokens"
    DB_CREDENTIALS_DICT_SERVICE_ACCOUNT_KEY = "google_service_account_key"
    DB_CREDENTIALS_PRIMARY_ADMIN_KEY = "google_primary_admin"
    DB_CREDENTIALS_AUTHENTICATION_METHOD = "authentication_method"
    cred_key = (
        DB_CREDENTIALS_DICT_TOKEN_KEY
        if oauth
        else DB_CREDENTIALS_DICT_SERVICE_ACCOUNT_KEY
    )
    return {
        cred_key: refried_credential_string,
        DB_CREDENTIALS_PRIMARY_ADMIN_KEY: email,
        DB_CREDENTIALS_AUTHENTICATION_METHOD: "uploaded",
    }


class CheckpointOutputWrapper:
    """
    Wraps a CheckpointOutput generator to give things back in a more digestible format.
    The connector format is easier for the connector implementor (e.g. it enforces exactly
    one new checkpoint is returned AND that the checkpoint is at the end), thus the different
    formats.
    """

    def __init__(self) -> None:
        self.next_checkpoint: GoogleDriveCheckpoint | None = None

    def __call__(
        self,
        checkpoint_connector_generator: CheckpointOutput[GoogleDriveCheckpoint],
    ) -> Generator[
        tuple[Document | None, ConnectorFailure | None, GoogleDriveCheckpoint | None],
        None,
        None,
    ]:
        def _inner_wrapper(
            checkpoint_connector_generator: CheckpointOutput[GoogleDriveCheckpoint],
        ) -> CheckpointOutput[GoogleDriveCheckpoint]:
            self.next_checkpoint = yield from checkpoint_connector_generator
            return self.next_checkpoint  # not used

        for document_or_failure in _inner_wrapper(checkpoint_connector_generator):
            if isinstance(document_or_failure, Document):
                yield document_or_failure, None, None
            elif isinstance(document_or_failure, ConnectorFailure):
                yield None, document_or_failure, None
            else:
                raise ValueError(
                    f"Invalid document_or_failure type: {type(document_or_failure)}"
                )

        if self.next_checkpoint is None:
            raise RuntimeError(
                "Checkpoint is None. This should never happen - the connector should always return a checkpoint."
            )

        yield None, None, self.next_checkpoint


def yield_all_docs_from_checkpoint_connector(
    connector: GoogleDriveConnector,
    start: SecondsSinceUnixEpoch,
    end: SecondsSinceUnixEpoch,
) -> Iterator[Document | ConnectorFailure]:
    num_iterations = 0

    checkpoint = connector.build_dummy_checkpoint()
    while checkpoint.has_more:
        doc_batch_generator = CheckpointOutputWrapper()(
            connector.load_from_checkpoint(start, end, checkpoint)
        )
        for document, failure, next_checkpoint in doc_batch_generator:
            if failure is not None:
                yield failure
            if document is not None:
                yield document
            if next_checkpoint is not None:
                checkpoint = next_checkpoint

        num_iterations += 1
        if num_iterations > 100_000:
            raise RuntimeError("Too many iterations. Infinite loop?")


if __name__ == "__main__":
    import time

    creds = get_credentials_from_env(
        os.environ["GOOGLE_DRIVE_PRIMARY_ADMIN_EMAIL"], False
    )
    connector = GoogleDriveConnector(
        include_shared_drives=True,
        shared_drive_urls=None,
        include_my_drives=True,
        my_drive_emails=None,
        shared_folder_urls=None,
        include_files_shared_with_me=True,
        specific_user_emails=None,
    )
    connector.load_credentials(creds)
    max_fsize = 0
    biggest_fsize = 0
    num_errors = 0
    start_time = time.time()
    with open("stats.txt", "w") as f:
        for num, doc_or_failure in enumerate(
            yield_all_docs_from_checkpoint_connector(connector, 0, time.time())
        ):
            if num % 200 == 0:
                f.write(f"Processed {num} files\n")
                f.write(f"Max file size: {max_fsize / 1000_000:.2f} MB\n")
                f.write(f"Time so far: {time.time() - start_time:.2f} seconds\n")
                f.write(
                    f"Docs per minute: {num / (time.time() - start_time) * 60:.2f}\n"
                )
                biggest_fsize = max(biggest_fsize, max_fsize)
                max_fsize = 0
            if isinstance(doc_or_failure, Document):
                max_fsize = max(max_fsize, sys.getsizeof(doc_or_failure))
            elif isinstance(doc_or_failure, ConnectorFailure):
                num_errors += 1
        print(f"Num errors: {num_errors}")
        print(f"Biggest file size: {biggest_fsize / 1000_000:.2f} MB")
        print(f"Time taken: {time.time() - start_time:.2f} seconds")
