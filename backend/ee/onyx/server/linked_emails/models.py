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
