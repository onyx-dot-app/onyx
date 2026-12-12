"""The playground's Talk to sales: what an admin sends, and the lead sales
gets."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class SalesLeadKind(StrEnum):
    # The admin booked a call on the cal.com page.
    CALL = "call"
    # The admin asked for an email reply.
    EMAIL = "email"


class SalesLead(BaseModel):
    kind: SalesLeadKind
    # Where in the app the admin opened the panel, such as "caps-notice".
    source: str | None
    message: str | None
    user_email: str
    company: str
    answers: dict[str, str]
    trial_end: datetime | None
    days_left: int | None
    active_users: int
    invited_users: int
    sources: int
    documents: int
    messages: int


class TalkToSalesRequest(BaseModel):
    kind: SalesLeadKind
    message: str | None = Field(default=None, max_length=2000)
    # Where the admin opened the panel, for sales, such as "caps-notice".
    source: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{0,39}$")
