"""Access for Zendesk documents. The rules live in EE; CE indexes without
access. The helpers here decide what the connector must read."""

from collections.abc import Callable, Iterable, Mapping
from typing import Any, cast

from onyx.access.models import ExternalAccess
from onyx.connectors.exceptions import InsufficientPermissionsError
from onyx.connectors.zendesk.models import (
    ZendeskBrandMembers,
    ZendeskGroup,
    ZendeskOrganization,
    ZendeskUser,
)
from onyx.connectors.zendesk.source_operations import ZendeskSourceOperations
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation,
    global_version,
)

_EE_ACCESS_MODULE: str = "onyx.external_permissions.zendesk.access"
MAX_BRAND_MEMBERSHIPS: int = 500_000


def access_enabled() -> bool:
    return global_version.is_ee_version()


def get_article_access(
    subdomain: str, article: Mapping[str, Any], help_center_public: bool
) -> ExternalAccess | None:
    if not access_enabled():
        return None
    ee_article_access = cast(
        Callable[[str, Mapping[str, Any], bool], ExternalAccess],
        fetch_versioned_implementation(_EE_ACCESS_MODULE, "article_access"),
    )
    return ee_article_access(subdomain, article, help_center_public)


def get_ticket_access(
    subdomain: str,
    ticket: Mapping[str, Any],
    users: Mapping[int, ZendeskUser],
    groups: Mapping[int, ZendeskGroup],
    organizations: Mapping[int, ZendeskOrganization],
    brand_members: ZendeskBrandMembers,
    internal_note: bool,
) -> ExternalAccess | None:
    if not access_enabled():
        return None
    ee_ticket_access = cast(
        Callable[
            [
                str,
                Mapping[str, Any],
                Mapping[int, ZendeskUser],
                Mapping[int, ZendeskGroup],
                Mapping[int, ZendeskOrganization],
                ZendeskBrandMembers,
                bool,
            ],
            ExternalAccess,
        ],
        fetch_versioned_implementation(_EE_ACCESS_MODULE, "ticket_access"),
    )
    return ee_ticket_access(
        subdomain, ticket, users, groups, organizations, brand_members, internal_note
    )


def require_brand_memberships(brand_ids: Iterable[int], any_listed: bool) -> None:
    """Admins belong to every brand, so a working listing is never empty. With
    one brand, an empty listing only means that the plan has no memberships.
    With more, the agents' limits are unknown."""
    if not any_listed and len(set(brand_ids)) > 1:
        raise InsufficientPermissionsError(
            "This Zendesk account has more than one brand, but Zendesk did not list "
            "which agents belong to which brand, so ticket access cannot be copied."
        )


def read_brand_members(
    ops: ZendeskSourceOperations, on_page: Callable[[], None] | None = None
) -> ZendeskBrandMembers:
    """`on_page` runs after each page, for callers with a deadline."""
    brand_ids: list[int] = ops.list_brand_ids()
    members: dict[int, set[int]] = {brand_id: set() for brand_id in brand_ids}
    count: int = 0
    for page in ops.iterate_brand_memberships():
        if on_page is not None:
            on_page()
        for membership in page:
            members.setdefault(membership.container_id, set()).add(membership.user_id)
        count += len(page)
        if count > MAX_BRAND_MEMBERSHIPS:
            raise RuntimeError(
                f"Zendesk listed more than {MAX_BRAND_MEMBERSHIPS} brand "
                "memberships, the most a sync holds in memory"
            )
    require_brand_memberships(brand_ids, any_listed=count > 0)
    if count == 0:
        return ZendeskBrandMembers(by_brand=dict.fromkeys(brand_ids))
    return ZendeskBrandMembers(by_brand=dict(members))


def ticket_watcher_ids(ticket: Mapping[str, Any]) -> set[int]:
    """CCs and followers, who read a ticket even outside their brands."""
    ids: set[int] = set()
    for key in ("email_cc_ids", "follower_ids", "collaborator_ids"):
        ids.update(ticket.get(key) or [])
    return ids


def ticket_user_ids(ticket: Mapping[str, Any]) -> set[int]:
    """The users a ticket names who read it whatever their role allows."""
    ids: set[int] = ticket_watcher_ids(ticket)
    for key in ("requester_id", "assignee_id"):
        if ticket.get(key):
            ids.add(ticket[key])
    return ids


def normalize_email_domains(domains: Iterable[str] | None) -> frozenset[str] | None:
    """None when no domain is given, which grants every domain."""
    normalized = frozenset(
        domain.strip().lower().removeprefix("@")
        for domain in domains or ()
        if domain.strip().removeprefix("@")
    )
    return normalized or None


def email_in_domains(email: str, domains: frozenset[str] | None) -> bool:
    return domains is None or email.rpartition("@")[2].lower() in domains


def grants_end_users(
    ticket: Mapping[str, Any],
    users: Mapping[int, ZendeskUser],
    organizations: Mapping[int, ZendeskOrganization],
) -> bool:
    """Whether an end user would read the ticket if it had no internal note,
    so the caller knows whether the comments must be read."""
    if any(
        (user := users.get(user_id)) is not None
        and not user.is_staff
        and user.grantable_email is not None
        for user_id in ticket_user_ids(ticket)
    ):
        return True
    organization_id: int | None = ticket.get("organization_id")
    organization = organizations.get(organization_id) if organization_id else None
    return organization is not None and organization.shared_tickets


def has_internal_note(comments: Iterable[Mapping[str, Any]]) -> bool:
    """A comment without an explicit public flag counts as internal."""
    return any(comment.get("public") is not True for comment in comments)
