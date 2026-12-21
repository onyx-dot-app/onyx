"""Lifecycle emails: what an email says, as body blocks; how it is decided
when it goes, by a day range in a period, a condition, or both; and the record
of what a person was sent."""

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from enum import Enum
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.server.features.email_layout.blocks import (
    Block,
    Chip,
    Chips,
    Link,
    Paragraph,
    literal,
)
from onyx.server.features.email_layout.layout import render_email
from onyx.server.features.email_layout.models import Branding, Footer, RenderedEmail


class Period(BaseModel):
    """Any span with a start and an end, such as a trial."""

    model_config = ConfigDict(frozen=True)

    start: datetime
    end: datetime


class EmailRange(BaseModel, ABC):
    """Where in a period an email may go, from the first bound up to (not
    including) the second, in days of ``day``."""

    model_config = ConfigDict(frozen=True)

    @abstractmethod
    def bounds(self, period: Period, day: timedelta) -> tuple[datetime, datetime]: ...


class FromStart(EmailRange):
    from_day: int
    to_day: int

    def bounds(self, period: Period, day: timedelta) -> tuple[datetime, datetime]:
        return period.start + self.from_day * day, period.start + self.to_day * day


class BeforeEnd(EmailRange):
    from_days_before: int
    to_days_before: int

    def bounds(self, period: Period, day: timedelta) -> tuple[datetime, datetime]:
        return (
            period.end - self.from_days_before * day,
            period.end - self.to_days_before * day,
        )


class AfterEnd(EmailRange):
    from_day: int
    to_day: int

    def bounds(self, period: Period, day: timedelta) -> tuple[datetime, datetime]:
        return period.end + self.from_day * day, period.end + self.to_day * day


class DataBlock(BaseModel, ABC):
    """A body piece that reads data for one person when the email is resolved,
    and turns into plain blocks."""

    model_config = ConfigDict(frozen=True)

    @abstractmethod
    def resolve(self, db_session: Session, user: User) -> tuple[Block, ...]: ...


class PromptLinks(DataBlock):
    """``intro``, then one link per prompt that ``source`` returns, or one
    stack of chips, each opening a chat with the prompt filled in, then
    ``outro``. Nothing when there are no prompts."""

    intro: str
    source: Callable[[Session, User], list[str]]
    as_chips: bool = False
    outro: str | None = None

    def resolve(self, db_session: Session, user: User) -> tuple[Block, ...]:
        prompts = self.source(db_session, user)
        if not prompts:
            return ()
        links = [
            (literal(prompt), f"/app?user-prompt={quote(prompt, safe='')}")
            for prompt in prompts
        ]
        choices: tuple[Block, ...] = (
            (Chips(chips=tuple(Chip(label=label, path=path) for label, path in links)),)
            if self.as_chips
            else tuple(Link(label=label, path=path) for label, path in links)
        )
        return (
            Paragraph(text=self.intro),
            *choices,
            *([Paragraph(text=self.outro)] if self.outro else []),
        )


class EmailDefinition(BaseModel):
    """One email. ``key`` names it in logs and in the record of what was sent.
    On its own it is sent by code that handles an event."""

    model_config = ConfigDict(frozen=True)

    key: str
    subject: str
    heading: str
    body: tuple[Block | DataBlock, ...]
    # Shown after the subject in the inbox.
    preheader: str = ""
    # The footer's sentence on why the person got the email. ``{recipient}``
    # is filled with their address.
    reason: str = ""
    # True for an email the person can stop getting: it carries an unsubscribe
    # link and stops after they use it. The others are about their account.
    optional: bool = False

    def resolve(self, db_session: Session, user: User) -> "EmailDefinition":
        """This email with its data blocks turned into plain blocks for ``user``."""
        body: list[Block | DataBlock] = []
        for block in self.body:
            if isinstance(block, DataBlock):
                body.extend(block.resolve(db_session, user))
            else:
                body.append(block)
        return self.model_copy(update={"body": tuple(body)})

    def render(
        self,
        fields: Mapping[str, str],
        branding: Branding,
        recipient: str,
        unsubscribe_url: str | None = None,
    ) -> RenderedEmail:
        """Fills the placeholders and lays the email out. Data blocks must be
        resolved first."""
        blocks: list[Block] = []
        for block in self.body:
            if isinstance(block, DataBlock):
                raise RuntimeError(f"Bug: resolve email {self.key} before rendering")
            blocks.append(block)
        return render_email(
            branding,
            self.subject,
            self.heading,
            blocks,
            fields,
            Footer(
                recipient=recipient,
                reason=self.reason,
                unsubscribe_url=unsubscribe_url,
            ),
            self.preheader,
        )


class RangedEmail(EmailDefinition):
    """Goes once, while now is inside ``range``."""

    range: FromStart | BeforeEnd | AfterEnd


class ConditionedEmail(EmailDefinition):
    """Goes once, as soon as ``condition`` holds for the person."""

    condition: Callable[[Session, User], bool]


class RangedConditionedEmail(RangedEmail, ConditionedEmail):
    """Goes once, inside ``range`` and only if ``condition`` holds."""


class EmailSequence(BaseModel):
    """Emails decided together for a person over one period, in the order they
    win when two are due at once. ``name`` keeps the sequence's next check
    apart from other sequences in the person's record."""

    model_config = ConfigDict(frozen=True)

    name: str
    emails: tuple[EmailDefinition, ...]

    def check_key(self, period: Period) -> str:
        """Names the sequence's next check in a person's record. It changes
        when the emails or the period change, so a record that finished is
        looked at again after an email is added or the period moves."""
        parts = [
            *(email.key for email in self.emails),
            period.start.isoformat(),
            period.end.isoformat(),
        ]
        digest = hashlib.sha256(",".join(parts).encode()).hexdigest()[:8]
        return f"{self.name}:{digest}"


class ClaimResult(str, Enum):
    """What a claim on an email for a person found."""

    CLAIMED = "claimed"
    SENT_ALREADY = "sent_already"
    OPTED_OUT = "opted_out"
    TOO_SOON = "too_soon"


class OptOut(BaseModel):
    """When the person unsubscribed from the optional lifecycle emails."""

    at: datetime


class SentRecord(BaseModel):
    """The lifecycle emails sent to one person."""

    # Every time each email went out, by email key.
    sent: dict[str, list[datetime]] = {}
    # When each sequence needs looking at again, by its check key. None means
    # nothing is left in it; a sequence not listed is due.
    next_checks: dict[str, datetime | None] = {}

    def pending(self, email: EmailDefinition, opted_out: bool) -> bool:
        """Not sent yet, and not an optional email to a person who
        unsubscribed."""
        return email.key not in self.sent and not (email.optional and opted_out)

    def last_sent_at(self) -> datetime | None:
        return max((at for times in self.sent.values() for at in times), default=None)

    def due(self, check_key: str, now: datetime) -> bool:
        if check_key not in self.next_checks:
            return True
        at = self.next_checks[check_key]
        return at is not None and now >= at
