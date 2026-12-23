"""The email as the mail provider gets it, and records about a person's email
that no schedule owns."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict


class EmailOutcome(str, Enum):
    """What happened to an optional email."""

    SENT = "sent"
    OPTED_OUT = "opted_out"


class OptOut(BaseModel):
    """When the person unsubscribed from the optional emails."""

    at: datetime


class EmailAttachment(BaseModel):
    """A file the person downloads from the email."""

    model_config = ConfigDict(frozen=True)

    filename: str
    content: bytes
    content_type: str = "application/octet-stream"


class OutgoingEmail(BaseModel):
    """One email with every address already chosen, as each mail provider
    sends it."""

    model_config = ConfigDict(frozen=True)

    recipient: str
    cc: tuple[str, ...] = ()
    # The archive copies. No header names them.
    bcc: tuple[str, ...] = ()
    mail_from: str
    reply_to: str | None = None
    subject: str
    html: str
    text: str
    # (content ID, PNG bytes) for each image the HTML shows.
    inline_images: tuple[tuple[str, bytes], ...] = ()
    attachments: tuple[EmailAttachment, ...] = ()
    unsubscribe_url: str | None = None
