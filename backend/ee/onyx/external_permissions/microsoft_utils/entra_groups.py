"""Entra ID group expansion for the Microsoft permission-sync paths.

Lives outside the SharePoint module because any Microsoft source that mirrors
permissions names Entra groups and needs the same two things from Graph:
expand one group into its members and nested groups. SharePoint is the caller today.

The external group id is the Entra group id. Display names change and are not
unique, and OneDrive and Azure Data Lake store the same id, so one Entra group
has one id across the Microsoft sources. Onyx prefixes it with the source when
it stores the group.

This module knows nothing about SharePoint principal types or any other
source-specific shape. Callers adapt :class:`ResolvedEntraGroup` into their own
models where they need extra fields. Graph is reached only through the
caller's :class:`EntraGroupReader`.
"""

from pydantic import BaseModel

from onyx.connectors.microsoft_utils.models import (
    EntraMember,
    EntraMemberKind,
)
from onyx.connectors.microsoft_utils.sharepoint_principals import resolve_group_id
from onyx.connectors.microsoft_utils.sharepoint_rest import (
    EntraGroupReader,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

MICROSOFT_DOMAIN = ".onmicrosoft"
# The emails and nested groups that one run keeps in memory. A group past the
# limit is read again for each site.
MAX_KEPT_ENTRA_MEMBERS = 500_000


class ResolvedEntraGroup(BaseModel):
    """An Entra group as a caller needs it. The id is also its external group id."""

    model_config = {"frozen": True}

    id: str


class EntraGroupExpansions:
    """The Entra groups that one group sync run has expanded, by group id, so
    that a group on many sites is read once. Make a new one for each run. Only
    a complete read is kept: a failed read raises, and the next site tries again."""

    def __init__(self) -> None:
        self._kept: dict[str, tuple[set[ResolvedEntraGroup], set[str]]] = {}
        self._kept_members = 0

    def get(self, group_id: str) -> tuple[set[ResolvedEntraGroup], set[str]] | None:
        kept = self._kept.get(group_id)
        return (set(kept[0]), set(kept[1])) if kept is not None else None

    def keep(
        self, group_id: str, groups: set[ResolvedEntraGroup], user_emails: set[str]
    ) -> None:
        members = len(groups) + len(user_emails)
        if self._kept_members + members > MAX_KEPT_ENTRA_MEMBERS:
            return
        self._kept_members += members
        self._kept[group_id] = (set(groups), set(user_emails))


def normalize_email(email: str) -> str:
    return email.replace(MICROSOFT_DOMAIN, "")


def resolve_entra_group_id(reader: EntraGroupReader, identifier: str) -> str | None:
    """The external group id for a group known only by an identifier, or None
    when Entra has no such group. A grant to an unresolved group matches no one."""
    return resolve_group_id(reader, identifier)


def expand_entra_group(
    reader: EntraGroupReader,
    identifier: str,
    expansions: EntraGroupExpansions | None = None,
) -> tuple[set[ResolvedEntraGroup], set[str]]:
    """Return one group's nested groups and its direct member emails."""
    group_id = resolve_group_id(reader, identifier)
    if not group_id:
        logger.error("Failed to get Entra group id for %s", identifier)
        return set(), set()
    if expansions is not None and (kept := expansions.get(group_id)) is not None:
        return kept
    groups: set[ResolvedEntraGroup] = set()
    user_emails: set[str] = set()

    for member in reader.list_entra_group_members(group_id=group_id):
        if member.kind == EntraMemberKind.USER:
            _add_user_email(member, user_emails)
        elif member.kind == EntraMemberKind.GROUP:
            groups.add(ResolvedEntraGroup(id=member.id))
            logger.info("Added group: %s", member.id)
        else:
            logger.warning("Could not identify member type for: %s", member)

    if expansions is not None:
        expansions.keep(group_id, groups, user_emails)
    return groups, user_emails


def expand_entra_group_owners(reader: EntraGroupReader, group_id: str) -> set[str]:
    """The emails of a Microsoft 365 group's owners. Owners are users or
    service principals, never groups, so there is nothing nested to expand."""
    user_emails: set[str] = set()
    for owner in reader.list_entra_group_owners(group_id=group_id):
        if owner.kind == EntraMemberKind.USER:
            _add_user_email(owner, user_emails)
    return user_emails


def _add_user_email(member: EntraMember, user_emails: set[str]) -> None:
    email = member.user_principal_name or member.mail
    if email:
        user_emails.add(normalize_email(email))
    logger.info("Added user: %s", email)


def list_nested_entra_groups(
    reader: EntraGroupReader, identifier: str
) -> set[ResolvedEntraGroup]:
    """One group's direct member groups, without its users."""
    group_id = resolve_group_id(reader, identifier)
    if not group_id:
        logger.error("Failed to get Entra group id for %s", identifier)
        return set()
    return {
        ResolvedEntraGroup(id=group.id)
        for group in reader.list_nested_entra_groups(group_id=group_id)
    }
