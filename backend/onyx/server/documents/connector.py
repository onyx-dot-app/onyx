import hashlib
import json
import math
import mimetypes
import os
import zipfile
from datetime import datetime
from io import BytesIO
from typing import IO, Annotated, Any, cast

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Query,
    Request,
    Response,
    UploadFile,
)
from google.oauth2.credentials import Credentials
from pydantic import BaseModel
from sqlalchemy.orm import Session

from onyx.auth.email_utils import send_email
from onyx.auth.permission_projection import cc_pair_permissions
from onyx.auth.permissions import (
    get_effective_permissions,
    has_global_permission,
    require_permission,
)
from onyx.auth.scoped_permissions import assert_within_scope
from onyx.auth.users import current_chat_accessible_user
from onyx.background.celery.tasks.beat_schedule import BEAT_EXPIRES_DEFAULT
from onyx.background.celery.tasks.pruning.tasks import try_creating_prune_generator_task
from onyx.background.celery.versioned_apps.client import app as client_app
from onyx.configs.app_configs import (
    EMAIL_CONFIGURED,
    ENABLED_CONNECTOR_TYPES,
    MOCK_CONNECTOR_FILE_PATH,
    WEB_DOMAIN,
)
from onyx.configs.constants import (
    CHECK_FOR_INDEXING_EXPIRES_SECONDS,
    ONYX_METADATA_FILENAME,
    PUBLIC_API_TAGS,
    DocumentSource,
    FileOrigin,
    MilestoneRecordType,
    OnyxCeleryPriority,
    OnyxCeleryTask,
)
from onyx.connectors.credential_families import (
    is_credential_usable_for_source,
    to_source_credential_json,
)
from onyx.connectors.event_inbox.models import WebhookSourceSpec
from onyx.connectors.event_inbox.source_registry import (
    registered_webhook_sources,
    webhook_callback_url,
)
from onyx.connectors.event_inbox.sources import load_event_sources
from onyx.connectors.exceptions import ConnectorValidationError, ValidationError
from onyx.connectors.factory import (
    validate_ccpair_for_user,
    validate_connector_config,
    validate_connector_credential_bindings,
)
from onyx.connectors.google_utils.google_auth import (
    GoogleUnreachableError,
    get_google_oauth_creds,
)
from onyx.connectors.google_utils.google_kv import (
    build_service_account_creds,
    get_auth_url,
    update_credential_access_tokens,
    verify_csrf,
)
from onyx.connectors.google_utils.shared_constants import (
    DB_CREDENTIALS_DICT_TOKEN_KEY,
    GoogleOAuthAuthenticationMethod,
)
from onyx.connectors.pairing_access import validate_pairing_access
from onyx.connectors.registry import CONNECTOR_CLASS_MAP
from onyx.connectors.web.config import SITEMAP_PAGE_LIMIT
from onyx.db.connector import (
    create_connector,
    delete_connector,
    discard_connector_if_unpaired,
    fetch_connector_by_id,
    fetch_connectors,
    fetch_unique_document_sources,
    get_connector_credential_ids,
    mark_ccpair_with_indexing_trigger,
    update_connector,
)
from onyx.db.connector_credential_pair import (
    CCPairAccessLevel,
    add_credential_to_connector,
    fetch_connector_credential_pair_for_connector,
    get_cc_pair_groups_for_ids,
    get_cc_pair_ids_for_connector,
    get_connector_credential_pair,
    get_connector_credential_pair_for_user,
    get_connector_credential_pairs_for_user,
    get_connector_credential_pairs_for_user_parallel,
    get_managed_cc_pair_ids,
    verify_user_can_edit_connector,
    verify_user_can_manage_all_cc_pairs,
)
from onyx.db.connector_edit_requests import request_prune__no_commit
from onyx.db.connector_event_inbox import get_active_event_cc_pairs
from onyx.db.credentials import (
    create_credential,
    discard_credential_if_unpaired,
    fetch_credential_by_id_for_user,
    promote_draft_credential,
    restore_draft_credential,
)
from onyx.db.deletion_attempt import check_deletion_attempt_is_allowed
from onyx.db.document import get_document_counts_for_all_cc_pairs
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import (
    AccessType,
    ConnectorCredentialPairStatus,
    ConnectorManageRole,
    IndexingMode,
    Permission,
    ProcessingMode,
    UsageType,
)
from onyx.db.federated import fetch_all_federated_connectors_parallel
from onyx.db.file_record import (
    get_filerecords_by_file_ids,
    update_filerecord_file_sizes,
)
from onyx.db.index_attempt import (
    get_index_attempts_for_cc_pair,
    get_latest_index_attempts_by_status,
    get_latest_index_attempts_parallel,
    get_latest_successful_index_attempts_parallel,
)
from onyx.db.models import (
    ConnectorCredentialPair,
    FederatedConnector,
    FileRecord,
    IndexAttempt,
    IndexingStatus,
    User,
)
from onyx.db.search_settings import raise_if_port_reindex_in_progress
from onyx.db.usage import UsageLimitExceededError, count_connectors
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_processing.zip_limits import (
    MAX_ZIP_MEMBER_DECOMPRESSED_BYTES,
    ZipSizeLimitError,
    assert_zip_within_limits,
    read_zip_member,
)
from onyx.file_store.constants import (
    CONTENT_SHA256_METADATA_KEY,
    STAGED_FOR_CC_PAIR_METADATA_KEY,
)
from onyx.file_store.file_store import (
    FILE_SIZE_MISSING_SENTINEL,
    FileStore,
    get_default_file_store,
)

# no-direct-redis: allow client for a Celery task helper
from onyx.redis.redis_pool import get_redis_client
from onyx.redis.redis_tenant_work_gating import maybe_mark_tenant_active
from onyx.server.documents.capability_check_runs import (
    start_capability_checks_for_new_credential,
)
from onyx.server.documents.cc_pair import authorize_pairing
from onyx.server.documents.credential import (
    assert_credential_sharing_allowed,
    credential_ids_to_mask,
)
from onyx.server.documents.draft_credentials import resolve_form_credential
from onyx.server.documents.models import (
    AuthStatus,
    AuthUrl,
    ConnectorBase,
    ConnectorCredentialPairIdentifier,
    ConnectorFileInfo,
    ConnectorFilesResponse,
    ConnectorGroupRestrictionsStatus,
    ConnectorIndexingStatusLite,
    ConnectorIndexingStatusLiteResponse,
    ConnectorRequestSubmission,
    ConnectorSnapshot,
    ConnectorStatus,
    ConnectorUpdateRequest,
    ConnectorWithCredentialCreateRequest,
    CredentialBase,
    CredentialSharing,
    CredentialSnapshot,
    DocsCountOperator,
    EventSourceSnapshot,
    FailedConnectorIndexingStatus,
    FileUploadResponse,
    GDriveCallback,
    GmailCallback,
    GoogleServiceAccountCredentialRequest,
    IndexedSourcesResponse,
    IndexingStatusRequest,
    ObjectCreationIdResponse,
    RunConnectorRequest,
    SourceSummary,
    StoredFileSize,
)
from onyx.server.federated.models import FederatedConnectorStatus
from onyx.server.models import CapUsage, PlaygroundCaps, StatusResponse
from onyx.server.security.store import get_security_settings
from onyx.server.usage_limits import (
    check_connector_cap,
    check_storage_limit,
    playground_cap,
    refuse_usage,
)
from onyx.server.utils_vector_db import require_vector_db
from onyx.utils.audit import (
    AuditAction,
    AuditOutcome,
    actor_from_user,
    emit_audit_event,
)
from onyx.utils.logger import setup_logger
from onyx.utils.telemetry import mt_cloud_telemetry
from onyx.utils.threadpool_concurrency import (
    CallableProtocol,
    run_functions_tuples_in_parallel,
)
from shared_configs.configs import IS_PLAYGROUND, PLAYGROUND_CONNECTOR_FILE_MAX_MB
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_GMAIL_CREDENTIAL_ID_COOKIE_NAME = "gmail_credential_id"
_GOOGLE_DRIVE_CREDENTIAL_ID_COOKIE_NAME = "google_drive_credential_id"
_INDEXING_STATUS_PAGE_SIZE = 10

SEEN_ZIP_DETAIL = "Only one zip file is allowed per file connector, \
use the ingestion APIs for multiple files"

MAX_UNZIPPED_BYTES = 500 * 1024 * 1024
_BYTES_PER_MB = 1024 * 1024
# Bytes one file uploaded to a File connector may have. None: no limit.
CONNECTOR_FILE_MAX_BYTES: int | None = (
    PLAYGROUND_CONNECTOR_FILE_MAX_MB * _BYTES_PER_MB if IS_PLAYGROUND else None
)
_CONNECTOR_UPLOAD_ORIGINS = frozenset(
    {FileOrigin.CONNECTOR, FileOrigin.CONNECTOR_FILE_UPLOAD}
)
_CONTENT_HASHED_ORIGINS = frozenset(
    {FileOrigin.CONNECTOR, FileOrigin.CONNECTOR_FILE_UPLOAD}
)
_HASH_CHUNK_BYTES = 1024 * 1024

router = APIRouter(prefix="/manage", dependencies=[Depends(require_vector_db)])


"""Admin only API endpoints"""


@router.put("/admin/connector/google-drive/service-account-credential")
def upsert_service_account_credential(
    service_account_credential_request: GoogleServiceAccountCredentialRequest,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> ObjectCreationIdResponse:
    """Create a credential from an uploaded service account key. Each call creates a new
    credential, so an instance can hold multiple service accounts."""
    credential_base = build_service_account_creds(
        DocumentSource.GOOGLE_DRIVE,
        service_account_key=service_account_credential_request.service_account_key,
        primary_admin_email=service_account_credential_request.google_primary_admin,
        name="Service Account (uploaded)",
    )
    credential = create_credential(
        credential_data=credential_base, user=user, db_session=db_session
    )
    return ObjectCreationIdResponse(id=credential.id)


@router.put("/admin/connector/gmail/service-account-credential")
def upsert_gmail_service_account_credential(
    service_account_credential_request: GoogleServiceAccountCredentialRequest,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> ObjectCreationIdResponse:
    """Create a credential from an uploaded service account key. Each call creates a new
    credential, so an instance can hold multiple service accounts."""
    credential_base = build_service_account_creds(
        DocumentSource.GMAIL,
        service_account_key=service_account_credential_request.service_account_key,
        primary_admin_email=service_account_credential_request.google_primary_admin,
    )
    credential = create_credential(
        credential_data=credential_base, user=user, db_session=db_session
    )
    return ObjectCreationIdResponse(id=credential.id)


@router.get("/connector-group-restrictions")
def get_connector_group_restrictions_status(
    _: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
) -> ConnectorGroupRestrictionsStatus:
    """Whether connector forms offer the data-access group restriction. Scoped
    managers read it here because the security settings API is admin-only."""
    return ConnectorGroupRestrictionsStatus(
        enabled=get_security_settings().allow_connector_group_restrictions
    )


@router.get("/admin/connector/google-drive/check-auth/{credential_id}")
def check_drive_tokens(
    credential_id: int,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> AuthStatus:
    db_credentials = fetch_credential_by_id_for_user(credential_id, user, db_session)
    if not db_credentials or not db_credentials.credential_json:
        return AuthStatus(authenticated=False)

    stored_json = db_credentials.credential_json.get_value(apply_mask=False)
    if not is_credential_usable_for_source(
        db_credentials.source, stored_json, DocumentSource.GOOGLE_DRIVE
    ):
        return AuthStatus(authenticated=False)
    credential_json = to_source_credential_json(
        DocumentSource.GOOGLE_DRIVE, stored_json
    )
    if DB_CREDENTIALS_DICT_TOKEN_KEY not in credential_json:
        return AuthStatus(authenticated=False)
    token_json_str = str(credential_json[DB_CREDENTIALS_DICT_TOKEN_KEY])
    try:
        google_drive_creds = get_google_oauth_creds(
            token_json_str=token_json_str,
            source=DocumentSource.GOOGLE_DRIVE,
        )
    except GoogleUnreachableError as e:
        # No answer from Google says nothing about the token.
        raise OnyxError(OnyxErrorCode.BAD_GATEWAY, str(e)) from e
    if google_drive_creds is None:
        return AuthStatus(authenticated=False)
    return AuthStatus(authenticated=True)


def save_zip_metadata_to_file_store(
    zf: zipfile.ZipFile,
    file_store: FileStore,
    file_metadata: dict[str, Any] | None = None,
    max_file_bytes: int | None = None,
) -> tuple[str | None, int]:
    """
    Extract .onyx_metadata.json from zip and save to file store.
    Return the file ID and decompressed size, or (None, 0) if absent.
    """
    try:
        metadata_file_info = zf.getinfo(ONYX_METADATA_FILENAME)
        metadata_bytes: bytes = read_zip_member(
            zf,
            metadata_file_info,
            max_bytes=min(
                MAX_ZIP_MEMBER_DECOMPRESSED_BYTES,
                MAX_UNZIPPED_BYTES,
                max_file_bytes or MAX_ZIP_MEMBER_DECOMPRESSED_BYTES,
            ),
        )
        try:
            json.loads(metadata_bytes)
        except json.JSONDecodeError as e:
            logger.warning("Unable to load %s: %s", ONYX_METADATA_FILENAME, e)
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"Unable to load {ONYX_METADATA_FILENAME}: {e}",
            )

        file_id = file_store.save_file(
            content=BytesIO(metadata_bytes),
            display_name=ONYX_METADATA_FILENAME,
            file_origin=FileOrigin.CONNECTOR_METADATA,
            file_type="application/json",
            file_metadata=file_metadata,
        )
        return file_id, len(metadata_bytes)
    except KeyError:
        logger.info("No %s file", ONYX_METADATA_FILENAME)
        return None, 0


def is_zip_file(file: UploadFile) -> bool:
    """
    Check if the file is a zip file by content type or filename.
    """
    return bool(
        (
            file.content_type
            and file.content_type.startswith(
                (
                    "application/zip",
                    "application/x-zip-compressed",  # May be this in Windows
                    "application/x-zip",
                    "multipart/x-zip",
                )
            )
        )
        or (file.filename and file.filename.lower().endswith(".zip"))
    )


def _sha256_of_stream(stream: IO[bytes]) -> str:
    """Reads the stream from its position and moves it back there."""
    start = stream.tell()
    digest = hashlib.sha256()
    while chunk := stream.read(_HASH_CHUNK_BYTES):
        digest.update(chunk)
    stream.seek(start)
    return digest.hexdigest()


def _uploaded_file_metadata(
    staged_for_cc_pair_id: int | None, content: IO[bytes] | None = None
) -> dict[str, Any] | None:
    """The record metadata of an upload: the sha256 of ``content`` when given,
    and the staged mark."""
    metadata: dict[str, Any] = {}
    if content is not None:
        metadata[CONTENT_SHA256_METADATA_KEY] = _sha256_of_stream(content)
    if staged_for_cc_pair_id is not None:
        metadata[STAGED_FOR_CC_PAIR_METADATA_KEY] = staged_for_cc_pair_id
    return metadata or None


def _should_process_file(file_path: str) -> bool:
    """False for a zip entry with a hidden part in its path, such as macOS
    metadata."""
    normalized_path = os.path.normpath(file_path)
    return not any(part.startswith(".") for part in normalized_path.split(os.sep))


def _upload_size(file: UploadFile) -> int:
    if file.size is not None:
        return file.size
    file.file.seek(0, os.SEEK_END)
    size = file.file.tell()
    file.file.seek(0)
    return size


def _upload_sizes(files: list[UploadFile], unzip: bool) -> list[StoredFileSize]:
    """Each file an upload stores, with its size. With ``unzip``, each file in
    a zip, by the size its entry declares; extraction enforces the real size."""
    sizes: list[StoredFileSize] = []
    for file in files:
        if not file.filename:
            continue
        file_sizes = [StoredFileSize(name=file.filename, size=_upload_size(file))]
        if unzip and is_zip_file(file):
            try:
                with zipfile.ZipFile(file.file, "r") as zf:
                    # By name, as the extraction reads them: a repeated name
                    # is saved from its last entry each time it is listed.
                    file_sizes = [
                        StoredFileSize(
                            name=os.path.basename(info.filename),
                            size=info.file_size,
                            charged=info.filename != ONYX_METADATA_FILENAME,
                        )
                        for info in map(zf.getinfo, zf.namelist())
                        if not info.is_dir()
                        and (
                            _should_process_file(info.filename)
                            # Saved too, though its name starts with a dot.
                            or info.filename == ONYX_METADATA_FILENAME
                        )
                    ]
            except zipfile.BadZipFile:
                # Not a zip after all: the save below reports it.
                pass
            file.file.seek(0)
        sizes.extend(file_sizes)
    return sizes


def _refuse_files_over(sizes: list[StoredFileSize], max_bytes: int) -> None:
    for file in sizes:
        if file.size > max_bytes:
            raise OnyxError(
                OnyxErrorCode.PAYLOAD_TOO_LARGE,
                f"This is a playground limit. {file.name} is "
                f"{-(-file.size // _BYTES_PER_MB)} MB, and the playground takes "
                f"files of up to {max_bytes // _BYTES_PER_MB} MB. Upload a "
                "smaller file, or talk to sales to raise it.",
            )


def _delete_saved_uploads(file_ids: list[str | None]) -> None:
    """Deletes the files a failed upload saved before it failed. The caller
    never learns their ids, and they would count toward the storage limit."""
    file_store = get_default_file_store()
    for file_id in file_ids:
        if file_id is None:
            continue
        try:
            file_store.delete_file(file_id, error_on_missing=False)
        except Exception:
            logger.exception("Could not delete %s after a failed upload", file_id)


def upload_files(
    files: list[UploadFile],
    file_origin: FileOrigin = FileOrigin.CONNECTOR,
    unzip: bool = True,
    staged_for_cc_pair_id: int | None = None,
) -> FileUploadResponse:
    """Saves the uploads to the file store. Connector files record the sha256
    of their bytes and are held to ``CONNECTOR_FILE_MAX_BYTES``. On the
    playground the upload is held to the tenant's storage limit
    (``check_storage_limit``). ``staged_for_cc_pair_id`` marks every saved
    file as staged for that pair's edit (see ``file_connector_staging``)."""
    max_file_bytes = (
        CONNECTOR_FILE_MAX_BYTES if file_origin in _CONNECTOR_UPLOAD_ORIGINS else None
    )
    if IS_PLAYGROUND:
        sizes = _upload_sizes(files, unzip)
        if max_file_bytes is not None:
            _refuse_files_over(sizes, max_file_bytes)
        check_storage_limit(
            get_current_tenant_id(), sum(file.size for file in sizes if file.charged)
        )

    hashes_content = file_origin in _CONTENT_HASHED_ORIGINS
    deduped_file_paths = []
    deduped_file_names = []
    zip_metadata_file_id: str | None = None
    try:
        file_store = get_default_file_store()
        seen_zip = False
        for file in files:
            if not file.filename:
                logger.warning("File has no filename, skipping")
                continue

            if is_zip_file(file):
                if seen_zip:
                    raise OnyxError(OnyxErrorCode.BAD_REQUEST, SEEN_ZIP_DETAIL)
                seen_zip = True

                # Validate the zip by opening it (catches corrupt/non-zip files)
                with zipfile.ZipFile(file.file, "r") as zf:
                    assert_zip_within_limits(zf, max_total_bytes=MAX_UNZIPPED_BYTES)
                    if unzip:
                        unzipped_bytes: int
                        zip_metadata_file_id, unzipped_bytes = (
                            save_zip_metadata_to_file_store(
                                zf,
                                file_store,
                                _uploaded_file_metadata(staged_for_cc_pair_id),
                                max_file_bytes,
                            )
                        )
                        for file_info in zf.namelist():
                            if zf.getinfo(file_info).is_dir():
                                continue

                            if not _should_process_file(file_info):
                                continue

                            sub_file_bytes: bytes = read_zip_member(
                                zf,
                                zf.getinfo(file_info),
                                max_bytes=min(
                                    MAX_ZIP_MEMBER_DECOMPRESSED_BYTES,
                                    MAX_UNZIPPED_BYTES - unzipped_bytes,
                                    max_file_bytes or MAX_ZIP_MEMBER_DECOMPRESSED_BYTES,
                                ),
                            )
                            unzipped_bytes += len(sub_file_bytes)

                            mime_type, __ = mimetypes.guess_type(file_info)
                            if mime_type is None:
                                mime_type = "application/octet-stream"

                            sub_file = BytesIO(sub_file_bytes)
                            file_id = file_store.save_file(
                                content=sub_file,
                                display_name=os.path.basename(file_info),
                                file_origin=file_origin,
                                file_type=mime_type,
                                file_metadata=_uploaded_file_metadata(
                                    staged_for_cc_pair_id,
                                    sub_file if hashes_content else None,
                                ),
                            )
                            deduped_file_paths.append(file_id)
                            deduped_file_names.append(os.path.basename(file_info))
                        continue

                # Store the zip as-is (unzip=False)
                file.file.seek(0)
                file_id = file_store.save_file(
                    content=file.file,
                    display_name=file.filename,
                    file_origin=file_origin,
                    file_type=file.content_type or "application/zip",
                    file_metadata=_uploaded_file_metadata(
                        staged_for_cc_pair_id, file.file if hashes_content else None
                    ),
                )
                deduped_file_paths.append(file_id)
                deduped_file_names.append(file.filename)
                continue

            file_id = file_store.save_file(
                content=file.file,
                display_name=file.filename,
                file_origin=file_origin,
                file_type=file.content_type or "text/plain",
                file_metadata=_uploaded_file_metadata(
                    staged_for_cc_pair_id, file.file if hashes_content else None
                ),
            )
            deduped_file_paths.append(file_id)
            deduped_file_names.append(file.filename)

    except ZipSizeLimitError as e:
        _delete_saved_uploads([*deduped_file_paths, zip_metadata_file_id])
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e
    except ValueError as e:
        _delete_saved_uploads([*deduped_file_paths, zip_metadata_file_id])
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))
    except Exception:
        _delete_saved_uploads([*deduped_file_paths, zip_metadata_file_id])
        raise
    return FileUploadResponse(
        file_paths=deduped_file_paths,
        file_names=deduped_file_names,
        zip_metadata_file_id=zip_metadata_file_id,
    )


# A page of the file list. The ceiling bounds the record lookup and the
# legacy size backfill that resolving a page costs.
_FILES_MAX_PAGE_SIZE = 200


def _normalize_file_names_for_backwards_compatibility(
    file_locations: list[str], file_names: list[str]
) -> list[str]:
    """
    Ensures file_names list is the same length as file_locations for backwards compatibility.
    In legacy data, file_names might not exist or be shorter than file_locations.
    If file_names is shorter, pads it with corresponding file_locations values.
    """
    return file_names + file_locations[len(file_names) :]


def _fetch_and_check_file_connector_cc_pair_permissions(
    connector_id: int,
    user: User,
    db_session: Session,
    access_level: CCPairAccessLevel,
) -> ConnectorCredentialPair:
    cc_pair = fetch_connector_credential_pair_for_connector(db_session, connector_id)
    if cc_pair is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND,
            "No Connector-Credential Pair found for this connector",
        )

    # The file list is connector config shared by every pair on the connector.
    if not verify_user_can_manage_all_cc_pairs(
        get_cc_pair_ids_for_connector(db_session, connector_id),
        db_session,
        user,
        access_level,
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Group managers can only act on connectors that a group they "
            "manage has the needed role on.",
        )
    return cc_pair


@router.post("/admin/connector/file/upload", tags=PUBLIC_API_TAGS)
def upload_files_api(
    files: list[UploadFile],
    unzip: bool = True,
    _: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
) -> FileUploadResponse:
    # No GATE 2: there is no resource to scope yet, since this only stores bytes and
    # returns ids. The manager is held to their groups when the credential is associated.
    return upload_files(files, FileOrigin.CONNECTOR_FILE_UPLOAD, unzip=unzip)


@router.get("/admin/connector/{connector_id}/files", tags=PUBLIC_API_TAGS)
def list_connector_files(
    connector_id: int,
    page_num: Annotated[int, Query(ge=0)] = 0,
    page_size: Annotated[int | None, Query(ge=1, le=_FILES_MAX_PAGE_SIZE)] = None,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> ConnectorFilesResponse:
    """One page of a file connector's files, in config order.

    ``total_items`` always counts every file. Without ``page_size`` the
    response holds all of them, which is what callers of the unpaginated
    endpoint still expect; a zip of thousands of files needs a page size.
    """
    connector = fetch_connector_by_id(connector_id, db_session)
    if connector is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Connector not found")

    if connector.source != DocumentSource.FILE:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST, "This endpoint only works with file connectors"
        )

    # READ is the obvious choice for a read, but its filter passes any public
    # connector, which would hand a manager file names outside their groups.
    _ = _fetch_and_check_file_connector_cc_pair_permissions(
        connector_id=connector_id,
        user=user,
        db_session=db_session,
        access_level=CCPairAccessLevel.OPERATE,
    )

    all_file_locations = connector.connector_specific_config.get("file_locations", [])
    file_names = connector.connector_specific_config.get("file_names", [])

    # Normalize file_names for backwards compatibility with legacy data
    file_names = _normalize_file_names_for_backwards_compatibility(
        all_file_locations, file_names
    )

    # Only the page is resolved below, so the record query and the size
    # backfill stay bounded however many files the connector holds.
    total_items = len(all_file_locations)
    if page_size is None:
        page_start, page_end = 0, total_items
    else:
        page_start = page_num * page_size
        page_end = page_start + page_size
    file_locations = all_file_locations[page_start:page_end]
    file_names = file_names[page_start:page_end]

    # Single batched query — per-file record + object-store size lookups made
    # this endpoint O(N) round-trips and unusably slow for large connectors.
    # A record-lookup failure degrades to basic entries (id + name) rather
    # than failing the whole listing, matching the old per-file behavior.
    records_by_id: dict[str, FileRecord] = {}
    try:
        records_by_id = {
            record.file_id: record
            for record in get_filerecords_by_file_ids(file_locations, db_session)
        }
    except Exception:
        logger.warning(
            "Failed to load file records for connector %s; returning basic file info",
            connector_id,
            exc_info=True,
        )

    # Lazily backfill sizes for records written before file_size existed:
    # bounded-concurrency object-store lookups, persisted so each legacy file
    # pays this cost at most once.
    backfilled_sizes: dict[str, int] = {}
    missing_size_ids = [
        file_id
        for file_id in file_locations
        if (record := records_by_id.get(file_id)) is not None
        and record.file_size is None
    ]
    if missing_size_ids:
        file_store = get_default_file_store()

        def _lookup_size(lookup_file_id: str) -> int | None:
            try:
                return file_store.get_file_size(lookup_file_id)
            except FileNotFoundError:
                # Object confirmed gone: persist the sentinel so future
                # listings stop probing the object store for this file.
                return FILE_SIZE_MISSING_SENTINEL

        looked_up_sizes = run_functions_tuples_in_parallel(
            [(_lookup_size, (file_id,)) for file_id in missing_size_ids],
            allow_failures=True,
            max_workers=16,
        )
        backfilled_sizes = {
            file_id: size
            for file_id, size in zip(missing_size_ids, looked_up_sizes, strict=True)
            if isinstance(size, int)
        }
        if backfilled_sizes:
            try:
                update_filerecord_file_sizes(backfilled_sizes, db_session)
                db_session.commit()
            except Exception:
                db_session.rollback()
                logger.warning(
                    "Failed to persist backfilled file sizes for connector %s",
                    connector_id,
                    exc_info=True,
                )

    files = []
    for file_id, file_name in zip(file_locations, file_names, strict=False):
        record = records_by_id.get(file_id)
        file_size = None
        upload_date = None
        if record:
            raw_size = (
                record.file_size
                if record.file_size is not None
                else backfilled_sizes.get(file_id)
            )
            # The missing-object sentinel (negative) renders as unknown.
            file_size = raw_size if raw_size is not None and raw_size >= 0 else None
            upload_date = record.created_at.isoformat() if record.created_at else None
        files.append(
            ConnectorFileInfo(
                file_id=file_id,
                file_name=file_name,
                file_size=file_size,
                upload_date=upload_date,
            )
        )

    return ConnectorFilesResponse(files=files, total_items=total_items)


@router.post("/admin/connector/{connector_id}/files/update", tags=PUBLIC_API_TAGS)
def update_connector_files(
    connector_id: int,
    files: list[UploadFile] | None = File(None),
    file_ids_to_remove: str = Form("[]"),
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> FileUploadResponse:
    """
    Update files in a connector by adding new files and/or removing existing ones.
    This is an atomic operation that validates, updates the connector config, and triggers indexing.
    """
    files = files or []
    connector = fetch_connector_by_id(connector_id, db_session)
    if connector is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Connector not found")

    if connector.source != DocumentSource.FILE:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST, "This endpoint only works with file connectors"
        )

    # Get the connector-credential pair for indexing/pruning triggers and validate
    # user permissions for file management. The file list is the connector's config.
    cc_pair = _fetch_and_check_file_connector_cc_pair_permissions(
        connector_id=connector_id,
        user=user,
        db_session=db_session,
        access_level=CCPairAccessLevel.EDIT,
    )

    # Parse file IDs to remove
    try:
        file_ids_list = json.loads(file_ids_to_remove)
    except json.JSONDecodeError:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "Invalid file_ids_to_remove format")

    if not isinstance(file_ids_list, list):
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST, "file_ids_to_remove must be a JSON-encoded list"
        )

    # Get current connector config
    current_config = connector.connector_specific_config
    current_file_locations = current_config.get("file_locations", [])
    current_file_names = current_config.get("file_names", [])
    current_zip_metadata_file_id = current_config.get("zip_metadata_file_id")

    # Load existing metadata from file store if available
    file_store = get_default_file_store()
    current_zip_metadata: dict[str, Any] = {}
    if current_zip_metadata_file_id:
        try:
            metadata_io = file_store.read_file(
                file_id=current_zip_metadata_file_id, mode="b"
            )
            metadata_bytes = metadata_io.read()
            loaded_metadata = json.loads(metadata_bytes)
            if isinstance(loaded_metadata, list):
                current_zip_metadata = {d["filename"]: d for d in loaded_metadata}
            else:
                current_zip_metadata = loaded_metadata
        except Exception as e:
            logger.warning("Failed to load existing metadata file: %s", e)
            raise OnyxError(
                OnyxErrorCode.INTERNAL_ERROR,
                "Failed to load existing connector metadata file",
            )

    # Upload new files if any
    new_file_paths = []
    new_file_names_list = []
    new_zip_metadata_file_id: str | None = None
    new_zip_metadata: dict[str, Any] = {}

    if files and len(files) > 0:
        upload_response = upload_files(files, FileOrigin.CONNECTOR)
        new_file_paths = upload_response.file_paths
        new_file_names_list = upload_response.file_names
        new_zip_metadata_file_id = upload_response.zip_metadata_file_id

        # Load new metadata from file store if available
        if new_zip_metadata_file_id:
            try:
                metadata_io = file_store.read_file(
                    file_id=new_zip_metadata_file_id, mode="b"
                )
                metadata_bytes = metadata_io.read()
                loaded_metadata = json.loads(metadata_bytes)
                if isinstance(loaded_metadata, list):
                    new_zip_metadata = {d["filename"]: d for d in loaded_metadata}
                else:
                    new_zip_metadata = loaded_metadata
            except Exception as e:
                logger.warning("Failed to load new metadata file: %s", e)

    # Remove specified files
    files_to_remove_set = set(file_ids_list)

    # Normalize file_names for backwards compatibility with legacy data
    current_file_names = _normalize_file_names_for_backwards_compatibility(
        current_file_locations, current_file_names
    )

    remaining_file_locations = []
    remaining_file_names = []
    removed_file_names = set()

    for file_id, file_name in zip(
        current_file_locations, current_file_names, strict=False
    ):
        if file_id not in files_to_remove_set:
            remaining_file_locations.append(file_id)
            remaining_file_names.append(file_name)
        else:
            removed_file_names.add(file_name)

    # Combine remaining files with new files
    final_file_locations = remaining_file_locations + new_file_paths
    final_file_names = remaining_file_names + new_file_names_list

    # Validate that at least one file remains
    if not final_file_locations:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST,
            "Cannot remove all files from connector. At least one file must remain.",
        )

    # Merge and filter metadata (remove metadata for deleted files)
    final_zip_metadata = {
        key: value
        for key, value in current_zip_metadata.items()
        if key not in removed_file_names
    }
    final_zip_metadata.update(new_zip_metadata)

    # Save merged metadata to file store if we have any metadata
    final_zip_metadata_file_id: str | None = None
    if final_zip_metadata:
        final_zip_metadata_file_id = file_store.save_file(
            content=BytesIO(json.dumps(final_zip_metadata).encode("utf-8")),
            display_name=ONYX_METADATA_FILENAME,
            file_origin=FileOrigin.CONNECTOR_METADATA,
            file_type="application/json",
        )

    # Update connector config
    updated_config = {
        **current_config,
        "file_locations": final_file_locations,
        "file_names": final_file_names,
        "zip_metadata_file_id": final_zip_metadata_file_id,
    }
    # Remove old zip_metadata dict if present (backwards compatibility cleanup)
    updated_config.pop("zip_metadata", None)

    connector_base = ConnectorBase(
        name=connector.name,
        source=connector.source,
        input_type=connector.input_type,
        connector_specific_config=updated_config,
        refresh_freq=connector.refresh_freq,
        prune_freq=connector.prune_freq,
        check_freq=connector.check_freq,
        indexing_start=connector.indexing_start,
    )

    if file_ids_list:
        # Commits with the file list, so a failed task send below keeps the
        # request for the pruning beat.
        request_prune__no_commit(db_session, cc_pair.id)
    updated_connector = update_connector(connector_id, connector_base, db_session)
    if updated_connector is None:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR, "Failed to update connector configuration"
        )

    # Trigger re-indexing for new files and pruning for removed files
    try:
        tenant_id = get_current_tenant_id()

        # If files were added, mark for UPDATE indexing (only new docs)
        if new_file_paths:
            mark_ccpair_with_indexing_trigger(
                cc_pair.id, IndexingMode.UPDATE, db_session
            )

            # Send task to check for indexing immediately
            client_app.send_task(
                OnyxCeleryTask.CHECK_FOR_INDEXING,
                kwargs={"tenant_id": tenant_id},
                priority=OnyxCeleryPriority.HIGH,
                expires=CHECK_FOR_INDEXING_EXPIRES_SECONDS,
            )
            logger.info(
                "Marked cc_pair %s for UPDATE indexing (new files) for connector %s",
                cc_pair.id,
                connector_id,
            )

        # If files were removed, trigger pruning immediately
        if file_ids_list:
            # no-direct-redis: allow client for a Celery task helper
            r = get_redis_client()
            payload_id = try_creating_prune_generator_task(
                client_app, cc_pair, db_session, r, tenant_id
            )
            if payload_id:
                logger.info(
                    "Triggered pruning for cc_pair %s (removed files) for connector %s, payload_id=%s",
                    cc_pair.id,
                    connector_id,
                    payload_id,
                )
            else:
                logger.warning(
                    "Failed to trigger pruning for cc_pair %s (removed files) for connector %s",
                    cc_pair.id,
                    connector_id,
                )
    except Exception as e:
        logger.error("Failed to trigger re-indexing after file update: %s", e)

    return FileUploadResponse(
        file_paths=final_file_locations,
        file_names=final_file_names,
        zip_metadata_file_id=final_zip_metadata_file_id,
    )


@router.get("/admin/connector", tags=PUBLIC_API_TAGS)
def get_connectors_by_credential(
    _: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
    credential: int | None = None,
) -> list[ConnectorSnapshot]:
    """Get a list of connectors. Allow filtering by a specific credential id."""

    connectors = fetch_connectors(db_session)

    filtered_connectors = []
    for connector in connectors:
        if connector.source == DocumentSource.INGESTION_API:
            # don't include INGESTION_API, as it's a system level
            # connector not manageable by the user
            continue

        if credential is not None:
            found = False
            for cc_pair in connector.credentials:
                if credential == cc_pair.credential_id:
                    found = True
                    break

            if not found:
                continue

        filtered_connectors.append(ConnectorSnapshot.from_connector_db_model(connector))

    return filtered_connectors


# Retrieves most recent failure cases for connectors that are currently failing
@router.get("/admin/connector/failed-indexing-status", tags=PUBLIC_API_TAGS)
def get_currently_failed_indexing_status(
    secondary_index: bool = False,
    user: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
    get_editable: bool = Query(
        False, description="If true, return editable document sets"
    ),
) -> list[FailedConnectorIndexingStatus]:
    # Get the latest failed indexing attempts
    latest_failed_indexing_attempts = get_latest_index_attempts_by_status(
        secondary_index=secondary_index,
        db_session=db_session,
        status=IndexingStatus.FAILED,
    )

    # Get the latest successful indexing attempts
    latest_successful_indexing_attempts = get_latest_index_attempts_by_status(
        secondary_index=secondary_index,
        db_session=db_session,
        status=IndexingStatus.SUCCESS,
    )

    # Get all connector credential pairs
    cc_pairs = get_connector_credential_pairs_for_user(
        db_session=db_session,
        user=user,
        access_level=(
            CCPairAccessLevel.OPERATE if get_editable else CCPairAccessLevel.READ
        ),
    )

    # Filter out failed attempts that have a more recent successful attempt
    filtered_failed_attempts = [
        failed_attempt
        for failed_attempt in latest_failed_indexing_attempts
        if not any(
            success_attempt.connector_credential_pair_id
            == failed_attempt.connector_credential_pair_id
            and success_attempt.time_updated > failed_attempt.time_updated
            for success_attempt in latest_successful_indexing_attempts
        )
    ]

    # Filter cc_pairs to include only those with failed attempts
    cc_pairs = [
        cc_pair
        for cc_pair in cc_pairs
        if any(
            attempt.connector_credential_pair == cc_pair
            for attempt in filtered_failed_attempts
        )
    ]

    # Create a mapping of cc_pair_id to its latest failed index attempt
    cc_pair_to_latest_index_attempt = {
        attempt.connector_credential_pair_id: attempt
        for attempt in filtered_failed_attempts
    }

    indexing_statuses = []

    for cc_pair in cc_pairs:
        # Skip DefaultCCPair
        if cc_pair.name == "DefaultCCPair":
            continue

        latest_index_attempt = cc_pair_to_latest_index_attempt.get(cc_pair.id)

        indexing_statuses.append(
            FailedConnectorIndexingStatus(
                cc_pair_id=cc_pair.id,
                name=cc_pair.name,
                error_msg=(
                    latest_index_attempt.error_msg if latest_index_attempt else None
                ),
                connector_id=cc_pair.connector_id,
                credential_id=cc_pair.credential_id,
                is_deletable=check_deletion_attempt_is_allowed(
                    connector_credential_pair=cc_pair,
                    db_session=db_session,
                    allow_scheduled=True,
                )
                is None,
            )
        )

    return indexing_statuses


@router.get("/admin/connector/status", tags=PUBLIC_API_TAGS)
def get_connector_status(
    user: User = Depends(
        require_permission(Permission.READ_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> list[ConnectorStatus]:
    # This method is only used document set and group creation/editing
    # Therefore, it is okay to get non-editable, but public cc_pairs
    cc_pairs = get_connector_credential_pairs_for_user(
        db_session=db_session,
        user=user,
        eager_load_connector=True,
        eager_load_credential=True,
        eager_load_user=True,
        access_level=CCPairAccessLevel.READ,
    )

    group_cc_pair_relationships = get_cc_pair_groups_for_ids(
        db_session=db_session,
        cc_pair_ids=[cc_pair.id for cc_pair in cc_pairs],
    )
    group_cc_pair_relationships_dict: dict[int, list[int]] = {}
    for relationship in group_cc_pair_relationships:
        # is_current only — a detached pair keeps a stale row until the index sync
        # deletes it, and the form reads this to decide which pairs a group may use.
        if not relationship.is_current:
            continue
        group_cc_pair_relationships_dict.setdefault(relationship.cc_pair_id, []).append(
            relationship.user_group_id
        )

    # Pre-compute credential_ids per connector to avoid N+1 lazy loads
    connector_to_credential_ids: dict[int, list[int]] = {}
    for cc_pair in cc_pairs:
        connector_to_credential_ids.setdefault(cc_pair.connector_id, []).append(
            cc_pair.credential_id
        )

    masked_credential_ids = credential_ids_to_mask(
        [cc_pair.credential for cc_pair in cc_pairs if cc_pair.credential],
        user,
        db_session,
    )
    return [
        ConnectorStatus(
            cc_pair_id=cc_pair.id,
            name=cc_pair.name,
            connector=ConnectorSnapshot.from_connector_db_model(
                cc_pair.connector,
                credential_ids=connector_to_credential_ids.get(
                    cc_pair.connector_id, []
                ),
            ),
            credential=CredentialSnapshot.from_credential_db_model(
                cc_pair.credential,
                mask_credential_prefix=cc_pair.credential_id in masked_credential_ids,
            ),
            access_type=cc_pair.access_type,
            groups=group_cc_pair_relationships_dict.get(cc_pair.id, []),
        )
        for cc_pair in cc_pairs
        if cc_pair.name != "DefaultCCPair" and cc_pair.connector and cc_pair.credential
    ]


@router.post("/admin/connector/indexing-status", tags=PUBLIC_API_TAGS)
def get_connector_indexing_status(
    request: IndexingStatusRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> list[ConnectorIndexingStatusLiteResponse]:
    tenant_id = get_current_tenant_id()

    # NOTE: If the connector is deleting behind the scenes,
    # accessing cc_pairs can be inconsistent and members like
    # connector or credential may be None.
    # Additional checks are done to make sure the connector and credential still exist.
    # TODO: make this one query ... possibly eager load or wrap in a read transaction
    # to avoid the complexity of trying to error check throughout the function

    # see https://stackoverflow.com/questions/75758327/
    # sqlalchemy-method-connection-for-bind-is-already-in-progress
    # for why we can't pass in the current db_session to these functions

    if MOCK_CONNECTOR_FILE_PATH:
        import json

        with open(MOCK_CONNECTOR_FILE_PATH, "r") as f:
            raw_data = json.load(f)
            for status in raw_data:
                status.setdefault("permissions", {})  # fail-closed for mock rows
            connector_indexing_statuses = [
                ConnectorIndexingStatusLite(**status) for status in raw_data
            ]
        return [
            ConnectorIndexingStatusLiteResponse(
                source=DocumentSource.FILE,
                summary=SourceSummary(
                    total_connectors=100,
                    active_connectors=100,
                    public_connectors=100,
                    total_docs_indexed=100000,
                ),
                current_page=1,
                total_pages=1,
                indexing_statuses=connector_indexing_statuses,
            )
        ]

    parallel_functions: list[tuple[CallableProtocol, tuple[Any, ...]]] = [
        # Get editable connector/credential pairs
        (
            lambda: get_connector_credential_pairs_for_user_parallel(
                user,
                CCPairAccessLevel.OPERATE,
                None,
                True,
                True,
                False,
                True,
                request.source,
            ),
            (),
        ),
        # Get federated connectors
        (fetch_all_federated_connectors_parallel, ()),
        # Get most recent index attempts
        (
            lambda: get_latest_index_attempts_parallel(
                request.secondary_index, False, False
            ),
            (),
        ),
        # Get most recent finished index attempts
        (
            lambda: get_latest_index_attempts_parallel(
                request.secondary_index, False, True
            ),
            (),
        ),
        # Get most recent successful index attempts
        (
            lambda: get_latest_successful_index_attempts_parallel(
                request.secondary_index,
            ),
            (),
        ),
    ]

    if user and Permission.MANAGE_CONNECTORS in get_effective_permissions(user):
        (
            editable_cc_pairs,
            federated_connectors,
            latest_index_attempts,
            latest_finished_index_attempts,
            latest_successful_index_attempts,
        ) = run_functions_tuples_in_parallel(parallel_functions)
        non_editable_cc_pairs = []
    else:
        parallel_functions.append(
            (
                lambda: get_connector_credential_pairs_for_user_parallel(
                    user,
                    CCPairAccessLevel.READ,
                    None,
                    True,
                    True,
                    False,
                    True,
                    request.source,
                ),
                (),
            ),
        )

        (
            editable_cc_pairs,
            federated_connectors,
            latest_index_attempts,
            latest_finished_index_attempts,
            latest_successful_index_attempts,
            non_editable_cc_pairs,
        ) = run_functions_tuples_in_parallel(parallel_functions)

    # Cast results to proper types
    non_editable_cc_pairs = cast(list[ConnectorCredentialPair], non_editable_cc_pairs)
    editable_cc_pairs = cast(list[ConnectorCredentialPair], editable_cc_pairs)
    federated_connectors = cast(list[FederatedConnector], federated_connectors)
    latest_index_attempts = cast(list[IndexAttempt], latest_index_attempts)
    latest_finished_index_attempts = cast(
        list[IndexAttempt], latest_finished_index_attempts
    )
    latest_successful_index_attempts = cast(
        list[IndexAttempt], latest_successful_index_attempts
    )

    # A scoped manager is always a member of the groups they manage, so their editable (managed)
    # pairs also match the non-editable member query above; drop the overlap so each renders once
    # (as editable, taking precedence over the read-only row).
    editable_ids = {cc_pair.id for cc_pair in editable_cc_pairs}
    non_editable_cc_pairs = [
        cc_pair for cc_pair in non_editable_cc_pairs if cc_pair.id not in editable_ids
    ]

    document_count_info = get_document_counts_for_all_cc_pairs(db_session)

    # Create lookup dictionaries for efficient access
    cc_pair_to_document_cnt: dict[tuple[int, int], int] = {
        (connector_id, credential_id): cnt
        for connector_id, credential_id, cnt in document_count_info
    }

    def _attempt_lookup(
        attempts: list[IndexAttempt],
    ) -> dict[int, IndexAttempt]:
        return {attempt.connector_credential_pair_id: attempt for attempt in attempts}

    cc_pair_to_latest_index_attempt = _attempt_lookup(latest_index_attempts)
    cc_pair_to_latest_finished_index_attempt = _attempt_lookup(
        latest_finished_index_attempts
    )
    cc_pair_to_latest_successful_index_attempt = _attempt_lookup(
        latest_successful_index_attempts
    )

    is_connectors_admin = has_global_permission(user, Permission.MANAGE_CONNECTORS)

    # EDIT implies OPERATE, so only the operable (editable) set can hold Editor pairs
    edit_ids = (
        editable_ids
        if is_connectors_admin
        else get_managed_cc_pair_ids(
            editable_ids, db_session, user, CCPairAccessLevel.EDIT
        )
    )

    def build_connector_indexing_status(
        cc_pair: ConnectorCredentialPair,
        is_editable: bool,
    ) -> ConnectorIndexingStatusLite | None:
        if cc_pair.name == "DefaultCCPair":
            return None

        latest_attempt = cc_pair_to_latest_index_attempt.get(cc_pair.id)
        latest_finished_attempt = cc_pair_to_latest_finished_index_attempt.get(
            cc_pair.id
        )
        latest_successful_attempt = cc_pair_to_latest_successful_index_attempt.get(
            cc_pair.id
        )
        doc_count = cc_pair_to_document_cnt.get(
            (cc_pair.connector_id, cc_pair.credential_id), 0
        )

        return _get_connector_indexing_status_lite(
            cc_pair,
            latest_attempt,
            latest_finished_attempt,
            (
                latest_successful_attempt.time_started
                if latest_successful_attempt
                else None
            ),
            is_editable,
            doc_count,
            can_edit=cc_pair.id in edit_ids,
            is_connectors_admin=is_connectors_admin,
        )

    # Process editable cc_pairs
    editable_statuses: list[ConnectorIndexingStatusLite] = []
    for cc_pair in editable_cc_pairs:
        status = build_connector_indexing_status(cc_pair, True)
        if status:
            editable_statuses.append(status)

    # Process non-editable cc_pairs
    non_editable_statuses: list[ConnectorIndexingStatusLite] = []
    for cc_pair in non_editable_cc_pairs:
        status = build_connector_indexing_status(cc_pair, False)
        if status:
            non_editable_statuses.append(status)

    # Admins only — a federated connector has no group linkage to scope by, and its detail
    # route is global, so a scoped manager would just 403 on click.
    federated_statuses: list[FederatedConnectorStatus] = []
    if is_connectors_admin:
        federated_statuses.extend(
            FederatedConnectorStatus(
                id=federated_connector.id,
                source=federated_connector.source,
                name=f"{federated_connector.source.replace('_', ' ').title()}",
            )
            for federated_connector in federated_connectors
        )

    source_to_summary: dict[DocumentSource, SourceSummary] = {}

    # Apply filters only if any are provided
    has_filters = bool(
        request.access_type_filters
        or request.last_status_filters
        or (
            request.docs_count_operator is not None
            and request.docs_count_value is not None
        )
        or request.name_filter
    )

    if has_filters:
        editable_statuses = _apply_connector_status_filters(
            editable_statuses,
            request.access_type_filters,
            request.last_status_filters,
            request.docs_count_operator,
            request.docs_count_value,
            request.name_filter,
        )
        non_editable_statuses = _apply_connector_status_filters(
            non_editable_statuses,
            request.access_type_filters,
            request.last_status_filters,
            request.docs_count_operator,
            request.docs_count_value,
            request.name_filter,
        )
        federated_statuses = _apply_federated_connector_status_filters(
            federated_statuses,
            request.name_filter,
        )

    # Calculate source summary
    for connector_status in (
        editable_statuses + non_editable_statuses + federated_statuses
    ):
        if isinstance(connector_status, FederatedConnectorStatus):
            source = connector_status.source.to_non_federated_source()
        else:
            source = connector_status.source

        # Skip if source is None (federated connectors without mapping)
        if source is None:
            continue

        if source not in source_to_summary:
            source_to_summary[source] = SourceSummary(
                total_connectors=0,
                active_connectors=0,
                public_connectors=0,
                total_docs_indexed=0,
            )
        source_to_summary[source].total_connectors += 1
        if isinstance(connector_status, ConnectorIndexingStatusLite):
            if connector_status.cc_pair_status == ConnectorCredentialPairStatus.ACTIVE:
                source_to_summary[source].active_connectors += 1
            if connector_status.access_type == AccessType.PUBLIC:
                source_to_summary[source].public_connectors += 1
            source_to_summary[
                source
            ].total_docs_indexed += connector_status.docs_indexed

    # Track admin page visit for analytics
    mt_cloud_telemetry(
        tenant_id=tenant_id,
        distinct_id=str(user.id),
        event=MilestoneRecordType.VISITED_ADMIN_PAGE,
    )

    # Group statuses by source for pagination
    source_to_all_statuses: dict[
        DocumentSource, list[ConnectorIndexingStatusLite | FederatedConnectorStatus]
    ] = {}
    # Group by source
    for connector_status in (
        editable_statuses + non_editable_statuses + federated_statuses
    ):
        if isinstance(connector_status, FederatedConnectorStatus):
            source = connector_status.source.to_non_federated_source()
        else:
            source = connector_status.source

        # Skip if source is None (federated connectors without mapping)
        if source is None:
            continue

        if source not in source_to_all_statuses:
            source_to_all_statuses[source] = []
        source_to_all_statuses[source].append(connector_status)

    # Create paginated response objects by source
    response_list: list[ConnectorIndexingStatusLiteResponse] = []

    source_list = list(source_to_all_statuses.keys())
    source_list.sort()

    for source in source_list:
        statuses = source_to_all_statuses[source]
        # Get current page for this source (default to page 1, 1-indexed)
        current_page = request.source_to_page.get(source, 1)

        # Calculate start and end indices for pagination (convert to 0-indexed)
        start_idx = (current_page - 1) * _INDEXING_STATUS_PAGE_SIZE
        end_idx = start_idx + _INDEXING_STATUS_PAGE_SIZE

        if request.get_all_connectors:
            page_statuses = statuses
        else:
            # Get the page slice for this source
            page_statuses = statuses[start_idx:end_idx]

        # Create response object for this source
        if page_statuses:  # Only include sources that have data on this page
            response_list.append(
                ConnectorIndexingStatusLiteResponse(
                    source=source,
                    summary=source_to_summary[source],
                    current_page=current_page,
                    total_pages=math.ceil(len(statuses) / _INDEXING_STATUS_PAGE_SIZE),
                    indexing_statuses=page_statuses,
                )
            )

    return response_list


def _get_connector_indexing_status_lite(
    cc_pair: ConnectorCredentialPair,
    latest_index_attempt: IndexAttempt | None,
    latest_finished_index_attempt: IndexAttempt | None,
    last_successful_index_time: datetime | None,
    is_editable: bool,
    document_cnt: int,
    *,
    can_edit: bool,
    is_connectors_admin: bool,
) -> ConnectorIndexingStatusLite | None:
    # TODO remove this to enable ingestion API
    if cc_pair.name == "DefaultCCPair":
        return None

    connector = cc_pair.connector
    credential = cc_pair.credential
    if not connector or not credential:
        # This may happen if background deletion is happening
        return None

    in_progress = bool(
        latest_index_attempt
        and latest_index_attempt.status == IndexingStatus.IN_PROGRESS
    )

    return ConnectorIndexingStatusLite(
        cc_pair_id=cc_pair.id,
        name=cc_pair.name,
        source=cc_pair.connector.source,
        access_type=cc_pair.access_type,
        cc_pair_status=cc_pair.status,
        is_editable=is_editable,
        permissions=cc_pair_permissions(
            can_operate=is_editable,
            can_edit=can_edit,
            is_connectors_admin=is_connectors_admin,
        ),
        in_progress=in_progress,
        in_repeated_error_state=cc_pair.in_repeated_error_state,
        last_finished_status=(
            latest_finished_index_attempt.status
            if latest_finished_index_attempt
            else None
        ),
        last_status=latest_index_attempt.status if latest_index_attempt else None,
        last_success=last_successful_index_time,
        docs_indexed=document_cnt,
        latest_index_attempt_docs_indexed=(
            latest_index_attempt.total_docs_indexed if latest_index_attempt else None
        ),
    )


def _apply_connector_status_filters(
    statuses: list[ConnectorIndexingStatusLite],
    access_type_filters: list[AccessType],
    last_status_filters: list[IndexingStatus],
    docs_count_operator: DocsCountOperator | None,
    docs_count_value: int | None,
    name_filter: str | None,
) -> list[ConnectorIndexingStatusLite]:
    """Apply filters to a list of ConnectorIndexingStatusLite objects"""
    filtered_statuses: list[ConnectorIndexingStatusLite] = []
    # The "sync" filter covers restricted perm-synced pairs too.
    if AccessType.SYNC in access_type_filters:
        access_type_filters = [*access_type_filters, AccessType.SYNC_RESTRICTED]
    # The "private" filter covers owner-only pairs too.
    if AccessType.PRIVATE in access_type_filters:
        access_type_filters = [*access_type_filters, AccessType.PERSONAL]

    for status in statuses:
        # Filter by access type
        if access_type_filters and status.access_type not in access_type_filters:
            continue

        # Filter by last status
        if last_status_filters and status.last_status not in last_status_filters:
            continue

        # Filter by document count
        if docs_count_operator and docs_count_value is not None:
            if docs_count_operator == DocsCountOperator.GREATER_THAN and not (
                status.docs_indexed > docs_count_value
            ):
                continue
            elif docs_count_operator == DocsCountOperator.LESS_THAN and not (
                status.docs_indexed < docs_count_value
            ):
                continue
            elif (
                docs_count_operator == DocsCountOperator.EQUAL_TO
                and status.docs_indexed != docs_count_value
            ):
                continue

        # Filter by name
        if status.name:
            if name_filter and name_filter.lower() not in status.name.lower():
                continue
        else:
            if name_filter:
                continue

        filtered_statuses.append(status)

    return filtered_statuses


def _apply_federated_connector_status_filters(
    statuses: list[FederatedConnectorStatus],
    name_filter: str | None,
) -> list[FederatedConnectorStatus]:
    filtered_statuses: list[FederatedConnectorStatus] = []

    for status in statuses:
        if name_filter and name_filter.lower() not in status.name.lower():
            continue

        filtered_statuses.append(status)

    return filtered_statuses


@router.get("/admin/playground-caps")
def get_playground_caps(
    _: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> PlaygroundCaps:
    """The playground's caps as they apply to this tenant, with what is used,
    for the admin pages that show them before they are hit. Empty off the
    playground."""
    if not IS_PLAYGROUND:
        return PlaygroundCaps()
    limit = playground_cap(UsageType.CONNECTORS, get_current_tenant_id())
    return PlaygroundCaps(
        connectors=(
            CapUsage(used=count_connectors(db_session), limit=limit)
            if limit is not None
            else None
        ),
        sitemap_pages=SITEMAP_PAGE_LIMIT,
        connector_file_mb=PLAYGROUND_CONNECTOR_FILE_MAX_MB,
    )


def _validate_connector_allowed(source: DocumentSource) -> None:
    # The registry has the mock connector only in test mode.
    if source == DocumentSource.MOCK_CONNECTOR and source not in CONNECTOR_CLASS_MAP:
        raise ValueError("The mock connector is available only in test mode.")

    valid_connectors = [
        x for x in ENABLED_CONNECTOR_TYPES.replace("_", "").split(",") if x
    ]
    if not valid_connectors:
        return
    for connector_type in valid_connectors:
        if source.value.lower().replace("_", "") == connector_type:
            return

    raise ValueError(
        "This connector type has been disabled by your system admin. Please contact them to get it enabled if you wish to use it."
    )


def _validate_connector_request(connector_data: ConnectorBase) -> None:
    """Raises ``ValueError`` if the connector type is disabled or the config does
    not match the source's typed config."""
    _validate_connector_allowed(connector_data.source)
    validate_connector_config(
        connector_data.source, connector_data.connector_specific_config
    )


@router.post("/admin/connector", tags=PUBLIC_API_TAGS)
def create_connector_from_model(
    connector_data: ConnectorUpdateRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> ObjectCreationIdResponse:
    # No GATE 2: creates only the Connector row (no cc_pair, no group/access
    # binding yet). Scope is enforced at credential association.
    tenant_id = get_current_tenant_id()
    # The pair that follows is the connector that counts; refused here, the
    # File and Google Sites flows stop before their connector row exists.
    check_connector_cap(
        db_session, tenant_id, connector_data.source, ProcessingMode.REGULAR
    )

    try:
        _validate_connector_request(connector_data)

        connector_base = connector_data.to_connector_base()
        connector_response = create_connector(
            db_session=db_session,
            connector_data=connector_base,
        )

        mt_cloud_telemetry(
            tenant_id=tenant_id,
            distinct_id=str(user.id),
            event=MilestoneRecordType.CREATED_CONNECTOR,
        )

        emit_audit_event(
            AuditAction.CONNECTOR_CREATE,
            AuditOutcome.SUCCESS,
            actor=actor_from_user(user),
            resource_type="connector",
            resource_id=connector_response.id,
            extra={"source": connector_data.source.value},
        )
        return connector_response
    except ValueError as e:
        logger.error("Error creating connector: %s", e)
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))


@router.post("/admin/connector-with-mock-credential")
def create_connector_with_mock_credential(
    connector_data: ConnectorUpdateRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
    # Create the pair paused, so no index attempt starts before the caller is
    # ready. Tests use this to avoid a failed first attempt.
    paused: bool = Query(False),
) -> StatusResponse:
    tenant_id = get_current_tenant_id()

    if connector_data.access_type == AccessType.SYNC_RESTRICTED:
        # Perm sync needs a real credential; the restriction's groups are only
        # accepted where the pair is associated with one.
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Restricted perm-synced connectors must be created with a credential.",
        )

    # GATE 2 write authorization (see assert_within_scope).
    assert_within_scope(
        user,
        db_session,
        permission=Permission.MANAGE_CONNECTORS,
        current_group_ids=[],
        requested_group_ids=connector_data.groups or [],
        is_non_public=connector_data.access_type != AccessType.PUBLIC,
    )
    validate_pairing_access(
        db_session,
        user=user,
        source=connector_data.source,
        access_type=connector_data.access_type,
        data_access_group_ids=None,
    )

    connector_id: int | None = None
    credential_id: int | None = None
    check_connector_cap(
        db_session, tenant_id, connector_data.source, ProcessingMode.REGULAR
    )
    try:
        _validate_connector_request(connector_data)
        connector_response = create_connector(
            db_session=db_session,
            connector_data=connector_data,
        )
        connector_id = connector_response.id

        mock_credential = CredentialBase(
            credential_json={},
            admin_public=True,
            source=connector_data.source,
        )
        credential = create_credential(
            credential_data=mock_credential,
            user=user,
            db_session=db_session,
        )
        credential_id = credential.id

        validate_ccpair_for_user(
            connector_id=connector_id,
            credential_id=credential_id,
            access_type=connector_data.access_type,
            db_session=db_session,
            user=user,
        )
        response = add_credential_to_connector(
            db_session=db_session,
            user=user,
            connector_id=connector_id,
            credential_id=credential_id,
            access_type=connector_data.access_type,
            cc_pair_name=connector_data.name,
            # this legacy create path has no roles, so its groups manage as Editors
            manage_access=dict.fromkeys(
                connector_data.groups, ConnectorManageRole.EDITOR
            ),
            initial_status=(
                ConnectorCredentialPairStatus.PAUSED
                if paused
                else ConnectorCredentialPairStatus.SCHEDULED
            ),
            connector_cap=playground_cap(UsageType.CONNECTORS, tenant_id),
        )

        if not paused:
            # Tenant-work-gating lifecycle hook: keep new-tenant latency to
            # seconds instead of one full-fanout interval.
            maybe_mark_tenant_active(tenant_id, caller="cc_pair_lifecycle")

            # trigger indexing immediately
            client_app.send_task(
                OnyxCeleryTask.CHECK_FOR_INDEXING,
                priority=OnyxCeleryPriority.HIGH,
                kwargs={"tenant_id": tenant_id},
                expires=BEAT_EXPIRES_DEFAULT,
            )

            logger.info(
                "create_connector_with_mock_credential - running check_for_indexing: cc_pair=%s",
                response.data,
            )

        mt_cloud_telemetry(
            tenant_id=tenant_id,
            distinct_id=str(user.id),
            event=MilestoneRecordType.CREATED_CONNECTOR,
        )
        return response

    except UsageLimitExceededError as e:
        # The cap was reached while this request validated; nothing is kept.
        _discard_unpaired_creation(db_session, connector_id, credential_id)
        refuse_usage(UsageType.CONNECTORS, e, tenant_id)
    except ValidationError as e:
        # The base class: a transient source failure raises the unexpected
        # variant, and it must free the name the same way.
        _discard_unpaired_creation(db_session, connector_id, credential_id)
        raise OnyxError(
            OnyxErrorCode.CONNECTOR_VALIDATION_FAILED,
            "Connector validation error: " + str(e),
        )
    except ValueError as e:
        _discard_unpaired_creation(db_session, connector_id, credential_id)
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e))


@router.post("/admin/connector-with-credential")
def create_connector_with_credential(
    request: ConnectorWithCredentialCreateRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> StatusResponse[int]:
    """Creates a connector and pairs it with a credential: a saved one, or the
    user's draft (see onyx/server/documents/draft_credentials.py), which is
    promoted to a saved credential with ``credential_sharing``. A failure
    leaves no connector behind, and a draft stays a draft for the retry."""
    tenant_id = get_current_tenant_id()
    connector_data = request.connector
    manage_access = authorize_pairing(request.pairing, user, db_session)
    validate_pairing_access(
        db_session,
        user=user,
        source=connector_data.source,
        access_type=request.pairing.access_type,
        data_access_group_ids=request.pairing.data_access,
    )
    # Before the form's credential is saved, so a refusal writes nothing.
    check_connector_cap(
        db_session, tenant_id, connector_data.source, request.pairing.processing_mode
    )

    # GATE 2 on the credential: validation builds and probes the connector.
    credential = resolve_form_credential(
        credential_id=request.credential_id,
        credential_json=request.credential_json,
        source=connector_data.source,
        user=user,
        db_session=db_session,
    )
    credential_id = credential.id
    is_draft = credential.is_draft
    sharing = request.credential_sharing or CredentialSharing()
    if is_draft:
        assert_credential_sharing_allowed(
            user, db_session, source=credential.source, requested=sharing
        )
    elif request.credential_sharing is not None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "credential_sharing applies only to a new account.",
        )

    connector_id: int | None = None
    # Only a draft promoted here is restored on failure.
    promoted_draft_id: int | None = None
    try:
        _validate_connector_request(connector_data)
        connector_id = create_connector(
            db_session=db_session,
            connector_data=connector_data.to_connector_base(),
        ).id
        if is_draft:
            # Committed before validation, which reads it on its own sessions,
            # and before pairing, which only sees saved credentials.
            promote_draft_credential(
                credential,
                admin_public=sharing.admin_public,
                curator_public=sharing.curator_public,
                groups=sharing.groups,
                name=sharing.name,
                db_session=db_session,
            )
            promoted_draft_id = credential_id

        validate_ccpair_for_user(
            connector_id,
            credential_id,
            request.pairing.access_type,
            db_session,
            user=user,
        )
        response = add_credential_to_connector(
            db_session=db_session,
            user=user,
            connector_id=connector_id,
            credential_id=credential_id,
            cc_pair_name=request.pairing.name,
            access_type=request.pairing.access_type,
            auto_sync_options=request.pairing.auto_sync_options,
            manage_access=manage_access,
            data_access_group_ids=request.pairing.data_access,
            processing_mode=request.pairing.processing_mode,
            connector_cap=playground_cap(UsageType.CONNECTORS, tenant_id),
        )
        if not response.success:
            raise OnyxError(OnyxErrorCode.CONFLICT, response.message)
    except UsageLimitExceededError as e:
        # The cap was reached while this request validated; nothing is kept.
        _discard_unpaired_creation(
            db_session, connector_id, None, promoted_draft_id=promoted_draft_id
        )
        refuse_usage(UsageType.CONNECTORS, e, tenant_id)
    except ValidationError as e:
        # The base class: a transient source failure raises the unexpected
        # variant, and it must free the name the same way.
        _discard_unpaired_creation(
            db_session, connector_id, None, promoted_draft_id=promoted_draft_id
        )
        raise OnyxError(
            OnyxErrorCode.CONNECTOR_VALIDATION_FAILED,
            "Connector validation error: " + str(e),
        )
    except ValueError as e:
        _discard_unpaired_creation(
            db_session, connector_id, None, promoted_draft_id=promoted_draft_id
        )
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e))
    except Exception:
        _discard_unpaired_creation(
            db_session, connector_id, None, promoted_draft_id=promoted_draft_id
        )
        raise

    if promoted_draft_id is not None:
        # Draft runs write no reports, so the new account gets its own run.
        start_capability_checks_for_new_credential(db_session, credential)

    maybe_mark_tenant_active(tenant_id, caller="cc_pair_lifecycle")
    client_app.send_task(
        OnyxCeleryTask.CHECK_FOR_INDEXING,
        priority=OnyxCeleryPriority.HIGH,
        kwargs={"tenant_id": tenant_id},
        expires=BEAT_EXPIRES_DEFAULT,
    )
    mt_cloud_telemetry(
        tenant_id=tenant_id,
        distinct_id=str(user.id),
        event=MilestoneRecordType.CREATED_CONNECTOR,
    )
    actor = actor_from_user(user)
    emit_audit_event(
        AuditAction.CONNECTOR_CREATE,
        AuditOutcome.SUCCESS,
        actor=actor,
        resource_type="connector",
        resource_id=connector_id,
        extra={"source": connector_data.source.value},
    )
    if promoted_draft_id is not None:
        emit_audit_event(
            AuditAction.CREDENTIAL_CREATE,
            AuditOutcome.SUCCESS,
            actor=actor,
            resource_type="credential",
            resource_id=promoted_draft_id,
            extra={"source": connector_data.source.value},
        )
    emit_audit_event(
        AuditAction.CC_PAIR_CREATE,
        AuditOutcome.SUCCESS,
        actor=actor,
        resource_type="cc_pair",
        resource_id=response.data,
        extra={"connector_id": connector_id, "credential_id": credential_id},
    )
    return response


def _discard_unpaired_creation(
    db_session: Session,
    connector_id: int | None,
    credential_id: int | None,
    promoted_draft_id: int | None = None,
) -> None:
    """Both rows are committed before validation runs, so a failed creation has
    to remove them or the name stays taken for the retry. A promoted draft
    becomes a draft again instead, for the retry."""
    db_session.rollback()
    if connector_id is not None:
        # False when paired by another request meanwhile, which keeps the
        # connector. The credential is still ours unless that pair took it, and
        # then the delete below refuses and is logged.
        discard_connector_if_unpaired(db_session, connector_id)
    if credential_id is not None:
        # An empty mock credential nobody can see. The name is what matters, so a
        # refused or failed delete is only logged.
        discard_credential_if_unpaired(db_session, credential_id)
    if promoted_draft_id is not None:
        restore_draft_credential(db_session, promoted_draft_id)


def _assert_can_edit_connector(
    connector_id: int, db_session: Session, user: User
) -> None:
    if not verify_user_can_edit_connector(connector_id, db_session, user):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Connection not found for current user's permissions",
        )


@router.patch("/admin/connector/{connector_id}", tags=PUBLIC_API_TAGS)
def update_connector_from_model(
    connector_id: int,
    connector_data: ConnectorUpdateRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> ConnectorSnapshot | StatusResponse[int]:
    _assert_can_edit_connector(connector_id, db_session, user)
    try:
        _validate_connector_request(connector_data)
        validate_connector_credential_bindings(
            connector_id,
            connector_data.source,
            connector_data.connector_specific_config,
            db_session,
            user=user,
        )
        connector_base = connector_data.to_connector_base()
    except (ValueError, ConnectorValidationError) as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e

    # TODO(andrei, evan): Validate the updated config here like the creation
    # flows do (``validate_ccpair_for_user`` / ``validate_connector_settings``).
    updated_connector = update_connector(connector_id, connector_base, db_session)
    if updated_connector is None:
        raise OnyxError(
            OnyxErrorCode.CONNECTOR_NOT_FOUND,
            f"Connector {connector_id} does not exist",
        )

    emit_audit_event(
        AuditAction.CONNECTOR_UPDATE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="connector",
        resource_id=updated_connector.id,
    )

    return ConnectorSnapshot(
        id=updated_connector.id,
        name=updated_connector.name,
        source=updated_connector.source,
        input_type=updated_connector.input_type,
        connector_specific_config=updated_connector.connector_specific_config,
        refresh_freq=updated_connector.refresh_freq,
        prune_freq=updated_connector.prune_freq,
        check_freq=updated_connector.check_freq,
        credential_ids=[
            association.credential.id for association in updated_connector.credentials
        ],
        indexing_start=updated_connector.indexing_start,
        time_created=updated_connector.time_created,
        time_updated=updated_connector.time_updated,
    )


@router.delete(
    "/admin/connector/{connector_id}",
    tags=PUBLIC_API_TAGS,
)
def delete_connector_by_id(
    connector_id: int,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> StatusResponse[int]:
    try:
        with db_session.begin():
            _assert_can_edit_connector(connector_id, db_session, user)
            result = delete_connector(
                db_session=db_session,
                connector_id=connector_id,
            )
    except AssertionError:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "Connector is not deletable")

    emit_audit_event(
        AuditAction.CONNECTOR_DELETE,
        AuditOutcome.SUCCESS,
        actor=actor_from_user(user),
        resource_type="connector",
        resource_id=connector_id,
    )
    return result


@router.post("/admin/connector/run-once", tags=PUBLIC_API_TAGS)
def connector_run_once(
    run_info: RunConnectorRequest,
    user: User = Depends(
        require_permission(Permission.MANAGE_CONNECTORS, allow_scope=True)
    ),
    db_session: Session = Depends(get_session),
) -> StatusResponse[int]:
    """Used to trigger indexing on a set of cc_pairs associated with a
    single connector."""
    tenant_id = get_current_tenant_id()

    connector_id = run_info.connector_id
    specified_credential_ids = run_info.credential_ids

    try:
        possible_credential_ids = get_connector_credential_ids(
            run_info.connector_id, db_session
        )
    except ValueError:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"Connector by id {connector_id} does not exist."
        )

    if not specified_credential_ids:
        credential_ids = possible_credential_ids
    else:
        if set(specified_credential_ids).issubset(set(possible_credential_ids)):
            credential_ids = specified_credential_ids
        else:
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST,
                "Not all specified credentials are associated with connector",
            )

    if not credential_ids:
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST,
            "Connector has no valid credentials, cannot create index attempts.",
        )

    # GATE 2, all pairs up front — a mid-loop reject would leave attempts already queued
    for credential_id in credential_ids:
        if (
            get_connector_credential_pair_for_user(
                db_session=db_session,
                connector_id=connector_id,
                credential_id=credential_id,
                user=user,
                access_level=CCPairAccessLevel.OPERATE,
            )
            is None
        ):
            raise OnyxError(
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                "Connection not found for current user's permissions",
            )

    try:
        num_triggers = trigger_indexing_for_cc_pair(
            credential_ids,
            connector_id,
            run_info.from_beginning,
            tenant_id,
            db_session,
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))

    logger.info("connector_run_once - running check_for_indexing")

    msg = f"Marked {num_triggers} index attempts with indexing triggers."
    return StatusResponse(
        success=True,
        message=msg,
        data=num_triggers,
    )


"""Endpoints for basic users"""


@router.get("/connector/gmail/authorize/{credential_id}")
def gmail_auth(
    response: Response,
    credential_id: str,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> AuthUrl:
    # set a cookie that we can read in the callback (used for `verify_csrf`)
    response.set_cookie(
        key=_GMAIL_CREDENTIAL_ID_COOKIE_NAME,
        value=credential_id,
        httponly=True,
        secure=WEB_DOMAIN.startswith("https"),
        samesite="lax",
        max_age=600,
    )
    return AuthUrl(
        auth_url=get_auth_url(
            int(credential_id), DocumentSource.GMAIL, user, db_session
        )
    )


@router.get("/connector/google-drive/authorize/{credential_id}")
def google_drive_auth(
    response: Response,
    credential_id: str,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> AuthUrl:
    # set a cookie that we can read in the callback (used for `verify_csrf`)
    response.set_cookie(
        key=_GOOGLE_DRIVE_CREDENTIAL_ID_COOKIE_NAME,
        value=credential_id,
        httponly=True,
        secure=WEB_DOMAIN.startswith("https"),
        samesite="lax",
        max_age=600,
    )
    return AuthUrl(
        auth_url=get_auth_url(
            int(credential_id), DocumentSource.GOOGLE_DRIVE, user, db_session
        )
    )


@router.get("/connector/gmail/callback")
def gmail_callback(
    request: Request,
    callback: GmailCallback = Depends(),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> StatusResponse:
    credential_id_cookie = request.cookies.get(_GMAIL_CREDENTIAL_ID_COOKIE_NAME)
    if credential_id_cookie is None or not credential_id_cookie.isdigit():
        raise OnyxError(
            OnyxErrorCode.UNAUTHENTICATED, "Request did not pass CSRF verification."
        )
    credential_id = int(credential_id_cookie)
    verify_csrf(credential_id, callback.state)
    credentials: Credentials | None = update_credential_access_tokens(
        callback.code,
        credential_id,
        user,
        db_session,
        DocumentSource.GMAIL,
        GoogleOAuthAuthenticationMethod.UPLOADED,
    )
    if credentials is None:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR, "Unable to fetch Gmail access tokens"
        )

    return StatusResponse(success=True, message="Updated Gmail access tokens")


@router.get("/connector/google-drive/callback")
def google_drive_callback(
    request: Request,
    callback: GDriveCallback = Depends(),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> StatusResponse:
    credential_id_cookie = request.cookies.get(_GOOGLE_DRIVE_CREDENTIAL_ID_COOKIE_NAME)
    if credential_id_cookie is None or not credential_id_cookie.isdigit():
        raise OnyxError(
            OnyxErrorCode.UNAUTHENTICATED, "Request did not pass CSRF verification."
        )
    credential_id = int(credential_id_cookie)
    verify_csrf(credential_id, callback.state)
    credentials: Credentials | None = update_credential_access_tokens(
        callback.code,
        credential_id,
        user,
        db_session,
        DocumentSource.GOOGLE_DRIVE,
        GoogleOAuthAuthenticationMethod.UPLOADED,
    )
    if credentials is None:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR, "Unable to fetch Google Drive access tokens"
        )

    return StatusResponse(success=True, message="Updated Google Drive access tokens")


@router.get("/connector", tags=PUBLIC_API_TAGS)
def get_connectors(
    _: User = Depends(require_permission(Permission.READ_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> list[ConnectorSnapshot]:
    connectors = fetch_connectors(db_session)
    return [
        ConnectorSnapshot.from_connector_db_model(connector)
        for connector in connectors
        # don't include INGESTION_API, as it's not a "real"
        # connector like those created by the user
        if connector.source != DocumentSource.INGESTION_API
    ]


@router.get("/indexed-sources", tags=PUBLIC_API_TAGS)
def get_indexed_sources(
    include_ingestion_api: bool = False,
    # Filter vocabulary for search, not the admin connector surface — hence
    # READ_SEARCH rather than READ_CONNECTORS.
    _: User = Depends(require_permission(Permission.READ_SEARCH)),
    db_session: Session = Depends(get_session),
) -> IndexedSourcesResponse:
    sources = sorted(
        fetch_unique_document_sources(
            db_session, include_ingestion_api=include_ingestion_api
        ),
        key=lambda source: source.value,
    )
    return IndexedSourcesResponse(sources=sources)


@router.get("/connector/{connector_id}", tags=PUBLIC_API_TAGS)
def get_connector_by_id(
    connector_id: int,
    _: User = Depends(require_permission(Permission.READ_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> ConnectorSnapshot | StatusResponse[int]:
    connector = fetch_connector_by_id(connector_id, db_session)
    if connector is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"Connector {connector_id} does not exist"
        )

    return ConnectorSnapshot(
        id=connector.id,
        name=connector.name,
        source=connector.source,
        indexing_start=connector.indexing_start,
        input_type=connector.input_type,
        connector_specific_config=connector.connector_specific_config,
        refresh_freq=connector.refresh_freq,
        prune_freq=connector.prune_freq,
        check_freq=connector.check_freq,
        credential_ids=[
            association.credential.id for association in connector.credentials
        ],
        time_created=connector.time_created,
        time_updated=connector.time_updated,
    )


@router.post("/connector-request")
def submit_connector_request(
    request_data: ConnectorRequestSubmission,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> StatusResponse:
    """
    Submit a connector request for Cloud deployments.
    Tracks via PostHog telemetry and sends email to hello@onyx.app.
    """
    tenant_id = get_current_tenant_id()
    connector_name = request_data.connector_name.strip()

    if not connector_name:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "Connector name cannot be empty")

    user_email = user.email

    # Track connector request via PostHog telemetry (Cloud only)
    from shared_configs.configs import MULTI_TENANT

    if MULTI_TENANT:
        mt_cloud_telemetry(
            tenant_id=tenant_id,
            distinct_id=str(user.id),
            event=MilestoneRecordType.REQUESTED_CONNECTOR,
            properties={
                "connector_name": connector_name,
                "user_email": user.email,
            },
        )

    # Send email notification (if email is configured)
    if EMAIL_CONFIGURED:
        try:
            subject = "Onyx Connector Request"
            email_body_text = f"""A new connector request has been submitted:

Connector Name: {connector_name}
User Email: {user_email or "Not provided (anonymous user)"}
Tenant ID: {tenant_id}
"""
            email_body_html = f"""<html>
<body>
<p>A new connector request has been submitted:</p>
<ul>
<li><strong>Connector Name:</strong> {connector_name}</li>
<li><strong>User Email:</strong> {user_email or "Not provided (anonymous user)"}</li>
<li><strong>Tenant ID:</strong> {tenant_id}</li>
</ul>
</body>
</html>"""

            send_email(
                user_email="hello@onyx.app",
                subject=subject,
                html_body=email_body_html,
                text_body=email_body_text,
            )
            logger.info(
                "Connector request email sent to hello@onyx.app for connector: %s",
                connector_name,
            )
        except Exception as e:
            # Log error but don't fail the request if email fails
            logger.error(
                "Failed to send connector request email for %s: %s", connector_name, e
            )

    logger.info(
        "Connector request submitted: %s by user %s (tenant: %s)",
        connector_name,
        user_email or "anonymous",
        tenant_id,
    )

    return StatusResponse(
        success=True,
        message="Connector request submitted successfully. We'll prioritize popular requests!",
    )


class BasicCCPairInfo(BaseModel):
    has_successful_run: bool
    source: DocumentSource
    status: ConnectorCredentialPairStatus


@router.get("/connector-status", tags=PUBLIC_API_TAGS)
def get_basic_connector_indexing_status(
    user: User = Depends(current_chat_accessible_user),
    db_session: Session = Depends(get_session),
) -> list[BasicCCPairInfo]:
    cc_pairs = get_connector_credential_pairs_for_user(
        db_session=db_session,
        eager_load_connector=True,
        access_level=CCPairAccessLevel.READ,
        user=user,
    )

    # NOTE: This endpoint excludes Craft connectors
    return [
        BasicCCPairInfo(
            has_successful_run=cc_pair.last_successful_index_time is not None,
            source=cc_pair.connector.source,
            status=cc_pair.status,
        )
        for cc_pair in cc_pairs
        if cc_pair.connector.source != DocumentSource.INGESTION_API
        and cc_pair.processing_mode == ProcessingMode.REGULAR
    ]


def trigger_indexing_for_cc_pair(
    specified_credential_ids: list[int],
    connector_id: int,
    from_beginning: bool,
    tenant_id: str,
    db_session: Session,
) -> int:
    try:
        possible_credential_ids = get_connector_credential_ids(connector_id, db_session)
    except ValueError as e:
        raise ValueError(f"Connector by id {connector_id} does not exist: {str(e)}")

    if not specified_credential_ids:
        credential_ids = possible_credential_ids
    else:
        if set(specified_credential_ids).issubset(set(possible_credential_ids)):
            credential_ids = specified_credential_ids
        else:
            raise ValueError(
                "Not all specified credentials are associated with connector"
            )

    if not credential_ids:
        raise ValueError(
            "Connector has no valid credentials, cannot create index attempts."
        )

    # A crawl from the beginning cannot start while a reindex builds FUTURE; an
    # incremental run can. Checked once, before any pair is marked.
    if from_beginning:
        raise_if_port_reindex_in_progress(db_session)

    # Prevents index attempts for cc pairs that already have an index attempt currently running
    skipped_credentials = [
        credential_id
        for credential_id in credential_ids
        if get_index_attempts_for_cc_pair(
            cc_pair_identifier=ConnectorCredentialPairIdentifier(
                connector_id=connector_id,
                credential_id=credential_id,
            ),
            only_current=True,
            db_session=db_session,
            disinclude_finished=True,
        )
    ]

    connector_credential_pairs = [
        get_connector_credential_pair(
            db_session=db_session,
            connector_id=connector_id,
            credential_id=credential_id,
        )
        for credential_id in credential_ids
        if credential_id not in skipped_credentials
    ]

    num_triggers = 0
    for cc_pair in connector_credential_pairs:
        if cc_pair is not None:
            indexing_mode = IndexingMode.UPDATE
            if from_beginning:
                indexing_mode = IndexingMode.REINDEX

            # A queued full run covers an update; do not downgrade it. It can
            # sit for a while when a port-flow reindex holds it until the swap.
            if (
                indexing_mode == IndexingMode.UPDATE
                and cc_pair.indexing_trigger == IndexingMode.REINDEX
            ):
                num_triggers += 1
                continue

            mark_ccpair_with_indexing_trigger(cc_pair.id, indexing_mode, db_session)
            num_triggers += 1

            logger.info(
                "connector_run_once - marking cc_pair with indexing trigger: connector=%s cc_pair=%s indexing_trigger=%s",
                connector_id,
                cc_pair.id,
                indexing_mode,
            )

    priority = OnyxCeleryPriority.HIGH

    # run the beat task to pick up the triggers immediately
    logger.info("Sending indexing check task with priority %s", priority)
    client_app.send_task(
        OnyxCeleryTask.CHECK_FOR_INDEXING,
        priority=priority,
        kwargs={"tenant_id": tenant_id},
        expires=CHECK_FOR_INDEXING_EXPIRES_SECONDS,
    )

    return num_triggers


@router.get("/admin/connector/event-sources")
def get_event_sources(
    _: User = Depends(require_permission(Permission.MANAGE_CONNECTORS)),
    db_session: Session = Depends(get_session),
) -> list[EventSourceSnapshot]:
    """The sources that can receive pushed events, and their endpoints."""
    load_event_sources()
    return [
        EventSourceSnapshot(
            source=spec.source,
            callback_urls=[
                webhook_callback_url(spec.slug, endpoint) for endpoint in spec.endpoints
            ],
            receiving=_is_receiving(
                spec, len(get_active_event_cc_pairs(db_session, spec.source))
            ),
        )
        for spec in registered_webhook_sources()
    ]


def _is_receiving(spec: WebhookSourceSpec, active_pairs: int) -> bool:
    """An unsigned source refuses deliveries once several pairs are active,
    since it cannot tell them apart."""
    if spec.verifier is None:
        return active_pairs == 1
    return active_pairs > 0
