from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class ZendeskRole(StrEnum):
    END_USER = "end-user"
    AGENT = "agent"
    ADMIN = "admin"


class ZendeskUser(BaseModel):
    id: int
    name: str | None = None
    email: str | None = None
    role: str | None = None
    custom_role_id: int | None = None
    suspended: bool = False
    # Set on agents without a custom role: null (all tickets), "groups",
    # "organization", "assigned" or "requested".
    ticket_restriction: str | None = None
    tags: list[str] = []

    @property
    def is_staff(self) -> bool:
        """Agents and admins read internal notes. Any other role, or none,
        counts as an end user."""
        return self.role in (ZendeskRole.AGENT, ZendeskRole.ADMIN)

    @property
    def grantable_email(self) -> str | None:
        """The email to grant documents to, if the user can still sign in."""
        if self.suspended or not self.email:
            return None
        return self.email.lower()


class ZendeskGroup(BaseModel):
    id: int
    # Private groups exist only on Enterprise plans.
    is_public: bool = True


class ZendeskOrganization(BaseModel):
    id: int
    shared_tickets: bool = False
    tags: list[str] = []


class ZendeskTicketAccess(StrEnum):
    """A custom role's `configuration.ticket_access`."""

    ALL = "all"
    GROUPS = "within-groups"
    GROUPS_AND_PUBLIC_GROUPS = "within-groups-and-public-groups"
    ORGANIZATION = "within-organization"
    ASSIGNED = "assigned-only"


class ZendeskCustomRole(BaseModel):
    id: int
    # A ZendeskTicketAccess value; unknown values grant nothing.
    ticket_access: str | None = None
    forum_access: str | None = None


class ZendeskMembership(BaseModel):
    """A user's membership in a group, an organization or a brand."""

    user_id: int
    container_id: int


class ZendeskBrandMembers(BaseModel):
    """The agents of each brand. None stands for every agent, on plans that do
    not limit agents to brands. A deleted brand is absent and has no agents."""

    by_brand: dict[int, set[int] | None]

    def includes(self, brand_id: int | None, user_id: int) -> bool:
        if brand_id is None or brand_id not in self.by_brand:
            return False
        members: set[int] | None = self.by_brand[brand_id]
        return members is None or user_id in members


class ZendeskUserSegment(BaseModel):
    id: int
    user_type: str
    tags: list[str] = []
    or_tags: list[str] = []
    organization_ids: list[int] = []
    group_ids: list[int] = []
    added_user_ids: list[int] = []


class ZendeskPageResponse(BaseModel):
    data: list[dict[str, Any]]
    meta: dict[str, Any]
    has_more: bool


class ZendeskTicketPage(ZendeskPageResponse):
    """A ticket export page. The users, groups and organizations the tickets
    name are present only when the page was read with access."""

    users: list[ZendeskUser] = []
    groups: list[ZendeskGroup] = []
    organizations: list[ZendeskOrganization] = []
