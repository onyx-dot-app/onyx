"""Whether a share's own permissions let in every user of the domain.

Windows gives a user a file over the network only when both the share
permissions and the file's NTFS permissions allow it. Permission sync reads
the NTFS permissions of each file, so its access is right only when the share
lets in every user: Everyone or Authenticated Users with Read (or another
principal, such as Domain Users, whose members are every user), and no deny
entry for a user.
"""

from pydantic import BaseModel

from ee.onyx.external_permissions.microsoft_utils.principal_sets import (
    EVERYONE_TERM,
    PrincipalKind,
    PrincipalSet,
)
from ee.onyx.external_permissions.smb.acl import (
    READ_MASK,
    UnresolvableDenyError,
    dacl_readers,
)
from ee.onyx.external_permissions.smb.directory import ActiveDirectory
from onyx.connectors.smb.models import DirectoryGroup
from onyx.connectors.smb.security_descriptor import AceKind, SecurityDescriptor
from onyx.connectors.smb.sid import domain_sid_of, normalize_sid
from onyx.connectors.smb.source_operations import SmbSourceOperations

_DOMAIN_USERS_RID = 513
_WELL_KNOWN_NAMES: dict[str, str] = {
    "S-1-1-0": "Everyone",
    "S-1-5-11": "Authenticated Users",
    "S-1-5-18": "SYSTEM",
    "S-1-5-32-544": "BUILTIN\\Administrators",
    "S-1-5-32-545": "BUILTIN\\Users",
    "S-1-5-32-546": "BUILTIN\\Guests",
}


class ShareAccess(BaseModel):
    admits_every_user: bool
    # The principals the share lets read, and those it denies, by name.
    allowed: list[str]
    denied: list[str]


def _name(sid: str, directory: ActiveDirectory) -> str:
    sid = normalize_sid(sid)
    if sid in _WELL_KNOWN_NAMES:
        return _WELL_KNOWN_NAMES[sid]
    if domain_sid_of(sid) != directory.domain_sid():
        return sid
    if sid == f"{directory.domain_sid()}-{_DOMAIN_USERS_RID}":
        return "Domain Users"
    if directory.is_user(sid):
        return directory.user_email(sid) or sid
    group: DirectoryGroup | None = directory.group(sid)
    return (group.name or sid) if group is not None else sid


def _covers_every_user(principals: PrincipalSet, directory: ActiveDirectory) -> bool:
    """Everyone and Authenticated Users cover each user. Other principals,
    such as Domain Users, cover each user only when their members do: an
    admin can take a user out of Domain Users."""
    if EVERYONE_TERM in principals:
        return True
    readers: set[str] = set()
    for term in principals:
        if not term.is_plain:
            return False
        if term.kind is PrincipalKind.USER:
            readers.add(term.principal_id)
        elif term.kind is PrincipalKind.GROUP:
            readers |= directory.group_members(term.principal_id)
        else:
            return False
    return bool(readers) and directory.all_users() <= readers


def share_access(
    descriptor: SecurityDescriptor, directory: ActiveDirectory
) -> ShareAccess:
    """Reads the share's access list with the rules of an NTFS one: the read
    rights and the deny order are the same."""
    try:
        admits_every_user: bool = _covers_every_user(
            dacl_readers(descriptor, directory).principals, directory
        )
    except UnresolvableDenyError:
        admits_every_user = False
    allowed: list[str] = []
    denied: list[str] = []
    for ace in descriptor.aces:
        if ace.inherit_only or not ace.mask & READ_MASK:
            continue
        names: list[str] = allowed if ace.kind is AceKind.ALLOW else denied
        name: str = _name(ace.sid, directory)
        if name not in names:
            names.append(name)
    if not descriptor.dacl_present:
        allowed = ["Everyone"]
    return ShareAccess(
        admits_every_user=admits_every_user, allowed=allowed, denied=denied
    )


def share_lets_in_every_user(
    ops: SmbSourceOperations,
    directory: ActiveDirectory,
    share_permissions_confirmed: bool,
) -> bool:
    """Whether permission sync may grant NTFS access on this share. Onyx reads
    the share permissions when the server shows them; otherwise the admin's
    confirmation decides."""
    descriptor: SecurityDescriptor | None = ops.read_share_security_descriptor()
    if descriptor is None:
        return share_permissions_confirmed
    return share_access(descriptor, directory).admits_every_user
