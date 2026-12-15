from enum import Enum

from pydantic import BaseModel

from onyx.db.enums import LinkedEmailSource


class LinkedEmailSnapshot(BaseModel):
    email: str
    source: LinkedEmailSource


class LinkedEmailsResponse(BaseModel):
    linked_emails: list[LinkedEmailSnapshot]
    atlassian_link_available: bool


class AtlassianLinkStartResponse(BaseModel):
    authorization_url: str


class AtlassianLinkResult(str, Enum):
    """The account settings page shows a toast for each value."""

    LINKED = "atlassian_linked"
    # The email is the user's sign-in email or is already linked by SCIM.
    ALREADY_YOURS = "atlassian_link_already_yours"
    CANCELLED = "atlassian_link_cancelled"
    CONFLICT = "atlassian_link_conflict"
    FAILED = "atlassian_link_failed"


class AtlassianLinkAttempt(BaseModel):
    pass


class AtlassianProfile(BaseModel):
    """The part of Atlassian's `/me` response that linking reads."""

    account_type: str
    account_status: str
    email: str
    # Not in Atlassian's documented response. Honored when present.
    email_verified: bool | None = None
