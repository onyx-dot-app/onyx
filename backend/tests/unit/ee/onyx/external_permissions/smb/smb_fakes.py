"""An Active Directory domain in memory, behind the gateway's operations."""

from collections.abc import Sequence
from unittest.mock import MagicMock, create_autospec

from onyx.connectors.smb.models import (
    DirectoryGroup,
    DirectoryGroupPage,
    DirectoryInfo,
    DirectorySidPage,
    DirectoryUser,
    DirectoryUserPage,
    EmailAttribute,
)
from onyx.connectors.smb.security_descriptor import Ace, AceKind, SecurityDescriptor
from onyx.connectors.smb.source_operations import SmbSourceOperations

DOMAIN_SID = "S-1-5-21-1-2-3"
BASE_DN = "DC=corp,DC=example,DC=com"

ALICE = f"{DOMAIN_SID}-1101"
BOB = f"{DOMAIN_SID}-1102"
CAROL = f"{DOMAIN_SID}-1103"
DISABLED_DAVE = f"{DOMAIN_SID}-1104"
SERVICE = f"{DOMAIN_SID}-1105"
ENGINEERING = f"{DOMAIN_SID}-2001"
RESTRICTED = f"{DOMAIN_SID}-2002"
# Holds Domain Users as a nested group, and no user directly.
STAFF = f"{DOMAIN_SID}-2003"
# A distribution group with Carol, nested in Project.
MAILING_LIST = f"{DOMAIN_SID}-2004"
# Holds Engineering and the mailing list.
PROJECT = f"{DOMAIN_SID}-2005"
DOMAIN_USERS = f"{DOMAIN_SID}-513"

USERS: list[DirectoryUser] = [
    DirectoryUser(
        sid=ALICE,
        mail="Alice@Example.com",
        user_principal_name="alice@corp",
        enabled=True,
    ),
    DirectoryUser(sid=BOB, mail="bob@example.com", enabled=True),
    DirectoryUser(sid=CAROL, mail="carol@example.com", enabled=True),
    DirectoryUser(sid=DISABLED_DAVE, mail="dave@example.com", enabled=False),
    # No mail: the user principal name is the fallback.
    DirectoryUser(
        sid=SERVICE, user_principal_name="svc@corp.example.com", enabled=True
    ),
]
# The direct user members of each group, as memberOf holds them. As in a
# real domain, primary group membership is not in memberOf.
GROUP_MEMBERS: dict[str, list[str]] = {
    ENGINEERING: [ALICE, BOB],
    RESTRICTED: [CAROL, DISABLED_DAVE],
    STAFF: [],
    DOMAIN_USERS: [],
    PROJECT: [],
    MAILING_LIST: [CAROL],
}
SECURITY_GROUPS: list[str] = [
    ENGINEERING,
    RESTRICTED,
    STAFF,
    DOMAIN_USERS,
    PROJECT,
]
# Every user has Domain Users as its primary group.
PRIMARY_GROUP_RID = 513
# The direct member groups of each group.
MEMBER_GROUPS: dict[str, list[str]] = {
    STAFF: [DOMAIN_USERS],
    PROJECT: [ENGINEERING, MAILING_LIST],
}


def group(sid: str) -> DirectoryGroup:
    return DirectoryGroup(sid=sid, distinguished_name=f"CN={sid},{BASE_DN}", name=sid)


def _has_address(user: DirectoryUser, attribute: EmailAttribute) -> bool:
    if attribute is EmailAttribute.USER_PRINCIPAL_NAME:
        return user.user_principal_name is not None
    return user.mail is not None or user.user_principal_name is not None


def directory_ops(users: list[DirectoryUser] | None = None) -> MagicMock:
    """A gateway that serves the users in pages of at most two and the groups
    in one page."""
    served: list[DirectoryUser] = USERS if users is None else users
    ops = create_autospec(SmbSourceOperations, instance=True)
    # A share that gives Read to Everyone, as Windows does for a new share.
    ops.read_share_security_descriptor.return_value = SecurityDescriptor(
        dacl_present=True, aces=[Ace(kind=AceKind.ALLOW, sid="S-1-1-0", mask=0x1200A9)]
    )
    ops.get_directory_info.return_value = DirectoryInfo(
        base_dn=BASE_DN, domain_sid=DOMAIN_SID
    )

    def list_users(
        *,
        base_dn: str,  # noqa: ARG001
        cookie: bytes | None = None,
        page_size: int = 2,
        enabled_only: bool = False,
        with_address: EmailAttribute | None = None,
    ) -> DirectoryUserPage:
        matching: list[DirectoryUser] = [
            user
            for user in served
            if (user.enabled or not enabled_only)
            and (with_address is None or _has_address(user, with_address))
        ]
        start: int = int(cookie or b"0")
        end: int = start + min(page_size, 2)
        return DirectoryUserPage(
            users=matching[start:end],
            cookie=str(end).encode() if end < len(matching) else None,
        )

    def list_groups(
        *,
        base_dn: str,  # noqa: ARG001
        cookie: bytes | None = None,  # noqa: ARG001
        page_size: int = 1000,  # noqa: ARG001
        member_of: DirectoryGroup | None = None,
    ) -> DirectoryGroupPage:
        sids: list[str] = (
            SECURITY_GROUPS
            if member_of is None
            else [
                sid
                for sid in MEMBER_GROUPS.get(member_of.sid, [])
                if sid in SECURITY_GROUPS
            ]
        )
        return DirectoryGroupPage(groups=[group(sid) for sid in sids], cookie=None)

    def list_members(
        *,
        base_dn: str,  # noqa: ARG001
        group_dns: Sequence[str] = (),
        primary_group_rids: Sequence[int] = (),
        cookie: bytes | None = None,  # noqa: ARG001
        page_size: int = 1000,  # noqa: ARG001
    ) -> DirectorySidPage:
        sids: list[str] = [
            user.sid
            for user in served
            if PRIMARY_GROUP_RID in primary_group_rids
            or any(
                group(sid).distinguished_name in group_dns
                for sid, members in GROUP_MEMBERS.items()
                if user.sid in members
            )
        ]
        return DirectorySidPage(sids=sids, cookie=None)

    ops.list_directory_users.side_effect = list_users
    ops.list_directory_groups.side_effect = list_groups
    ops.find_directory_group.side_effect = lambda *, base_dn, sid: (  # noqa: ARG005
        group(sid) if sid in SECURITY_GROUPS else None
    )
    ops.list_group_member_sids.side_effect = list_members
    return ops
