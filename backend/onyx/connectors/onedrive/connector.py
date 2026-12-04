from collections.abc import Callable, Generator
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from typing_extensions import override

from onyx.access.models import ExternalAccess
from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.interfaces import (
    CheckpointedConnectorWithPermSync,
    CheckpointOutput,
    CredentialsConnector,
    CredentialsProviderInterface,
    GenerateSlimDocumentOutput,
    Resolver,
    SecondsSinceUnixEpoch,
    SlimConnector,
    SlimConnectorWithPermSync,
    SourceApiLimiter,
)
from onyx.connectors.microsoft_utils.config import (
    DEFAULT_AUTHORITY_HOST,
    DEFAULT_GRAPH_API_HOST,
)
from onyx.connectors.microsoft_utils.drive_delta import (
    DEFAULT_DRIVE_DELTA_PAGE_SIZE,
    DRIVE_DELTA_SELECT_FIELDS,
    HTTP_GONE_STATUS,
    DriveDeltaItem,
    build_delta_start_url,
)
from onyx.connectors.microsoft_utils.drive_items import (
    DriveItemContent,
    DriveItemData,
    build_item_relative_path,
    drive_item_in_time_window,
    is_path_excluded,
)
from onyx.connectors.microsoft_utils.graph_env import resolve_microsoft_environment
from onyx.connectors.microsoft_utils.graph_errors import (
    MicrosoftAuthError as OneDriveAuthError,
)
from onyx.connectors.microsoft_utils.graph_errors import (
    MicrosoftGraphError as OneDriveGraphError,
)
from onyx.connectors.microsoft_utils.request_pacer import MicrosoftRequestPacer
from onyx.connectors.models import (
    BasicExpertInfo,
    ConnectorFailure,
    ConnectorMissingCredentialError,
    ConnectorStopSignal,
    Document,
    DocumentFailure,
    EntityFailure,
    HierarchyNode,
    SlimDocument,
)
from onyx.connectors.onedrive.access import (
    get_onedrive_external_access,
)
from onyx.connectors.onedrive.models import (
    OneDriveCheckpoint,
    OneDriveDiscoveredFile,
    OneDriveDrive,
    OneDrivePermission,
    OneDriveReindexCache,
    OneDriveSettings,
    OneDriveUser,
    OneDriveUserDrive,
)
from onyx.connectors.onedrive.scope import normalize_configured_users
from onyx.connectors.onedrive.source_operations import (
    CONFIG_AUTHORITY_HOST,
    CONFIG_GRAPH_API_HOST,
    CONFIG_USERS,
    GRAPH_API_VERSION,
    OneDriveSourceOperations,
)
from onyx.db.enums import HierarchyNodeType
from onyx.file_processing.file_types import is_indexable_file_type
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger

logger = setup_logger()

ROOT_NODE_SUFFIX = "root"
HIERARCHY_ID_SEPARATOR = ":"
METADATA_DRIVE = "drive"
METADATA_PATH = "path"
MAX_USER_LISTING_PAGES = 100_000
MAX_DRIVE_DELTA_PAGES = 100_000
DRIVE_ENTITY_PREFIX = "drive:"
MAX_PERMISSION_ENTRIES = ExternalAccess.MAX_NUM_ENTRIES
MAX_PERMISSION_PAGES = 10_000
MAX_CACHED_FOLDER_PERMISSIONS = 1_000
MAX_REINDEX_FOLDER_DEPTH = 500
PERSONAL_SITE_SEGMENT = "personal"
# A count bounds each all-users probe call. At ~0.3 s per drive lookup this
# keeps a call near one minute, so checkpoints and stop signals stay timely.
MAX_USERS_PROBED_PER_CHECKPOINT = 200


def _last_delta_item_occurrences(
    items: list[DriveDeltaItem],
) -> list[DriveDeltaItem]:
    seen_ids: set[str] = set()
    latest_items: list[DriveDeltaItem] = []
    for item in reversed(items):
        if item.id in seen_ids:
            continue
        seen_ids.add(item.id)
        latest_items.append(item)
    return list(reversed(latest_items))


def hierarchy_item_id(drive_id: str, item_id: str) -> str:
    return HIERARCHY_ID_SEPARATOR.join((drive_id, item_id))


def drive_root_id(drive_id: str) -> str:
    return hierarchy_item_id(drive_id, ROOT_NODE_SUFFIX)


def item_parent_id(drive_id: str, item: DriveDeltaItem) -> str:
    parent = item.parent_reference
    if parent is None or not parent.id:
        return drive_root_id(drive_id)
    path = parent.path or ""
    if "root:/" not in path:
        return drive_root_id(drive_id)
    return hierarchy_item_id(drive_id, parent.id)


def user_root_node(
    user: OneDriveUser,
    drive: OneDriveDrive,
    external_access: ExternalAccess | None = None,
) -> HierarchyNode:
    return HierarchyNode(
        raw_node_id=drive_root_id(drive.id),
        raw_parent_id=None,
        display_name=user.display_name or user.user_principal_name,
        link=drive.web_url,
        node_type=HierarchyNodeType.MY_DRIVE,
        external_access=external_access,
    )


def _root_access(user: OneDriveUser) -> ExternalAccess:
    return ExternalAccess(
        external_user_emails={user.user_principal_name.lower()},
        external_user_group_ids=set(),
        is_public=False,
    )


def personal_site_from_link(link: str) -> tuple[str, str] | None:
    """Returns the host and `personal/<owner>` path of a OneDrive web URL."""
    parts = urlsplit(link)
    segments = [segment for segment in parts.path.split("/") if segment]
    if (
        parts.scheme != "https"
        or not parts.hostname
        or len(segments) < 2
        or segments[0].lower() != PERSONAL_SITE_SEGMENT
    ):
        return None
    return parts.hostname, f"{segments[0]}/{segments[1]}"


def folder_node(
    drive: OneDriveDrive,
    item: DriveDeltaItem,
    external_access: ExternalAccess | None = None,
) -> HierarchyNode:
    return HierarchyNode(
        raw_node_id=hierarchy_item_id(drive.id, item.id),
        raw_parent_id=item_parent_id(drive.id, item),
        display_name=item.name or "",
        link=item.web_url,
        node_type=HierarchyNodeType.FOLDER,
        external_access=external_access,
    )


def _owner(item: DriveItemData) -> list[BasicExpertInfo] | None:
    if not item.last_modified_by_display_name and not item.last_modified_by_email:
        return None
    return [
        BasicExpertInfo(
            display_name=item.last_modified_by_display_name,
            email=item.last_modified_by_email,
        )
    ]


def drive_item_document(
    item: DriveItemData,
    drive: OneDriveDrive,
    content: DriveItemContent,
    parent_hierarchy_raw_node_id: str,
    external_access: ExternalAccess | None = None,
) -> Document:
    return Document(
        id=item.id,
        sections=content.sections,
        source=DocumentSource.ONEDRIVE,
        semantic_identifier=item.name,
        title=item.name,
        doc_created_at=item.created_datetime,
        doc_updated_at=item.last_modified_datetime,
        primary_owners=_owner(item),
        metadata={
            METADATA_DRIVE: drive.name,
            METADATA_PATH: build_item_relative_path(
                item.parent_reference_path, item.name
            ),
        },
        external_access=external_access or ExternalAccess.empty(),
        parent_hierarchy_raw_node_id=parent_hierarchy_raw_node_id,
        file_id=content.staged_file_id,
        source_mime_type=item.mime_type,
        source_size_bytes=item.size,
    )


def _entity_failure(
    user: OneDriveUser | str, message: str, error: Exception | None = None
) -> ConnectorFailure:
    identifier = user.user_principal_name if isinstance(user, OneDriveUser) else user
    return ConnectorFailure(
        failed_entity=EntityFailure(entity_id=f"{DRIVE_ENTITY_PREFIX}{identifier}"),
        failure_message=message,
        exception=error,
    )


def _is_locked_drive(failure: ConnectorFailure) -> bool:
    """Indexing skips a locked drive, so the slim walk skips it too. Other
    refusals still stop the walk, so pruning keeps documents it could not read."""
    return (
        failure.failed_entity is not None
        and isinstance(failure.exception, OneDriveGraphError)
        and failure.exception.is_locked
    )


def _document_failure(item: DriveItemData, error: Exception) -> ConnectorFailure:
    return ConnectorFailure(
        failed_document=DocumentFailure(
            document_id=item.id, document_link=item.web_url
        ),
        failure_message=f"OneDrive document `{item.name}` failed: {error}",
        exception=error,
    )


def _reindex_failure(
    failed: DocumentFailure, message: str, error: Exception | None = None
) -> ConnectorFailure:
    return ConnectorFailure(
        failed_document=failed,
        failure_message=f"OneDrive targeted reindex failed: {message}",
        exception=error,
    )


class _ReindexTargetError(Exception):
    """One target cannot be re-fetched; the other targets continue."""


class OneDriveConnector(
    SlimConnector,
    SlimConnectorWithPermSync,
    CredentialsConnector,
    CheckpointedConnectorWithPermSync[OneDriveCheckpoint],
    Resolver,
):
    def __init__(
        self,
        users: list[str] | None = None,
        excluded_paths: list[str] | None = None,
        treat_organization_link_as_public: bool = False,
        authority_host: str = DEFAULT_AUTHORITY_HOST,
        graph_api_host: str = DEFAULT_GRAPH_API_HOST,
        # Read by the limiter factory from the stored config, not here.
        ru_per_minute: int | None = None,  # noqa: ARG002
    ) -> None:
        normalized_users = normalize_configured_users(users)
        self.settings = OneDriveSettings(
            users=normalized_users,
            excluded_paths=[
                path.strip() for path in excluded_paths or [] if path.strip()
            ],
            treat_organization_link_as_public=treat_organization_link_as_public,
            authority_host=authority_host.rstrip("/"),
            graph_api_host=graph_api_host.rstrip("/"),
        )
        resolve_microsoft_environment(
            self.settings.graph_api_host, self.settings.authority_host
        )
        self._ops: OneDriveSourceOperations | None = None
        self._folder_access: dict[str, ExternalAccess] = {}

    @property
    def ops(self) -> OneDriveSourceOperations:
        if self._ops is None:
            raise ConnectorMissingCredentialError("OneDrive")
        return self._ops

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        self.set_credentials_provider(
            OnyxStaticCredentialsProvider(
                None, DocumentSource.ONEDRIVE.value, credentials
            )
        )
        return None

    def set_credentials_provider(
        self, credentials_provider: CredentialsProviderInterface
    ) -> None:
        self._ops = OneDriveSourceOperations(
            credentials_provider=credentials_provider,
            connector_specific_config={
                CONFIG_AUTHORITY_HOST: self.settings.authority_host,
                CONFIG_GRAPH_API_HOST: self.settings.graph_api_host,
                CONFIG_USERS: self.settings.users,
            },
        )
        self._ops.request_pacer = self._request_pacer()

    def _request_pacer(self) -> MicrosoftRequestPacer | None:
        limiter = self.source_api_limiter
        return MicrosoftRequestPacer(limiter) if limiter is not None else None

    @override
    def set_source_api_limiter(self, limiter: SourceApiLimiter) -> None:
        super().set_source_api_limiter(limiter)
        if self._ops is not None:
            self._ops.request_pacer = self._request_pacer()

    def validate_connector_settings(self) -> None:
        resolve_microsoft_environment(
            self.settings.graph_api_host, self.settings.authority_host
        )

    def build_dummy_checkpoint(self) -> OneDriveCheckpoint:
        return OneDriveCheckpoint(has_more=True)

    def validate_checkpoint_json(self, checkpoint_json: str) -> OneDriveCheckpoint:
        return OneDriveCheckpoint.model_validate_json(checkpoint_json)

    def _clear_current_user(self, checkpoint: OneDriveCheckpoint) -> None:
        checkpoint.current_user = None
        checkpoint.current_drive = None
        checkpoint.delta_cursor = None
        checkpoint.current_drive_delta_resync_attempted = False
        checkpoint.delta_started = False
        checkpoint.delta_pages = 0

    def _finish_drive(self, checkpoint: OneDriveCheckpoint) -> None:
        self._clear_current_user(checkpoint)
        self._folder_access.clear()

    def _list_all_permissions(
        self, drive_id: str, item_id: str
    ) -> list[OneDrivePermission]:
        permissions: list[OneDrivePermission] = []
        next_link: str | None = None
        for _ in range(MAX_PERMISSION_PAGES):
            request_url = next_link
            page = self.ops.list_permissions(
                drive_id=drive_id,
                item_id=item_id,
                next_link=next_link,
            )
            permissions.extend(page.permissions)
            if len(permissions) > MAX_PERMISSION_ENTRIES:
                raise ValueError(
                    f"OneDrive item `{item_id}` exceeds the permission entry limit."
                )
            next_link = page.next_link
            if next_link is None:
                return permissions
            if next_link == request_url:
                raise ValueError(
                    f"OneDrive item `{item_id}` returned a repeated permission cursor."
                )
        raise ValueError(
            f"OneDrive item `{item_id}` exceeds the permission page limit."
        )

    def _direct_access(
        self,
        user: OneDriveUser,
        drive: OneDriveDrive,
        item_id: str,
    ) -> ExternalAccess:
        permissions: list[OneDrivePermission] = self._list_all_permissions(
            drive.id, item_id
        )
        return get_onedrive_external_access(
            permissions,
            user.user_principal_name,
            self.settings.treat_organization_link_as_public,
        )

    def _item_access(
        self,
        user: OneDriveUser,
        drive: OneDriveDrive,
        item: DriveDeltaItem,
    ) -> ExternalAccess:
        parent_id = item.parent_reference.id if item.parent_reference else None
        parent_access = self._folder_access.get(
            hierarchy_item_id(drive.id, parent_id) if parent_id else ""
        )
        if not item.is_folder and item.shared is None and parent_access is not None:
            return parent_access
        access = self._direct_access(user, drive, item.id)
        if item.is_folder:
            cache_key = hierarchy_item_id(drive.id, item.id)
            self._folder_access[cache_key] = access
            if len(self._folder_access) > MAX_CACHED_FOLDER_PERMISSIONS:
                oldest_key = next(iter(self._folder_access))
                del self._folder_access[oldest_key]
        return access

    def _select_explicit_user(
        self, checkpoint: OneDriveCheckpoint
    ) -> Generator[ConnectorFailure, None, None]:
        if checkpoint.configured_user_index >= len(self.settings.users):
            checkpoint.has_more = False
            return
        identifier = self.settings.users[checkpoint.configured_user_index]
        try:
            user = self.ops.get_user(identifier=identifier)
        except OneDriveGraphError as error:
            if not error.is_permanent_refusal:
                raise
            checkpoint.configured_user_index += 1
            yield _entity_failure(identifier, str(error), error)
            return
        checkpoint.configured_user_index += 1
        if user is None:
            yield _entity_failure(identifier, f"No user matches `{identifier}`.")
            return
        checkpoint.current_user = user

    def _select_discovered_user(self, checkpoint: OneDriveCheckpoint) -> None:
        if not checkpoint.user_page:
            if checkpoint.user_listing_started and checkpoint.users_next_link is None:
                checkpoint.has_more = False
                return
            if checkpoint.user_listing_pages >= MAX_USER_LISTING_PAGES:
                raise RuntimeError(
                    f"OneDrive user listing exceeded {MAX_USER_LISTING_PAGES} pages."
                )
            request_next_link = checkpoint.users_next_link
            page = self.ops.list_users(next_link=request_next_link)
            if request_next_link is not None and page.next_link == request_next_link:
                raise RuntimeError("OneDrive user listing cursor did not advance.")
            checkpoint.user_listing_started = True
            checkpoint.user_listing_pages += 1
            checkpoint.users_next_link = page.next_link
            checkpoint.user_page = page.users
        if checkpoint.user_page:
            checkpoint.current_user = checkpoint.user_page.pop(0)

    def _open_current_drive(
        self, checkpoint: OneDriveCheckpoint
    ) -> Generator[ConnectorFailure, None, None]:
        user = checkpoint.current_user
        if user is None:
            return
        try:
            drive = self.ops.get_default_drive(user_id=user.id)
        except OneDriveGraphError as error:
            if not error.is_permanent_refusal:
                raise
            if self.settings.indexes_all_users:
                logger.info(
                    "OneDrive: skipping inaccessible drive for %s (%s)",
                    user.user_principal_name,
                    error.code,
                )
            yield _entity_failure(user, str(error), error)
            self._clear_current_user(checkpoint)
            return
        if drive is None:
            if self.settings.indexes_all_users:
                logger.debug(
                    "OneDrive: skipping %s without a drive", user.user_principal_name
                )
            else:
                yield _entity_failure(
                    user, f"`{user.user_principal_name}` has no OneDrive."
                )
            self._clear_current_user(checkpoint)
            return
        checkpoint.current_drive = drive

    def _open_next_discovered_drive(
        self, checkpoint: OneDriveCheckpoint
    ) -> Generator[ConnectorFailure, None, None]:
        """Probe tenant users until one has a drive. Most users in a large
        tenant have none, so one call skips many of them instead of ending a
        checkpoint per user; the budget keeps each call short."""
        for _ in range(MAX_USERS_PROBED_PER_CHECKPOINT):
            if checkpoint.current_drive is not None:
                return
            if checkpoint.current_user is None:
                self._select_discovered_user(checkpoint)
                if checkpoint.current_user is None:
                    return
            yield from self._open_current_drive(checkpoint)

    def _path_allowed(self, item: DriveDeltaItem) -> bool:
        path = build_item_relative_path(
            item.parent_reference.path if item.parent_reference else None,
            item.name or "",
        )
        return not is_path_excluded(path, self.settings.excluded_paths)

    def _item_allowed(
        self,
        item: DriveDeltaItem,
        start_at: datetime | None,
        end_at: datetime | None,
    ) -> bool:
        if not is_indexable_file_type(item.name or "", None, allow_images=True):
            return False
        graph_json = item.to_graph_json()
        if not drive_item_in_time_window(graph_json, start_at, end_at):
            return False
        return self._path_allowed(item)

    def _file_output(
        self,
        item: DriveDeltaItem,
        drive: OneDriveDrive,
        external_access: ExternalAccess | None = None,
    ) -> Document | ConnectorFailure | None:
        drive_item = DriveItemData.from_graph_json(item.to_graph_json())
        if drive_item.drive_id is None:
            drive_item = drive_item.model_copy(update={"drive_id": drive.id})
        try:
            content = self.ops.download_item(
                item=drive_item, raw_file_callback=self.raw_file_callback
            )
        except ConnectorStopSignal:
            raise
        except Exception as error:
            return _document_failure(drive_item, error)
        if content is None:
            return None
        parent = item_parent_id(drive.id, item)
        return drive_item_document(
            drive_item, drive, content, parent, external_access=external_access
        )

    @staticmethod
    def _is_drive_local_delta_error(
        error: OneDriveGraphError,
        checkpoint: OneDriveCheckpoint,
    ) -> bool:
        repeated_resync = (
            error.status == HTTP_GONE_STATUS
            and checkpoint.current_drive_delta_resync_attempted
        )
        return error.is_permanent_refusal or repeated_resync

    def _read_item_access(
        self,
        user: OneDriveUser,
        drive: OneDriveDrive,
        item: DriveDeltaItem,
        include_permissions: bool,
        to_failure: Callable[[Exception], ConnectorFailure],
    ) -> ExternalAccess | ConnectorFailure | None:
        """The item's access, None without permission sync, or the failure
        that ``to_failure`` makes when the read fails for this item only."""
        if not include_permissions:
            return None
        try:
            return self._item_access(user, drive, item)
        except OneDriveGraphError as error:
            if error.fails_the_attempt:
                raise
            return to_failure(error)
        except ConnectorStopSignal:
            raise
        except Exception as error:
            return to_failure(error)

    def _discover_delta_page(
        self,
        checkpoint: OneDriveCheckpoint,
        user: OneDriveUser,
        drive: OneDriveDrive,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        *,
        include_permissions: bool,
    ) -> Generator[
        OneDriveDiscoveredFile | HierarchyNode | ConnectorFailure, None, None
    ]:
        start_at = datetime.fromtimestamp(start, tz=timezone.utc) if start else None
        end_at = datetime.fromtimestamp(end, tz=timezone.utc) if end else None
        page_url = checkpoint.delta_cursor or build_delta_start_url(
            f"{self.settings.graph_api_host}/{GRAPH_API_VERSION}",
            drive.id,
            start=start_at,
            page_size=DEFAULT_DRIVE_DELTA_PAGE_SIZE,
            select_fields=DRIVE_DELTA_SELECT_FIELDS,
        )
        if checkpoint.delta_pages >= MAX_DRIVE_DELTA_PAGES:
            raise RuntimeError(
                f"OneDrive delta exceeded {MAX_DRIVE_DELTA_PAGES} pages "
                f"for drive `{drive.id}`."
            )
        try:
            result = self.ops.get_delta_page(
                drive_id=drive.id,
                page_url=page_url,
                page_size=DEFAULT_DRIVE_DELTA_PAGE_SIZE,
                allow_full_resync=not (checkpoint.current_drive_delta_resync_attempted),
            )
        except OneDriveGraphError as error:
            if not self._is_drive_local_delta_error(error, checkpoint):
                raise
            if self.settings.indexes_all_users:
                logger.info(
                    "OneDrive: skipping inaccessible delta for %s (%s)",
                    user.user_principal_name,
                    error.code,
                )
            yield _entity_failure(user, str(error), error)
            self._finish_drive(checkpoint)
            return
        if not result.resync_after_410 and result.next_checkpoint_url == page_url:
            raise RuntimeError(
                f"OneDrive delta cursor did not advance for drive `{drive.id}`."
            )
        checkpoint.delta_pages += 1
        if not checkpoint.delta_started:
            yield user_root_node(
                user, drive, _root_access(user) if include_permissions else None
            )
        checkpoint.delta_started = True
        checkpoint.delta_cursor = result.next_checkpoint_url
        if result.resync_after_410:
            checkpoint.current_drive_delta_resync_attempted = True
            return
        for item in _last_delta_item_occurrences(result.page.items):
            if item.is_tombstone:
                continue
            if item.is_folder:
                if not self._path_allowed(item):
                    continue
                folder_access = self._read_item_access(
                    user,
                    drive,
                    item,
                    include_permissions,
                    lambda error, item_id=item.id: _entity_failure(
                        item_id, str(error), error
                    ),
                )
                if isinstance(folder_access, ConnectorFailure):
                    yield folder_access
                    continue
                yield folder_node(drive, item, folder_access)
                continue
            if not item.is_file or not self._item_allowed(item, None, end_at):
                continue
            access = self._read_item_access(
                user,
                drive,
                item,
                include_permissions,
                lambda error, file=item: _document_failure(
                    DriveItemData.from_graph_json(file.to_graph_json()), error
                ),
            )
            if isinstance(access, ConnectorFailure):
                yield access
                continue
            yield OneDriveDiscoveredFile(
                drive=drive,
                item=item,
                external_access=access,
            )
        if result.next_checkpoint_url is None:
            self._finish_drive(checkpoint)

    def _discover_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: OneDriveCheckpoint,
        *,
        include_permissions: bool,
    ) -> Generator[
        OneDriveDiscoveredFile | HierarchyNode | ConnectorFailure,
        None,
        OneDriveCheckpoint,
    ]:
        if self.settings.indexes_all_users:
            yield from self._open_next_discovered_drive(checkpoint)
        else:
            if checkpoint.current_user is None:
                yield from self._select_explicit_user(checkpoint)
            if checkpoint.current_user is not None and checkpoint.current_drive is None:
                yield from self._open_current_drive(checkpoint)
        drive = checkpoint.current_drive
        if drive is None:
            return checkpoint
        user = checkpoint.current_user
        if user is None:
            raise RuntimeError("OneDrive checkpoint has a current drive but no user.")
        yield from self._discover_delta_page(
            checkpoint,
            user,
            drive,
            start,
            end,
            include_permissions=include_permissions,
        )
        return checkpoint

    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: OneDriveCheckpoint,
        *,
        include_permissions: bool = False,
    ) -> CheckpointOutput[OneDriveCheckpoint]:
        for item in self._discover_from_checkpoint(
            start,
            end,
            checkpoint,
            include_permissions=include_permissions,
        ):
            if not isinstance(item, OneDriveDiscoveredFile):
                yield item
                continue
            output = self._file_output(
                item.item,
                item.drive,
                item.external_access,
            )
            if output is not None:
                yield output
        return checkpoint

    def load_from_checkpoint_with_perm_sync(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: OneDriveCheckpoint,
    ) -> CheckpointOutput[OneDriveCheckpoint]:
        return self.load_from_checkpoint(
            start,
            end,
            checkpoint,
            include_permissions=True,
        )

    def _slim_document(self, discovered: OneDriveDiscoveredFile) -> SlimDocument:
        item = discovered.item
        drive = discovered.drive
        return SlimDocument(
            id=item.id,
            external_access=discovered.external_access or ExternalAccess.empty(),
            parent_hierarchy_raw_node_id=item_parent_id(drive.id, item),
            doc_created_at=item.created_datetime,
        )

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
        *,
        include_permissions: bool = False,
    ) -> GenerateSlimDocumentOutput:
        del start, end
        checkpoint = self.build_dummy_checkpoint()
        while checkpoint.has_more:
            if callback and callback.should_stop():
                return
            batch: list[SlimDocument | HierarchyNode] = []
            for item in self._discover_from_checkpoint(
                0,
                0,
                checkpoint,
                include_permissions=include_permissions,
            ):
                if isinstance(item, ConnectorFailure):
                    if item.exception is None or _is_locked_drive(item):
                        continue
                    raise RuntimeError(
                        f"OneDrive slim retrieval failed: {item.failure_message}"
                    ) from item.exception
                batch.append(
                    self._slim_document(item)
                    if isinstance(item, OneDriveDiscoveredFile)
                    else item
                )
            if batch:
                yield batch
            if callback:
                callback.progress("onedrive_slim_retrieval", 1)

    def retrieve_all_slim_docs_perm_sync(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        yield from self.retrieve_all_slim_docs(
            start,
            end,
            callback,
            include_permissions=True,
        )

    def _cached_user(
        self, identifier: str, cache: OneDriveReindexCache
    ) -> OneDriveUser | None:
        if identifier not in cache.users:
            cache.users[identifier] = self.ops.get_user(identifier=identifier)
        return cache.users[identifier]

    def _configured_drives(
        self, cache: OneDriveReindexCache
    ) -> list[OneDriveUserDrive]:
        if cache.configured_drives is not None:
            return cache.configured_drives
        drives: list[OneDriveUserDrive] = []
        for identifier in self.settings.users:
            try:
                user = self._cached_user(identifier, cache)
                drive = self.ops.get_default_drive(user_id=user.id) if user else None
            except OneDriveGraphError as error:
                if not error.is_permanent_refusal:
                    raise
                continue
            if user is not None and drive is not None:
                drives.append(OneDriveUserDrive(user=user, drive=drive))
        cache.configured_drives = drives
        return drives

    def _linked_drive(
        self, document_link: str, cache: OneDriveReindexCache
    ) -> OneDriveUserDrive | None:
        """Finds the indexed drive a recorded web URL points at.

        Returns None when the URL is not a OneDrive personal site URL. Raises
        when the URL names a drive this connector does not index.
        """
        site = personal_site_from_link(document_link)
        if site is None:
            return None
        hostname, site_path = site
        site_key = f"{hostname}/{site_path}".casefold()
        if site_key not in cache.personal_drives:
            cache.personal_drives[site_key] = self.ops.get_personal_site_drive(
                hostname=hostname, site_path=site_path
            )
        personal = cache.personal_drives[site_key]
        if personal is None:
            raise _ReindexTargetError(f"No OneDrive exists at `{site_path}`.")
        if not self.settings.indexes_all_users:
            for configured in self._configured_drives(cache):
                if configured.drive.id == personal.drive.id:
                    return configured
            raise _ReindexTargetError(
                f"The OneDrive at `{site_path}` does not belong to a configured user."
            )
        owner = (
            self._cached_user(personal.owner_id, cache) if personal.owner_id else None
        )
        if owner is None:
            raise _ReindexTargetError(
                f"The owner of the OneDrive at `{site_path}` is not an indexed user."
            )
        # The crawl reads only each user's default drive.
        if owner.id not in cache.default_drives:
            cache.default_drives[owner.id] = self.ops.get_default_drive(
                user_id=owner.id
            )
        default_drive = cache.default_drives[owner.id]
        if default_drive is None or default_drive.id != personal.drive.id:
            raise _ReindexTargetError(
                f"The drive at `{site_path}` is not its owner's default OneDrive."
            )
        return OneDriveUserDrive(user=owner, drive=default_drive)

    def _locate_item(
        self, failed: DocumentFailure, cache: OneDriveReindexCache
    ) -> tuple[OneDriveUserDrive, DriveDeltaItem]:
        linked = (
            self._linked_drive(failed.document_link, cache)
            if failed.document_link
            else None
        )
        if linked is not None:
            candidates = [linked]
        elif self.settings.indexes_all_users:
            reason = (
                f"`{failed.document_link}` is not a OneDrive personal site URL."
                if failed.document_link
                else "this target has none."
            )
            raise _ReindexTargetError(
                "A connector that indexes all users needs the document's OneDrive "
                f"web URL to find its drive; {reason}"
            )
        else:
            candidates = self._configured_drives(cache)
        for candidate in candidates:
            item = self.ops.get_drive_item(
                drive_id=candidate.drive.id, item_id=failed.document_id
            )
            if item is not None and not item.is_tombstone:
                return candidate, item
        raise _ReindexTargetError(
            f"Item `{failed.document_id}` is not in an indexed OneDrive."
        )

    def _ancestor_nodes(
        self,
        owned: OneDriveUserDrive,
        item: DriveDeltaItem,
        cache: OneDriveReindexCache,
        include_permissions: bool,
    ) -> Generator[HierarchyNode, None, None]:
        user, drive = owned.user, owned.drive
        root_id = drive_root_id(drive.id)
        # Walk up to the drive root or to a folder this call already emitted.
        folders: list[DriveDeltaItem] = []
        current = item
        while True:
            parent_node_id = item_parent_id(drive.id, current)
            parent = current.parent_reference
            if (
                parent_node_id == root_id
                or parent_node_id in cache.emitted_node_ids
                or parent is None
                or parent.id is None
            ):
                break
            if len(folders) >= MAX_REINDEX_FOLDER_DEPTH:
                raise _ReindexTargetError(
                    f"Item `{item.id}` is nested deeper than "
                    f"{MAX_REINDEX_FOLDER_DEPTH} folders."
                )
            folder = self.ops.get_drive_item(drive_id=drive.id, item_id=parent.id)
            if folder is None:
                raise _ReindexTargetError(f"Parent folder `{parent.id}` was not found.")
            folders.append(folder)
            current = folder
        if root_id not in cache.emitted_node_ids:
            cache.emitted_node_ids.add(root_id)
            yield user_root_node(
                user, drive, _root_access(user) if include_permissions else None
            )
        # Top-down, so each folder's access is cached before its children use it.
        for folder in reversed(folders):
            access = (
                self._item_access(user, drive, folder) if include_permissions else None
            )
            node = folder_node(drive, folder, access)
            cache.emitted_node_ids.add(node.raw_node_id)
            yield node

    def _reindex_target(
        self,
        failed: DocumentFailure,
        cache: OneDriveReindexCache,
        include_permissions: bool,
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        owned, item = self._locate_item(failed, cache)
        if not item.is_file:
            raise _ReindexTargetError(f"Item `{item.id}` is not a file.")
        if not self._item_allowed(item, None, None):
            raise _ReindexTargetError(
                f"`{item.name}` has an unsupported file type or an excluded path."
            )
        yield from self._ancestor_nodes(owned, item, cache, include_permissions)
        access = (
            self._item_access(owned.user, owned.drive, item)
            if include_permissions
            else None
        )
        output = self._file_output(item, owned.drive, access)
        if output is None:
            raise _ReindexTargetError(
                f"`{item.name}` was skipped: its content type is excluded or it "
                "is over the size limit."
            )
        yield output

    def reindex(
        self,
        errors: list[ConnectorFailure],
        include_permissions: bool = False,
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        """Re-fetches failed documents by drive item id.

        The recorded web URL names the owner's personal site, which gives the
        drive. Targets without a URL are looked up in each configured user's
        drive; a connector that indexes all users cannot look them up.
        """
        if self._ops is None:
            raise ConnectorMissingCredentialError("OneDrive")
        cache = OneDriveReindexCache()
        self._folder_access.clear()
        try:
            for error in errors:
                failed = error.failed_document
                if failed is None:
                    continue
                try:
                    yield from self._reindex_target(failed, cache, include_permissions)
                except OneDriveAuthError:
                    raise
                except OneDriveGraphError as graph_error:
                    if graph_error.fails_the_attempt:
                        raise
                    yield _reindex_failure(failed, str(graph_error), graph_error)
                except ConnectorStopSignal:
                    raise
                except Exception as target_error:
                    yield _reindex_failure(failed, str(target_error), target_error)
        finally:
            self._folder_access.clear()
