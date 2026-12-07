import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from functools import cached_property
from typing import Any

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials
from googleapiclient.errors import HttpError

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheLock, CacheLockLostError
from onyx.connectors.gmail.models import DiscoveredGroups, GroupMembers, GroupRole
from onyx.connectors.google_utils.google_utils import (
    execute_paginated_retrieval,
    execute_single_retrieval,
)
from onyx.connectors.google_utils.resources import (
    AdminService,
    GoogleService,
    GroupsSettingsService,
    get_google_service,
    get_impersonated_creds,
)
from onyx.connectors.google_utils.shared_constants import MISSING_SCOPES_ERROR_STR
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.utils.logger import setup_logger

logger = setup_logger()

GROUPS_SETTINGS_SCOPE = "https://www.googleapis.com/auth/apps.groups.settings"
GROUPS_SETTINGS_SCOPE_MISSING_MESSAGE = (
    "Collaborative Inbox groups need a service account whose domain-wide "
    f"delegation grants the scope {GROUPS_SETTINGS_SCOPE}."
)

COLLABORATIVE_INBOX_FIELD = "enableCollaborativeInbox"
# The Admin SDK alias for the calling admin's Workspace account. Unlike a domain
# filter it covers every domain in the account.
OWN_ACCOUNT = "my_customer"
_GROUP_LIST_FIELDS = "nextPageToken, groups(email)"
_DELIVERY_MEMBER_FIELDS = "nextPageToken, members(id, email, type)"
_DELIVERY_SETTING_FIELD = "delivery_settings"
_EACH_EMAIL_DELIVERY = "ALL_MAIL"
# members.list does not return the delivery setting, so each member costs one
# read. This bounds the reads for one group: past it with no answer, the group
# counts as delivered.
_MAX_MEMBERS_READ_FOR_DELIVERY = 50
_MAX_UNDELIVERED_GROUPS_LOGGED = 20
# Upper bound on the group addresses held and stored for one account. An address
# measures about 125 bytes, so this holds the list near 12 MB.
_MAX_DISCOVERED_GROUPS = 100_000
_DISCOVERED_GROUPS_KV_KEY_PREFIX = "gmail_collaborative_inbox_groups:"
# Discovery reads the settings of every group of the account, and Google allows
# 100,000 settings reads a day by default.
_DISCOVERED_GROUPS_MAX_AGE = timedelta(days=1)
_DISCOVERY_LOCK_PREFIX = "gmail_collaborative_inbox_discovery:"
# Renewed for each group that discovery reads, so a dead run frees the lock.
# Long enough for the reads of one group when Google slows them down.
_DISCOVERY_LOCK_LEASE_SECONDS = 15 * 60
_DISCOVERY_LOCK_WAIT_SECONDS = 5
_GROUP_MEMBER_FIELDS = "nextPageToken, members(email, role, type)"
_USER_MEMBER_TYPE = "USER"
# Every user of the Workspace account, as one member.
_ACCOUNT_MEMBER_TYPE = "CUSTOMER"
# Upper bound on the member addresses held for one group. An address measures
# about 125 bytes in the set, so this holds it near 60 MB.
_MAX_GROUP_MEMBERS = 500_000
# A List-ID value is an optional phrase, then the id in angle brackets.
_LIST_ID_RE = re.compile(r"<([^<>\s]+)>\s*$")


def build_groups_settings_service(
    creds: ServiceAccountCredentials | OAuthCredentials, primary_admin_email: str
) -> GroupsSettingsService | None:
    """A Groups Settings client that acts as the primary admin. None when the
    credential cannot get the Groups settings scope."""
    # Onyx's OAuth consent does not request this scope.
    if not isinstance(creds, ServiceAccountCredentials):
        return None

    # Requested alone: Google rejects a whole token request when domain-wide
    # delegation lacks one of its scopes.
    settings_creds = creds.with_scopes([GROUPS_SETTINGS_SCOPE])
    try:
        get_impersonated_creds(settings_creds, primary_admin_email).refresh(Request())
    except RefreshError as e:
        if MISSING_SCOPES_ERROR_STR not in str(e):
            raise
        return None

    return get_google_service(
        GoogleService.GROUPS_SETTINGS, settings_creds, primary_admin_email
    )


def read_group_settings(
    settings_service: GroupsSettingsService, group_email: str, fields: str
) -> dict[str, str] | None:
    """The `fields` of the group's settings. None when the address is not a
    group."""
    try:
        return next(
            execute_single_retrieval(
                retrieval_function=settings_service.groups().get,  # ty: ignore[unresolved-attribute]
                groupUniqueId=group_email,
                fields=fields,
            )
        )
    except HttpError as e:
        # A 403 is not an answer. Read as "not a group", it would empty the
        # slim listing, and pruning would delete the group's documents.
        if e.resp.status not in (400, 404):
            raise
        logger.warning("%s is not a group: %s", group_email, e)
        return None


def has_collaborative_inbox(settings: dict[str, str]) -> bool:
    # The Groups Settings API returns booleans as strings.
    return settings.get(COLLABORATIVE_INBOX_FIELD) == "true"


def is_collaborative_inbox(
    settings_service: GroupsSettingsService, group_email: str
) -> bool:
    settings = read_group_settings(
        settings_service, group_email, COLLABORATIVE_INBOX_FIELD
    )
    return settings is not None and has_collaborative_inbox(settings)


def needs_groups_settings_scope(
    creds: ServiceAccountCredentials | OAuthCredentials,
    group_emails_to_index: list[str] | None,
) -> bool:
    """Whether indexing these groups needs the Groups settings scope. None
    stands for every Collaborative Inbox group of the account."""
    if group_emails_to_index is None:
        # An OAuth credential cannot get the scope, so it indexes no group mail.
        return isinstance(creds, ServiceAccountCredentials)
    return bool(group_emails_to_index)


def discover_collaborative_inbox_groups(
    settings_service: GroupsSettingsService,
    admin_service: AdminService,
    primary_admin_email: str,
    check_deadline: Callable[[], None] | None = None,
) -> DiscoveredGroups:
    """Every Collaborative Inbox group of the Workspace account, cached in the
    key-value store. `check_deadline` runs for each group and raises to stop a
    long read."""
    kv_key = _DISCOVERED_GROUPS_KV_KEY_PREFIX + primary_admin_email.lower()
    stored = _load_discovered_groups(kv_key)
    if stored is not None and _is_fresh(stored):
        return stored

    # One run reads the settings of every group. A run that finds it busy uses
    # the last answer, or waits for the first one.
    lock = get_cache_backend().lock(
        _DISCOVERY_LOCK_PREFIX + kv_key, timeout=_DISCOVERY_LOCK_LEASE_SECONDS
    )
    while not lock.acquire(
        blocking=True, blocking_timeout=_DISCOVERY_LOCK_WAIT_SECONDS
    ):
        if stored is not None:
            return stored
        if check_deadline is not None:
            check_deadline()
    try:
        stored = _load_discovered_groups(kv_key)
        if stored is not None and _is_fresh(stored):
            return stored
        discovered = _read_collaborative_inbox_groups(
            settings_service, admin_service, primary_admin_email, lock, check_deadline
        )
        get_kv_store().store(kv_key, discovered.model_dump(mode="json"))
        return discovered
    finally:
        if lock.owned():
            lock.release()


def _load_discovered_groups(kv_key: str) -> DiscoveredGroups | None:
    try:
        return DiscoveredGroups.model_validate(get_kv_store().load(kv_key))
    except KvKeyNotFoundError:
        return None


def _is_fresh(discovered: DiscoveredGroups) -> bool:
    age = datetime.now(timezone.utc) - discovered.discovered_at
    return age < _DISCOVERED_GROUPS_MAX_AGE


def _read_collaborative_inbox_groups(
    settings_service: GroupsSettingsService,
    admin_service: AdminService,
    primary_admin_email: str,
    lock: CacheLock,
    check_deadline: Callable[[], None] | None,
) -> DiscoveredGroups:
    mailbox_domain = _get_mailbox_domain(primary_admin_email)
    group_emails: list[str] = []
    group_emails_without_delivery: list[str] = []
    for group in execute_paginated_retrieval(
        retrieval_function=admin_service.groups().list,  # ty: ignore[unresolved-attribute]
        list_key="groups",
        customer=OWN_ACCOUNT,
        fields=_GROUP_LIST_FIELDS,
    ):
        if check_deadline is not None:
            check_deadline()
        _renew_discovery_lock(lock)
        group_email = group["email"].lower()
        if not is_collaborative_inbox(settings_service, group_email):
            continue
        group_emails.append(group_email)
        if len(group_emails) > _MAX_DISCOVERED_GROUPS:
            raise RuntimeError(
                f"The Workspace account of {primary_admin_email} has more than "
                f"{_MAX_DISCOVERED_GROUPS} Collaborative Inbox groups"
            )
        if not has_member_with_each_email_delivery(
            admin_service, group_email, mailbox_domain
        ):
            group_emails_without_delivery.append(group_email)

    logger.info(
        "Found %d Collaborative Inbox groups for %s",
        len(group_emails),
        primary_admin_email,
    )
    _warn_of_groups_without_delivery(group_emails_without_delivery)
    return DiscoveredGroups(
        group_emails=group_emails, discovered_at=datetime.now(timezone.utc)
    )


def _renew_discovery_lock(lock: CacheLock) -> None:
    """A lost lease lets a second run discover too. This run still finishes
    and stores its answer, or the reads it made are wasted."""
    if not lock.owned():
        return
    try:
        lock.extend(_DISCOVERY_LOCK_LEASE_SECONDS)
    except CacheLockLostError:
        logger.warning("Lost the group discovery lock, finishing without it")


def _get_mailbox_domain(primary_admin_email: str) -> str:
    """The domain whose mailboxes the connector reads."""
    return primary_admin_email.split("@")[-1].lower()


def _warn_of_groups_without_delivery(group_emails: list[str]) -> None:
    if not group_emails:
        return
    logger.warning(
        "%d Collaborative Inbox groups have no member that gets each message "
        "by email, so their mail is not indexed: %s",
        len(group_emails),
        ", ".join(group_emails[:_MAX_UNDELIVERED_GROUPS_LOGGED]),
    )


def has_member_with_each_email_delivery(
    admin_service: AdminService, group_email: str, mailbox_domain: str
) -> bool:
    """Whether a direct member in `mailbox_domain` gets each message by email,
    so a mailbox the connector reads holds a copy. A nested group counts by its
    own setting. True when the reads cannot decide or fail: the answer only
    feeds a warning."""
    try:
        return _has_member_with_each_email_delivery(
            admin_service, group_email, mailbox_domain
        )
    except HttpError as e:
        logger.warning("Could not read who gets the mail of %s: %s", group_email, e)
        return True


def _has_member_with_each_email_delivery(
    admin_service: AdminService, group_email: str, mailbox_domain: str
) -> bool:
    members_read = 0
    for member in execute_paginated_retrieval(
        retrieval_function=admin_service.members().list,  # ty: ignore[unresolved-attribute]
        list_key="members",
        groupKey=group_email,
        fields=_DELIVERY_MEMBER_FIELDS,
    ):
        member_type = member.get("type")
        # The directory gives every user of the account as one member with no
        # delivery setting to read.
        if member_type == _ACCOUNT_MEMBER_TYPE:
            return True
        member_email = member.get("email", "").lower()
        if member_type == _USER_MEMBER_TYPE and not member_email.endswith(
            f"@{mailbox_domain}"
        ):
            continue
        if members_read == _MAX_MEMBERS_READ_FOR_DELIVERY:
            return True
        members_read += 1
        membership = next(
            execute_single_retrieval(
                retrieval_function=admin_service.members().get,  # ty: ignore[unresolved-attribute]
                groupKey=group_email,
                memberKey=member["id"],
                fields=_DELIVERY_SETTING_FIELD,
            )
        )
        if membership.get(_DELIVERY_SETTING_FIELD) == _EACH_EMAIL_DELIVERY:
            return True
    return False


def get_group_members(
    admin_service: AdminService,
    group_email: str,
    include_nested_groups: bool,
    roles: frozenset[GroupRole] | None = None,
    check_deadline: Callable[[], None] | None = None,
) -> GroupMembers:
    """The users in the group, and those of its nested groups when asked. With
    `roles`, only the members that hold one of them. `check_deadline` runs for
    each member and raises to stop a listing that takes too long."""
    list_kwargs: dict[str, Any] = {}
    if roles is not None:
        list_kwargs["roles"] = ",".join(sorted(role.value for role in roles))

    user_emails: set[str] = set()
    has_all_account_users = False
    for member in execute_paginated_retrieval(
        retrieval_function=admin_service.members().list,  # ty: ignore[unresolved-attribute]
        list_key="members",
        groupKey=group_email,
        includeDerivedMembership=include_nested_groups,
        fields=_GROUP_MEMBER_FIELDS,
        **list_kwargs,
    ):
        if check_deadline is not None:
            check_deadline()
        if roles is not None and member.get("role") not in roles:
            continue
        member_email = member.get("email")
        if member.get("type") == _ACCOUNT_MEMBER_TYPE:
            has_all_account_users = True
        elif member.get("type") == _USER_MEMBER_TYPE and member_email:
            user_emails.add(member_email.lower())
            if len(user_emails) > _MAX_GROUP_MEMBERS:
                raise RuntimeError(
                    f"{group_email} has more than {_MAX_GROUP_MEMBERS} members"
                )
    return GroupMembers(
        user_emails=frozenset(user_emails),
        has_all_account_users=has_all_account_users,
    )


def _header_values(message: dict[str, Any], name: str) -> list[str]:
    return [
        header.get("value", "")
        for header in message.get("payload", {}).get("headers", [])
        if header.get("name", "").lower() == name
    ]


def get_rfc_message_id(message: dict[str, Any]) -> str | None:
    """The Message-ID header without its angle brackets. Unlike the Gmail
    message id, it is the same in every mailbox's copy."""
    for value in _header_values(message, "message-id"):
        if rfc_message_id := value.strip().strip("<>"):
            return rfc_message_id
    return None


def get_delivering_group(
    message: dict[str, Any], group_emails: frozenset[str]
) -> str | None:
    """Which of the lowercase `group_emails` delivered this copy. Google Groups
    puts the group's address in X-BeenThere and its dotted form in List-ID. The
    dotted form alone is ambiguous: a.b@example.com and a@b.example.com share it."""
    list_ids = {
        match.group(1).lower()
        for value in _header_values(message, "list-id")
        if (match := _LIST_ID_RE.search(value))
    }
    for value in _header_values(message, "x-beenthere"):
        # Google can add a parameter after the address: `group@x.com; h="..."`.
        group_email = value.partition(";")[0].strip().lower()
        if group_email in group_emails and group_email.replace("@", ".") in list_ids:
            return group_email
    return None


class CollaborativeInboxLookup:
    """Tells which of the connector's Collaborative Inbox groups delivered a
    mailbox's copy of a message. It reads each group's settings and members
    once and keeps them for the run."""

    def __init__(
        self,
        creds: ServiceAccountCredentials | OAuthCredentials,
        primary_admin_email: str,
        listed_group_emails: list[str] | None,
    ) -> None:
        """`listed_group_emails` None: every Collaborative Inbox group of the
        account, as discovery finds them."""
        self._creds = creds
        self._primary_admin_email = primary_admin_email
        self._listed_group_emails = (
            None
            if listed_group_emails is None
            else frozenset(email.lower() for email in listed_group_emails)
        )
        # None when the address is not a Collaborative Inbox group, when the
        # credential cannot read group settings, or when the group was deleted.
        self._members_by_group: dict[str, GroupMembers | None] = {}

    @cached_property
    def _settings_service(self) -> GroupsSettingsService | None:
        return build_groups_settings_service(self._creds, self._primary_admin_email)

    @cached_property
    def _admin_service(self) -> AdminService:
        return get_google_service(
            GoogleService.ADMIN, self._creds, self._primary_admin_email
        )

    @cached_property
    def group_emails(self) -> frozenset[str]:
        if self._listed_group_emails is not None:
            return self._listed_group_emails
        if self._settings_service is None:
            return frozenset()
        return frozenset(
            discover_collaborative_inbox_groups(
                self._settings_service, self._admin_service, self._primary_admin_email
            ).group_emails
        )

    def has_settings_access(self) -> bool:
        return self._settings_service is not None

    def warn_of_listed_groups_without_delivery(self) -> None:
        # Discovery warns of the groups it finds.
        if self._listed_group_emails is None:
            return
        mailbox_domain = _get_mailbox_domain(self._primary_admin_email)
        _warn_of_groups_without_delivery(
            [
                group_email
                for group_email in sorted(self._listed_group_emails)
                if not has_member_with_each_email_delivery(
                    self._admin_service, group_email, mailbox_domain
                )
            ]
        )

    def get_group(self, message: dict[str, Any], mailbox_email: str) -> str | None:
        """The Collaborative Inbox group that delivered this copy of the
        message, when the mailbox belongs to the group. Any sender can set the
        headers, so they alone do not make a copy group mail."""
        if not self.group_emails:
            return None
        group_email = get_delivering_group(message, self.group_emails)
        if group_email is None:
            return None
        return group_email if self._is_member(group_email, mailbox_email) else None

    def get_groups_of_member(self, mailbox_email: str) -> list[str]:
        return [
            group_email
            for group_email in sorted(self.group_emails)
            if self._is_member(group_email, mailbox_email)
        ]

    def get_groups_without_collaborative_inbox(self) -> list[str]:
        return [
            group_email
            for group_email in sorted(self.group_emails)
            if self._get_members(group_email) is None
        ]

    def _is_member(self, group_email: str, mailbox_email: str) -> bool:
        members = self._get_members(group_email)
        if members is None:
            return False
        # The connector reads only the mailboxes of the account's own users.
        return (
            members.has_all_account_users
            or mailbox_email.lower() in members.user_emails
        )

    def _get_members(self, group_email: str) -> GroupMembers | None:
        if group_email not in self._members_by_group:
            self._members_by_group[group_email] = self._read_members(group_email)
        return self._members_by_group[group_email]

    def _read_members(self, group_email: str) -> GroupMembers | None:
        if self._settings_service is None:
            return None
        # Discovery already read the setting of the groups it found.
        if self._listed_group_emails is not None and not is_collaborative_inbox(
            self._settings_service, group_email
        ):
            return None
        try:
            return get_group_members(
                self._admin_service, group_email, include_nested_groups=True
            )
        except HttpError as e:
            # A group can be deleted after it was discovered or validated.
            if e.resp.status != 404:
                raise
            logger.warning("%s is no longer a group: %s", group_email, e)
            return None
