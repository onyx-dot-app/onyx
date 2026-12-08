"""Entra ID group expansion for the Microsoft permission-sync paths.

Lives outside the SharePoint module because any Microsoft source that mirrors
permissions names Entra groups and needs the same two things from Graph:
expand one group into its members and nested groups, and enumerate a tenant's
groups outright. SharePoint is the caller today.

The external group name is ``{displayName}_{groupId}``, built only through
:func:`entra_group_name`. Onyx prefixes it with the source when it stores the
group, so the shape here only has to be stable within a source.

This module knows nothing about SharePoint principal types or any other
source-specific shape. Callers adapt :class:`ResolvedEntraGroup` into their own
models where they need extra fields. Graph is reached only through the
caller's :class:`EntraGroupReader`.
"""

from collections.abc import Generator

from pydantic import BaseModel

from ee.onyx.db.external_perm import ExternalUserGroup
from onyx.connectors.microsoft_utils.entra import iter_entra_items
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

# Tenant-wide enumeration walks every group and every member. Past this many
# groups the run is not worth the memory or the Graph budget, so it stops and
# leaves the rest to be resolved from the source's own references.
ENTRA_GROUP_ENUMERATION_THRESHOLD = 100_000
ENTRA_GROUP_MEMBER_THRESHOLD = 1_000_000


class ResolvedEntraGroup(BaseModel):
    """An Entra group as a caller needs it: the id and its external group name."""

    model_config = {"frozen": True}

    id: str
    name: str


def normalize_email(email: str) -> str:
    return email.replace(MICROSOFT_DOMAIN, "")


def entra_group_name(display_name: str, group_id: str | None) -> str:
    """The external group name for an Entra group.

    Display names are not unique in Entra, so the id is part of the name. A
    failed id lookup yields the literal ``None`` suffix. Persisted ACLs already
    carry that name, so it must keep matching.
    """
    return f"{display_name}_{group_id}"


def resolve_entra_group_name(
    reader: EntraGroupReader, identifier: str, display_name: str
) -> str:
    """The external group name for a group known only by an identifier."""
    return entra_group_name(display_name, resolve_group_id(reader, identifier))


def expand_entra_group(
    reader: EntraGroupReader, identifier: str
) -> tuple[set[ResolvedEntraGroup], set[str]]:
    """Return one group's nested groups and its direct member emails."""
    group_id = resolve_group_id(reader, identifier)
    if not group_id:
        logger.error("Failed to get Entra group id for %s", identifier)
        return set(), set()
    groups: set[ResolvedEntraGroup] = set()
    user_emails: set[str] = set()

    for member in reader.list_entra_group_members(group_id=group_id):
        if member.kind == EntraMemberKind.USER:
            _add_user_email(member, user_emails)
        elif member.kind == EntraMemberKind.GROUP:
            if not member.display_name:
                logger.error("No display name for group: %s", member.id)
                continue
            name = resolve_entra_group_name(reader, member.id, member.display_name)
            groups.add(ResolvedEntraGroup(id=member.id, name=name))
            logger.info("Added group: %s", name)
        else:
            logger.warning("Could not identify member type for: %s", member)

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
        ResolvedEntraGroup(
            id=group.id,
            name=resolve_entra_group_name(reader, group.id, group.display_name),
        )
        for group in reader.list_nested_entra_groups(group_id=group_id)
        if group.display_name
    }


def enumerate_entra_groups(
    reader: EntraGroupReader,
    already_resolved: set[str],
    threshold: int = ENTRA_GROUP_ENUMERATION_THRESHOLD,
) -> Generator[ExternalUserGroup, None, None]:
    """Yield every Entra group in the tenant as an ExternalUserGroup.

    Skips groups whose name is already in ``already_resolved``. Stops once
    ``threshold`` groups have been seen.
    """
    total_groups = 0

    groups = iter_entra_items(
        lambda next_link: reader.list_entra_groups(next_link=next_link),
        "Entra group listing",
    )
    for group in groups:
        group_id = group.id
        display_name = group.display_name
        if not group_id or not display_name:
            continue

        total_groups += 1
        if total_groups > threshold:
            logger.warning(
                "Entra group enumeration exceeded %s groups, stopping to avoid excessive memory and API usage. Remaining groups will be resolved from source references only.",
                threshold,
            )
            return

        name = entra_group_name(display_name, group_id)
        if name in already_resolved:
            continue

        member_emails: list[str] = []
        members = iter_entra_items(
            lambda next_link, group_id=group_id: reader.list_entra_group_member_page(
                group_id=group_id, next_link=next_link
            ),
            f"Entra group `{group_id}` members",
        )
        for member in members:
            email = member.user_principal_name or member.mail
            if email:
                member_emails.append(normalize_email(email))
            if len(member_emails) > ENTRA_GROUP_MEMBER_THRESHOLD:
                raise RuntimeError(
                    f"Entra group `{group_id}` exceeds the member count limit."
                )

        yield ExternalUserGroup(id=name, user_emails=member_emails)

    logger.info("Enumerated %s Entra groups via paginated Graph API", total_groups)
