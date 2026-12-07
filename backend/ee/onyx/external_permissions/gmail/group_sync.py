import threading
import time
from collections.abc import Callable, Generator, Iterator
from functools import partial

from googleapiclient.errors import HttpError

from ee.onyx.db.external_perm import ExternalUserGroup
from ee.onyx.external_permissions.gmail.models import GroupViewSetting
from ee.onyx.external_permissions.models import SyncEntityFailure
from ee.onyx.external_permissions.utils import (
    MAX_FAILED_ENTITY_FRACTION,
    credential_json,
)
from onyx.configs.app_configs import PERMISSION_SYNC_TIMEOUT
from onyx.connectors.exceptions import InsufficientPermissionsError
from onyx.connectors.factory import build_connector_kwargs
from onyx.connectors.gmail.collaborative_inbox import (
    GROUP_SETTINGS_FIELDS,
    GROUPS_SETTINGS_SCOPE_MISSING_MESSAGE,
    OWN_ACCOUNT,
    VIEW_SETTING_FIELD,
    build_groups_settings_service,
    discover_collaborative_inbox_groups,
    get_group_members,
    has_collaborative_inbox,
    needs_groups_settings_scope,
    read_group_settings,
)
from onyx.connectors.gmail.connector import GmailConnector
from onyx.connectors.gmail.models import GroupMembers, GroupRole
from onyx.connectors.google_utils.google_utils import execute_paginated_retrieval
from onyx.connectors.google_utils.resources import (
    AdminService,
    GoogleService,
    GroupsSettingsService,
    get_google_service,
)
from onyx.connectors.google_utils.shared_constants import USER_FIELDS
from onyx.db.enums import SyncEntityKind
from onyx.db.models import ConnectorCredentialPair
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import BoundedParallelRunner

logger = setup_logger()

# The most users the Admin SDK returns in one users.list page.
_MAX_USERS_PER_PAGE = 500
# Upper bound on the account's user addresses held for one sync. An address
# measures about 125 bytes in the set, so this holds it near 60 MB.
_MAX_ACCOUNT_USERS = 500_000
_OWNERS = frozenset({GroupRole.OWNER})
_OWNERS_AND_MANAGERS = frozenset({GroupRole.OWNER, GroupRole.MANAGER})
# Groups read at one time. A group costs about two Directory reads, and the
# Directory API allows 2,400 reads a minute by default.
_GROUP_SYNC_WORKERS = 8


class _SyncDeadlineExceeded(TimeoutError):
    """Listing one large group or account can outlast the timeout, which the
    sync task checks only between yielded groups."""


def _check_sync_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise _SyncDeadlineExceeded(
            f"Gmail group sync exceeded {PERMISSION_SYNC_TIMEOUT}s before it finished"
        )


class _ThreadClients(threading.local):
    admin: AdminService | None = None
    settings: GroupsSettingsService | None = None


class _GoogleClients:
    """One Admin SDK client and one Groups Settings client for each thread:
    googleapiclient clients are not thread safe."""

    def __init__(self, connector: GmailConnector) -> None:
        self._connector = connector
        self._clients = _ThreadClients()

    def admin(self) -> AdminService:
        if self._clients.admin is None:
            self._clients.admin = get_google_service(
                GoogleService.ADMIN,
                self._connector.creds,
                self._connector.primary_admin_email,
            )
        return self._clients.admin

    def settings(self) -> GroupsSettingsService:
        if self._clients.settings is None:
            self._clients.settings = build_groups_settings_service(
                self._connector.creds, self._connector.primary_admin_email
            )
        # A missing scope is a setup error the admin must fix.
        if self._clients.settings is None:
            raise InsufficientPermissionsError(GROUPS_SETTINGS_SCOPE_MISSING_MESSAGE)
        return self._clients.settings


class _AccountUsers:
    """Every user of the Workspace account, listed once a sync and shared by
    all workers."""

    def __init__(
        self, clients: _GoogleClients, check_deadline: Callable[[], None]
    ) -> None:
        self._clients = clients
        self._check_deadline = check_deadline
        self._lock = threading.Lock()
        self._emails: frozenset[str] | None = None

    def get_emails(self) -> frozenset[str]:
        with self._lock:
            if self._emails is None:
                self._emails = self._list_emails()
            return self._emails

    def _list_emails(self) -> frozenset[str]:
        try:
            return self._read_emails()
        except HttpError as e:
            # Not the error of one group: a 404 here must not read as a
            # deleted group.
            raise RuntimeError("Could not list the users of the account") from e

    def _read_emails(self) -> frozenset[str]:
        user_emails: set[str] = set()
        for user in execute_paginated_retrieval(
            retrieval_function=self._clients.admin().users().list,  # ty: ignore[unresolved-attribute]
            list_key="users",
            customer=OWN_ACCOUNT,
            maxResults=_MAX_USERS_PER_PAGE,
            fields=USER_FIELDS,
        ):
            self._check_deadline()
            if user_email := user.get("primaryEmail"):
                user_emails.add(user_email.lower())
            if len(user_emails) > _MAX_ACCOUNT_USERS:
                raise RuntimeError(
                    f"The Workspace account has more than {_MAX_ACCOUNT_USERS} users"
                )
        return frozenset(user_emails)


def _read_view_setting(
    settings_service: GroupsSettingsService, group_email: str
) -> GroupViewSetting | None:
    """None when nobody reads the group's mail: the address stopped being a
    Collaborative Inbox group, or Google sent a view setting that
    GroupViewSetting lacks."""
    settings = read_group_settings(settings_service, group_email, GROUP_SETTINGS_FIELDS)
    if settings is None or not has_collaborative_inbox(settings):
        logger.warning(
            "%s is not a Collaborative Inbox group, so nobody reads its mail",
            group_email,
        )
        return None
    return _to_view_setting(group_email, settings.get(VIEW_SETTING_FIELD))


def _to_view_setting(
    group_email: str, view_setting: str | None
) -> GroupViewSetting | None:
    try:
        return GroupViewSetting(view_setting)
    except ValueError:
        logger.warning(
            "%s has the unknown view setting %r, so nobody reads its mail",
            group_email,
            view_setting,
        )
        return None


def _with_account_users(
    members: GroupMembers, account_users: _AccountUsers
) -> frozenset[str]:
    if not members.has_all_account_users:
        return members.user_emails
    return members.user_emails | account_users.get_emails()


def _get_member_reader_emails(
    admin_service: AdminService,
    group_email: str,
    account_users: _AccountUsers,
    check_deadline: Callable[[], None],
) -> frozenset[str]:
    direct_members = get_group_members(
        admin_service,
        group_email,
        include_nested_groups=False,
        check_deadline=check_deadline,
    )
    all_members = get_group_members(
        admin_service,
        group_email,
        include_nested_groups=True,
        check_deadline=check_deadline,
    )
    reader_emails = _with_account_users(direct_members, account_users)
    # Google does not deliver the group's mail to a nested member from outside
    # the account, so such a member does not read it here either.
    nested_only_emails = (
        _with_account_users(all_members, account_users) - direct_members.user_emails
    )
    if nested_only_emails:
        reader_emails |= nested_only_emails & account_users.get_emails()
    return reader_emails


def _get_reader_emails(
    view_setting: GroupViewSetting | None,
    admin_service: AdminService,
    group_email: str,
    account_users: _AccountUsers,
    check_deadline: Callable[[], None],
) -> frozenset[str]:
    match view_setting:
        case None:
            return frozenset()
        case GroupViewSetting.ALL_OWNERS_CAN_VIEW:
            # Members of a nested group that holds the role are left out.
            return _with_account_users(
                get_group_members(
                    admin_service,
                    group_email,
                    include_nested_groups=False,
                    roles=_OWNERS,
                    check_deadline=check_deadline,
                ),
                account_users,
            )
        case GroupViewSetting.ALL_MANAGERS_CAN_VIEW:
            return _with_account_users(
                get_group_members(
                    admin_service,
                    group_email,
                    include_nested_groups=False,
                    roles=_OWNERS_AND_MANAGERS,
                    check_deadline=check_deadline,
                ),
                account_users,
            )
        case GroupViewSetting.ALL_MEMBERS_CAN_VIEW:
            return _get_member_reader_emails(
                admin_service, group_email, account_users, check_deadline
            )
        # A group open to the web gets the readers of an account-wide one, not
        # public access in Onyx.
        case GroupViewSetting.ALL_IN_DOMAIN_CAN_VIEW | GroupViewSetting.ANYONE_CAN_VIEW:
            return account_users.get_emails()


def _sync_groups_in_parallel(
    group_emails: list[str],
    sync_group: Callable[[str], ExternalUserGroup | SyncEntityFailure],
    check_deadline: Callable[[], None],
) -> Iterator[ExternalUserGroup | SyncEntityFailure]:
    with BoundedParallelRunner[ExternalUserGroup | SyncEntityFailure](
        max_workers=_GROUP_SYNC_WORKERS
    ) as runner:
        for group_email in group_emails:
            check_deadline()
            yield from runner.submit(sync_group, group_email)
        yield from runner.drain()


def gmail_group_sync(
    tenant_id: str,  # noqa: ARG001
    cc_pair: ConnectorCredentialPair,
) -> Generator[ExternalUserGroup | SyncEntityFailure, None, None]:
    gmail_connector = GmailConnector(
        **build_connector_kwargs(
            cc_pair.connector.source, cc_pair.connector.connector_specific_config
        )
    )
    groups_to_index = gmail_connector.inbox_groups_to_index
    if groups_to_index == []:
        return

    gmail_connector.load_credentials(credential_json(cc_pair))
    if not needs_groups_settings_scope(gmail_connector.creds, groups_to_index):
        return

    clients = _GoogleClients(gmail_connector)
    check_deadline = partial(
        _check_sync_deadline, time.monotonic() + PERMISSION_SYNC_TIMEOUT
    )
    # Raised here to fail the sync: in a worker it would be one group's failure.
    settings_service = clients.settings()
    stored_view_settings: dict[str, str | None] | None = None
    group_emails = groups_to_index
    if group_emails is None:
        # Discovery read the view setting of the groups it found. Reading each
        # one again every sync would use up the Groups Settings quota on a
        # large account.
        stored_view_settings = discover_collaborative_inbox_groups(
            settings_service,
            clients.admin(),
            gmail_connector.primary_admin_email,
            check_deadline,
        ).view_setting_by_group
        group_emails = sorted(stored_view_settings)
    account_users = _AccountUsers(clients, check_deadline)

    def sync_group(group_email: str) -> ExternalUserGroup | SyncEntityFailure:
        try:
            view_setting = (
                _read_view_setting(clients.settings(), group_email)
                if stored_view_settings is None
                else _to_view_setting(group_email, stored_view_settings[group_email])
            )
            reader_emails = _get_reader_emails(
                view_setting,
                clients.admin(),
                group_email,
                account_users,
                check_deadline,
            )
        except (_SyncDeadlineExceeded, InsufficientPermissionsError):
            raise
        except HttpError as e:
            if e.resp.status != 404:
                logger.exception("Could not read the readers of %s", group_email)
                return SyncEntityFailure(
                    kind=SyncEntityKind.GROUP, id=group_email, message=str(e)
                )
            # A group can be deleted after it was discovered or validated.
            logger.warning(
                "%s is no longer a group, so nobody reads its mail", group_email
            )
            reader_emails = frozenset()
        except Exception as e:
            logger.exception("Could not read the readers of %s", group_email)
            return SyncEntityFailure(
                kind=SyncEntityKind.GROUP, id=group_email, message=str(e)
            )
        return ExternalUserGroup(id=group_email, user_emails=sorted(reader_emails))

    failed_group_count = 0
    for synced_group in _sync_groups_in_parallel(
        group_emails, sync_group, check_deadline
    ):
        yield synced_group
        if isinstance(synced_group, ExternalUserGroup):
            continue
        failed_group_count += 1
        if failed_group_count > MAX_FAILED_ENTITY_FRACTION * len(group_emails):
            raise RuntimeError("Too many groups failed during the Gmail group sync")
