"""The domain's users and group members from Active Directory, each read once
per sync. Principals are SIDs in upper case."""

from collections import deque
from collections.abc import Callable, Iterator, Sequence
from typing import TypeVar

from ee.onyx.external_permissions.microsoft_utils.principal_sets import (
    PrincipalDirectory,
)
from ee.onyx.external_permissions.microsoft_utils.sync_deadline import (
    check_deadline,
)
from onyx.connectors.smb.models import (
    DirectoryGroup,
    DirectoryInfo,
    DirectoryUser,
    EmailAttribute,
)
from onyx.connectors.smb.sid import domain_sid_of, normalize_sid, rid_of
from onyx.connectors.smb.source_operations import MAX_LDAP_PAGES, SmbSourceOperations
from onyx.utils.logger import setup_logger

logger = setup_logger()

T = TypeVar("T")

_EVERYONE_GROUP_PREFIX = "ad_domain_everyone"
SYNC_NAME = "Windows file share permission sync"
# Keeps each member search filter short. A group with more nested groups
# is searched in more than one filter.
MAX_MEMBER_FILTER_TERMS = 200


def user_email(user: DirectoryUser, attribute: EmailAttribute) -> str | None:
    """The address Onyx knows the user by. None for a disabled account, which
    cannot sign in to read anything, and for a user without the attribute."""
    if not user.enabled:
        return None
    mail: str = (user.mail or "").strip()
    principal_name: str = (user.user_principal_name or "").strip()
    address: str = (
        principal_name
        if attribute is EmailAttribute.USER_PRINCIPAL_NAME
        # A mail of only spaces counts as none.
        else mail or principal_name
    )
    return address.lower() or None


class ActiveDirectory(PrincipalDirectory):
    """``deadline`` is a ``time.monotonic()`` value. Each directory page
    checks it first, so a long listing stops at the sync's timeout."""

    def __init__(
        self,
        ops: SmbSourceOperations,
        email_attribute: EmailAttribute,
        deadline: float | None = None,
    ) -> None:
        self._ops = ops
        self._email_attribute = email_attribute
        self._deadline = deadline
        self._info: DirectoryInfo | None = None
        self._users: dict[str, DirectoryUser] | None = None
        self._groups: dict[str, DirectoryGroup | None] = {}
        self._members: dict[str, frozenset[str]] = {}
        self._member_groups: dict[str, list[DirectoryGroup]] = {}

    def info(self) -> DirectoryInfo:
        if self._info is None:
            self._info = self._ops.get_directory_info()
        return self._info

    def domain_sid(self) -> str:
        return normalize_sid(self.info().domain_sid)

    def everyone_group_id(self) -> str:
        """The synced group of every user of the domain. It stands for
        Everyone, Authenticated Users and Domain Users. Scoped to the domain,
        since connectors of other domains have their own."""
        return f"{_EVERYONE_GROUP_PREFIX}:{self.domain_sid()}"

    def _paged(
        self,
        fetch: Callable[[bytes | None], tuple[list[T], bytes | None]],
        listing: str,
    ) -> Iterator[T]:
        cookie: bytes | None = None
        for _ in range(MAX_LDAP_PAGES):
            check_deadline(self._deadline, SYNC_NAME)
            items, cookie = fetch(cookie)
            yield from items
            if cookie is None:
                return
        raise RuntimeError(f"{listing} passed {MAX_LDAP_PAGES} pages")

    def _all(self) -> dict[str, DirectoryUser]:
        if self._users is None:
            base_dn: str = self.info().base_dn

            def fetch(cookie: bytes | None) -> tuple[list[DirectoryUser], bytes | None]:
                page = self._ops.list_directory_users(base_dn=base_dn, cookie=cookie)
                return page.users, page.cookie

            self._users = {
                normalize_sid(user.sid): user
                for user in self._paged(fetch, "The domain's user listing")
            }
        return self._users

    def is_user(self, sid: str) -> bool:
        """True also for a disabled user or one with no address: the SID is
        known, and it resolves to nobody."""
        return normalize_sid(sid) in self._all()

    def all_users(self) -> frozenset[str]:
        return frozenset(
            sid for sid, user in self._all().items() if self._email(user) is not None
        )

    def _email(self, user: DirectoryUser) -> str | None:
        return user_email(user, self._email_attribute)

    def user_email(self, user_id: str) -> str | None:
        user: DirectoryUser | None = self._all().get(normalize_sid(user_id))
        return self._email(user) if user is not None else None

    def _remember(self, group: DirectoryGroup) -> None:
        self._groups.setdefault(normalize_sid(group.sid), group)

    def groups(
        self, member_of: DirectoryGroup | None = None
    ) -> Iterator[DirectoryGroup]:
        """The domain's security groups, or the security groups that are
        direct members of ``member_of``. Each is kept, so ``group`` does not
        read it again."""
        base_dn: str = self.info().base_dn

        def fetch(cookie: bytes | None) -> tuple[list[DirectoryGroup], bytes | None]:
            page = self._ops.list_directory_groups(
                base_dn=base_dn, cookie=cookie, member_of=member_of
            )
            return page.groups, page.cookie

        for group in self._paged(fetch, "The domain's group listing"):
            self._remember(group)
            yield group

    def _direct_member_groups(self, group: DirectoryGroup) -> list[DirectoryGroup]:
        key: str = normalize_sid(group.sid)
        if key not in self._member_groups:
            self._member_groups[key] = list(self.groups(member_of=group))
        return self._member_groups[key]

    def _security_closure(self, group: DirectoryGroup) -> list[DirectoryGroup]:
        """The group and the groups nested in it through security groups
        only. An access token holds only security groups, so a path through
        a distribution group grants nothing."""
        found: dict[str, DirectoryGroup] = {normalize_sid(group.sid): group}
        pending: deque[DirectoryGroup] = deque([group])
        while pending:
            for member_group in self._direct_member_groups(pending.popleft()):
                key: str = normalize_sid(member_group.sid)
                if key not in found:
                    found[key] = member_group
                    pending.append(member_group)
        return list(found.values())

    def group(self, sid: str) -> DirectoryGroup | None:
        """The domain group with this SID. None for a SID the domain does not
        know as a group: a local group of the file server, a group of another
        domain, or a deleted group."""
        key: str = normalize_sid(sid)
        if key not in self._groups:
            self._groups[key] = self._ops.find_directory_group(
                base_dn=self.info().base_dn, sid=key
            )
        return self._groups[key]

    def _member_sids(
        self, group_dns: Sequence[str], primary_group_rids: Sequence[int]
    ) -> Iterator[str]:
        base_dn: str = self.info().base_dn

        def fetch(cookie: bytes | None) -> tuple[list[str], bytes | None]:
            page = self._ops.list_group_member_sids(
                base_dn=base_dn,
                group_dns=group_dns,
                primary_group_rids=primary_group_rids,
                cookie=cookie,
            )
            return page.sids, page.cookie

        return self._paged(fetch, "A group member listing")

    def _read_members(self, group: DirectoryGroup) -> frozenset[str]:
        """The users that are direct members of the group or of a security
        group nested in it. ``memberOf`` does not hold a user's primary
        group, so those users are matched by the groups' RIDs. Without them,
        a deny on a group that holds Domain Users would leave out most of
        the domain."""
        domain: str = self.domain_sid()
        closure: list[DirectoryGroup] = self._security_closure(group)
        group_dns: list[str] = sorted(
            member_group.distinguished_name for member_group in closure
        )
        rids: list[int] = sorted(
            {
                rid_of(member_group.sid)
                for member_group in closure
                if domain_sid_of(normalize_sid(member_group.sid)) == domain
            }
        )
        terms: list[str | int] = [*group_dns, *rids]
        sids: set[str] = set()
        for start in range(0, len(terms), MAX_MEMBER_FILTER_TERMS):
            chunk: list[str | int] = terms[start : start + MAX_MEMBER_FILTER_TERMS]
            sids.update(
                normalize_sid(sid)
                for sid in self._member_sids(
                    [term for term in chunk if isinstance(term, str)],
                    [term for term in chunk if isinstance(term, int)],
                )
            )
        return frozenset(sids)

    def group_members(self, group_id: str) -> frozenset[str]:
        key: str = normalize_sid(group_id)
        if key in self._members:
            return self._members[key]
        group: DirectoryGroup | None = self.group(key)
        if group is None:
            # An access list can still name a deleted group, which holds nobody.
            logger.info("Active Directory has no group %s", key)
            members: frozenset[str] = frozenset()
        else:
            members = self._read_members(group)
        self._members[key] = members
        return members
