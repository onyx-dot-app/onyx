import threading
import time
from collections import Counter
from collections.abc import Generator, Iterator

from pydantic import BaseModel

from ee.onyx.db.external_perm import ExternalUserGroup
from ee.onyx.external_permissions.google_drive.folder_retrieval import (
    get_modified_folders,
)
from ee.onyx.external_permissions.google_drive.models import (
    GoogleDrivePermission,
    PermissionType,
)
from ee.onyx.external_permissions.google_drive.permission_retrieval import (
    get_permissions_by_ids,
)
from ee.onyx.external_permissions.models import SyncEntityFailure
from ee.onyx.external_permissions.utils import (
    MAX_FAILED_ENTITY_FRACTION,
    credential_json,
)
from onyx.access.utils import build_domain_group_id
from onyx.configs.app_configs import PERMISSION_SYNC_TIMEOUT
from onyx.configs.constants import DocumentSource
from onyx.connectors.factory import build_connector_kwargs
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.google_drive.source_operations import (
    GoogleDriveHttpError,
    GoogleDriveSourceOperations,
)
from onyx.connectors.source_api_limiter import build_source_api_limiter
from onyx.db.enums import SyncEntityKind
from onyx.db.models import ConnectorCredentialPair
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import ThreadSafeSet, drain

logger = setup_logger()

# Users, Google groups and shared drives each list on their own, so each phase
# lists this many of them at once. The source API limiter, when it is on,
# still paces every call against the credential's budget.
CRAWL_WORKERS = 16


"""
Folder Permission Sync.

Each folder is treated as a group. Each file has all ancestor folders
as groups.
"""


class FolderInfo(BaseModel):
    id: str
    permissions: list[GoogleDrivePermission]


def _deadline_passed(deadline: float) -> bool:
    """A stop check for the API limiter: raises the deadline's TimeoutError,
    so a wait for the budget ends as the other phases do."""
    _check_sync_deadline(deadline)
    return False


def _check_sync_deadline(deadline: float) -> None:
    """The sync's non-yielding enumeration phases can each run for hours on
    large domains, where consumer-side timeouts (checked between yields) and
    celery soft_time_limit (inert on thread pools) never fire — every long
    loop in this module must check the shared deadline itself."""
    if time.monotonic() > deadline:
        raise TimeoutError(
            f"Drive group sync exceeded {PERMISSION_SYNC_TIMEOUT}s before completing "
            "enumeration; failing the sync so the worker releases its lock "
            "and fence instead of running indefinitely."
        )


def _get_all_folders(
    google_drive_connector: GoogleDriveConnector,
    skip_folders_without_permissions: bool,
    deadline: float | None = None,
) -> Generator[FolderInfo | SyncEntityFailure, None, None]:
    """Have to get all folders since the group syncing system assumes all groups
    are returned every time.

    Users are crawled ``CRAWL_WORKERS`` at a time. Folders are yielded as they
    are discovered rather than accumulated into a list, so the full
    folder/permission graph is never resident at once.

    TODO: tweak things so we can fetch deltas.
    """
    crawl_deadline = (
        deadline if deadline is not None else time.monotonic() + PERMISSION_SYNC_TIMEOUT
    )

    seen_folder_ids: ThreadSafeSet[str] = ThreadSafeSet()
    skip_counts: Counter[str] = Counter()
    skip_counts_lock = threading.Lock()
    # Set when the consumer stops early, so the other users' crawls end at
    # their next folder and do not hold the pool open until the deadline.
    stop = threading.Event()

    def _get_all_folders_for_user(user_email: str) -> Generator[FolderInfo, None, None]:
        ops = google_drive_connector.ops
        for folder in get_modified_folders(ops=ops, user_email=user_email):
            _check_sync_deadline(crawl_deadline)
            if stop.is_set():
                return
            folder_id = folder["id"]
            if seen_folder_ids.check_and_add(folder_id):
                with skip_counts_lock:
                    skip_counts["already_seen"] += 1
                continue

            permission_ids = folder.get("permissionIds", [])
            raw_permissions = folder.get("permissions", [])

            if not raw_permissions and permission_ids:
                permissions = get_permissions_by_ids(
                    ops=ops,
                    user_email=user_email,
                    doc_id=folder_id,
                    permission_ids=permission_ids,
                )
            else:
                permissions = [
                    GoogleDrivePermission.from_drive_permission(permission)
                    for permission in raw_permissions
                ]

            # Don't include inherited permissions, those will be captured
            # by the folder/shared drive itself
            permissions = [
                permission
                for permission in permissions
                if permission.inherited_from is None
            ]

            if not permissions and skip_folders_without_permissions:
                with skip_counts_lock:
                    skip_counts["no_permissions"] += 1
                continue

            yield FolderInfo(
                id=folder_id,
                permissions=permissions,
            )

    def _list_user(user_email: str) -> Iterator[FolderInfo | SyncEntityFailure]:
        # A worker whose crawl stopped takes the next queued user, and the
        # listing would read a page before the per-folder check sees the stop.
        if stop.is_set():
            return
        try:
            yield from _get_all_folders_for_user(user_email)
        except TimeoutError:
            raise
        except Exception as e:
            # 401 indicates a customer-side credential issue (token revoked /
            # expired), not a bug — surface as a warning instead of an error.
            if isinstance(e, GoogleDriveHttpError) and e.status_code == 401:
                logger.warning(
                    "Google Drive returned 401 for user %s; credentials may need to be reconnected. %s",
                    user_email,
                    e,
                )
            else:
                logger.exception("Error getting folders for user %s", user_email)
            yield SyncEntityFailure(
                kind=SyncEntityKind.USER, id=user_email, message=str(e)
            )

    failed_count = 0
    user_emails = google_drive_connector._get_all_user_emails()
    crawl = drain(user_emails, _list_user, CRAWL_WORKERS)
    try:
        for item in crawl:
            yield item
            if isinstance(item, SyncEntityFailure):
                failed_count += 1
                if failed_count > MAX_FAILED_ENTITY_FRACTION * len(user_emails):
                    raise RuntimeError(
                        "Too many failed folder fetches during group sync"
                    )
    finally:
        # Stop before the close: the close waits for the running crawls.
        stop.set()
        crawl.close()

    if skip_counts:
        logger.info(
            "Folder scan complete: skipped %d folders without permissions "
            "and %d already-seen folders.",
            skip_counts["no_permissions"],
            skip_counts["already_seen"],
        )


def _drive_folder_to_onyx_group(
    folder: FolderInfo,
    group_email_to_member_emails_map: dict[str, list[str]],
) -> ExternalUserGroup:
    """
    Converts a folder into an Onyx group.
    """
    anyone_can_access = False
    folder_member_emails: set[str] = set()

    for permission in folder.permissions:
        if permission.type == PermissionType.USER:
            if permission.email_address is None:
                logger.warning(
                    "User email is None for folder %s permission %s",
                    folder.id,
                    permission,
                )
                continue
            folder_member_emails.add(permission.email_address)
        elif permission.type == PermissionType.GROUP:
            if permission.email_address not in group_email_to_member_emails_map:
                logger.warning(
                    "Group email %s for folder %s not found in group_email_to_member_emails_map",
                    permission.email_address,
                    folder.id,
                )
                continue
            folder_member_emails.update(
                group_email_to_member_emails_map[permission.email_address]
            )
        elif permission.type == PermissionType.ANYONE:
            anyone_can_access = True

    return ExternalUserGroup(
        id=folder.id,
        user_emails=list(folder_member_emails),
        gives_anyone_access=anyone_can_access,
    )


"""Individual Shared Drive / My Drive Permission Sync"""


def _get_drive_members(
    google_drive_connector: GoogleDriveConnector,
    deadline: float,
) -> dict[str, tuple[set[str], set[str]]]:
    """
    This builds a map of drive ids to their members (group and user emails).
    E.g. {
        "drive_id_1": ({"group_email_1"}, {"user_email_1", "user_email_2"}),
        "drive_id_2": ({"group_email_3"}, {"user_email_3"}),
    }
    """

    # fetches shared drives only
    drive_ids = google_drive_connector.get_all_drive_ids()

    ops = google_drive_connector.ops

    try:
        admin_user = ops.get_admin_user()
    except GoogleDriveHttpError as e:
        # A 403 here means the configured primary admin lacks authority on
        # the Google Workspace directory — the connector is misconfigured
        # (primary admin is not an admin, or delegation isn't granted).
        # Raise PermissionError so the caller marks the sync attempt as a
        # clean failure instead of treating this as an unhandled crash. A
        # 403 for the rate is no such denial: it raises as it is.
        if e.access_denied and e.status_code == 403:
            raise PermissionError(
                f"Primary admin {google_drive_connector.primary_admin_email} "
                "is not authorized on the Google Workspace directory API. "
                "Reconnect the connector with an account that has admin "
                "directory access."
            ) from e
        raise
    is_admin = admin_user.is_admin or admin_user.is_delegated_admin

    def _list_drive(
        drive_id: str,
    ) -> Iterator[tuple[str, tuple[set[str], set[str]]]]:
        _check_sync_deadline(deadline)
        group_emails: set[str] = set()
        user_emails: set[str] = set()

        try:
            for permission in ops.list_drive_members(
                drive_id=drive_id,
                # can only set `useDomainAdminAccess` to true if the user
                # is an admin
                use_domain_admin_access=is_admin,
            ):
                _check_sync_deadline(deadline)
                # NOTE: don't need to check for PermissionType.ANYONE since
                # you can't share a drive with the internet
                if permission["type"] == PermissionType.GROUP:
                    group_emails.add(permission["emailAddress"])
                elif permission["type"] == PermissionType.USER:
                    user_emails.add(permission["emailAddress"])
        except GoogleDriveHttpError as e:
            # Only a denial means "no access". A rate refusal must fail the
            # sync: a drive with no members would remove its users' access.
            if e.access_denied:
                logger.warning(
                    "Error getting permissions for drive id %s. User '%s' likely does not have access to this drive (status=%s). Exception: %s",
                    drive_id,
                    google_drive_connector.primary_admin_email,
                    e.status_code,
                    e,
                )
            else:
                raise e

        yield drive_id, (group_emails, user_emails)

    return dict(drain(list(drive_ids), _list_drive, CRAWL_WORKERS))


def _drive_member_map_to_onyx_groups(
    drive_id_to_members_map: dict[str, tuple[set[str], set[str]]],
    group_email_to_member_emails_map: dict[str, list[str]],
) -> Generator[ExternalUserGroup, None, None]:
    """The `user_emails` for the Shared Drive should be all individuals in the
    Shared Drive + the union of all flattened group emails."""
    for drive_id, (group_emails, user_emails) in drive_id_to_members_map.items():
        drive_member_emails: set[str] = user_emails
        for group_email in group_emails:
            if group_email not in group_email_to_member_emails_map:
                logger.warning(
                    "Group email %s for drive %s not found in group_email_to_member_emails_map",
                    group_email,
                    drive_id,
                )
                continue
            drive_member_emails.update(group_email_to_member_emails_map[group_email])
        yield ExternalUserGroup(
            id=drive_id,
            user_emails=list(drive_member_emails),
        )


def _get_all_domain_users(
    ops: GoogleDriveSourceOperations,
    deadline: float,
) -> list[str]:
    """Every user Google lists in the Workspace domain. This is the real
    membership behind an "everyone at <domain>" Drive share, so a user is only in
    the domain group if Google actually places them in the Workspace, not because
    their email string ends in the domain."""
    user_emails: set[str] = set()
    for email in ops.list_user_emails():
        _check_sync_deadline(deadline)
        user_emails.add(email)
    return list(user_emails)


def _get_all_google_groups(
    ops: GoogleDriveSourceOperations,
    deadline: float,
) -> set[str]:
    """
    This gets all the group emails.
    """
    group_emails: set[str] = set()
    for group_email in ops.list_groups():
        _check_sync_deadline(deadline)
        group_emails.add(group_email)
    return group_emails


def _google_group_to_onyx_group(
    ops: GoogleDriveSourceOperations,
    group_email: str,
    deadline: float,
) -> ExternalUserGroup:
    """
    This maps google group emails to their member emails.
    """
    group_member_emails: set[str] = set()
    for member in ops.list_group_members(group_email=group_email):
        _check_sync_deadline(deadline)
        if member.email:
            group_member_emails.add(member.email)

    return ExternalUserGroup(
        id=group_email,
        user_emails=list(group_member_emails),
    )


def gdrive_group_sync(
    tenant_id: str,  # noqa: ARG001
    cc_pair: ConnectorCredentialPair,
) -> Generator[ExternalUserGroup | SyncEntityFailure, None, None]:
    google_drive_connector = GoogleDriveConnector(
        **build_connector_kwargs(
            cc_pair.connector.source, cc_pair.connector.connector_specific_config
        )
    )
    # One budget for the whole sync: every long enumeration phase below checks
    # this deadline, since none of them yield often (or at all) on big domains.
    sync_deadline = time.monotonic() + PERMISSION_SYNC_TIMEOUT

    # Group sync spends the indexing budget of the credential, and reports
    # Google's rate limits to it. A wait for the budget also checks the
    # deadline.
    limiter = build_source_api_limiter(
        DocumentSource.GOOGLE_DRIVE,
        cc_pair.credential_id,
        lambda: _deadline_passed(sync_deadline),
    )
    if limiter is not None:
        google_drive_connector.set_source_api_limiter(limiter)
    google_drive_connector.load_credentials(credential_json(cc_pair))
    ops = google_drive_connector.ops

    drive_id_to_members_map = _get_drive_members(google_drive_connector, sync_deadline)

    all_group_emails = _get_all_google_groups(ops, sync_deadline)

    # Each google group is an Onyx group, yield those. A group whose members
    # cannot be read is left out of the map, so drives and folders shared
    # with it grant its members nothing.
    def _list_group(
        group_email: str,
    ) -> Iterator[ExternalUserGroup | SyncEntityFailure]:
        _check_sync_deadline(sync_deadline)
        try:
            yield _google_group_to_onyx_group(ops, group_email, sync_deadline)
        except TimeoutError:
            raise
        except Exception as e:
            logger.exception("Error getting members for group %s", group_email)
            yield SyncEntityFailure(
                kind=SyncEntityKind.GROUP, id=group_email, message=str(e)
            )

    group_email_to_member_emails_map: dict[str, list[str]] = {}
    failed_group_count: int = 0
    for item in drain(list(all_group_emails), _list_group, CRAWL_WORKERS):
        if isinstance(item, SyncEntityFailure):
            failed_group_count += 1
            yield item
            if failed_group_count > MAX_FAILED_ENTITY_FRACTION * len(all_group_emails):
                raise RuntimeError(
                    "Too many failed group member fetches during group sync"
                )
            continue
        group_email_to_member_emails_map[item.id] = item.user_emails
        yield item

    for onyx_group in _drive_member_map_to_onyx_groups(
        drive_id_to_members_map, group_email_to_member_emails_map
    ):
        yield onyx_group

    folder_info = _get_all_folders(
        google_drive_connector=google_drive_connector,
        skip_folders_without_permissions=True,
        deadline=sync_deadline,
    )
    for folder in folder_info:
        if isinstance(folder, SyncEntityFailure):
            yield folder
            continue
        yield _drive_folder_to_onyx_group(folder, group_email_to_member_emails_map)

    # "Everyone at <domain>" Drive shares resolve to this group. Only this
    # connector's own domain is enumerable here; a share to a partner domain is
    # populated by that domain's own connector sync.
    domain_users = _get_all_domain_users(ops, sync_deadline)
    if domain_users:
        yield ExternalUserGroup(
            id=build_domain_group_id(google_drive_connector.google_domain),
            user_emails=domain_users,
        )
