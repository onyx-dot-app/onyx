"""Lifecycle emails: what an email says, as body blocks; how it is decided
when it goes, by a day range in a period, a condition, or both; and the record
of what a person was sent."""

import hashlib
import html
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.auth.email_utils import build_cta_button, build_html_email
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.configs.constants import ONYX_DEFAULT_APPLICATION_NAME
from onyx.db.models import User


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


class Block(BaseModel, ABC):
    """One piece of an email body. ``{placeholders}`` in its text are filled
    from the fields given at render time."""

    model_config = ConfigDict(frozen=True)

    @abstractmethod
    def as_text(self, fields: Mapping[str, str]) -> str: ...

    @abstractmethod
    def as_html(self, fields: Mapping[str, str]) -> str: ...


class Paragraph(Block):
    text: str

    def as_text(self, fields: Mapping[str, str]) -> str:
        return self.text.format_map(fields)

    def as_html(self, fields: Mapping[str, str]) -> str:
        return f"<p>{html.escape(self.as_text(fields))}</p>"


class _LinkBlock(Block):
    """Opens ``path`` on the web app. Field values in the path are URL-encoded."""

    label: str
    path: str

    def _link(self, fields: Mapping[str, str]) -> str:
        encoded = {name: quote(value, safe="") for name, value in fields.items()}
        return f"{WEB_DOMAIN}{self.path.format_map(encoded)}"

    def as_text(self, fields: Mapping[str, str]) -> str:
        return f"{self.label.format_map(fields)}: {self._link(fields)}"


class Button(_LinkBlock):
    def as_html(self, fields: Mapping[str, str]) -> str:
        button = build_cta_button(
            html.escape(self.label.format_map(fields)),
            html.escape(self._link(fields)),
        )
        return f"<p>{button}</p>"


class Link(_LinkBlock):
    def as_html(self, fields: Mapping[str, str]) -> str:
        label = html.escape(self.label.format_map(fields))
        return f'<p><a href="{html.escape(self._link(fields))}">{label}</a></p>'


class DataBlock(BaseModel, ABC):
    """A body piece that reads data for one person when the email is resolved,
    and turns into plain blocks."""

    model_config = ConfigDict(frozen=True)

    @abstractmethod
    def resolve(self, db_session: Session, user: User) -> tuple[Block, ...]: ...


def _literal(text: str) -> str:
    """Keeps braces in data from reading as placeholders."""
    return text.replace("{", "{{").replace("}", "}}")


class PromptLinks(DataBlock):
    """``intro``, then one link or button per prompt that ``source`` returns,
    each opening a chat with the prompt filled in, then ``outro``. Nothing
    when there are no prompts."""

    intro: str
    source: Callable[[Session, User], list[str]]
    as_buttons: bool = False
    outro: str | None = None

    def resolve(self, db_session: Session, user: User) -> tuple[Block, ...]:
        prompts = self.source(db_session, user)
        if not prompts:
            return ()
        block = Button if self.as_buttons else Link
        return (
            Paragraph(text=self.intro),
            *(
                block(
                    label=_literal(prompt),
                    path=f"/app?user-prompt={quote(prompt, safe='')}",
                )
                for prompt in prompts
            ),
            *([Paragraph(text=self.outro)] if self.outro else []),
        )


class RenderedEmail(BaseModel):
    subject: str
    text: str
    html: str


class EmailDefinition(BaseModel):
    """One email. ``key`` names it in logs and in the record of what was sent.
    On its own it is sent by code that handles an event."""

    model_config = ConfigDict(frozen=True)

    key: str
    subject: str
    heading: str
    body: tuple[Block | DataBlock, ...]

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
        fields: Mapping[str, str] | None = None,
        application_name: str = ONYX_DEFAULT_APPLICATION_NAME,
    ) -> RenderedEmail:
        """Fills the placeholders and builds the plain-text and HTML bodies.
        Data blocks must be resolved first."""
        blocks: list[Block] = []
        for block in self.body:
            if isinstance(block, DataBlock):
                raise RuntimeError(f"Bug: resolve email {self.key} before rendering")
            blocks.append(block)
        values = fields or {}
        heading = self.heading.format_map(values)
        return RenderedEmail(
            subject=self.subject.format_map(values),
            text="\n\n".join([heading, *(block.as_text(values) for block in blocks)])
            + "\n",
            html=build_html_email(
                application_name,
                html.escape(heading),
                "".join(block.as_html(values) for block in blocks),
            ),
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


class SentRecord(BaseModel):
    """The lifecycle emails sent to one person."""

    # Every time each email went out, by email key.
    sent: dict[str, list[datetime]] = {}
    # When each sequence needs looking at again, by its check key. None means
    # nothing is left in it; a sequence not listed is due.
    next_checks: dict[str, datetime | None] = {}

    def last_sent_at(self) -> datetime | None:
        return max((at for times in self.sent.values() for at in times), default=None)

    def due(self, check_key: str, now: datetime) -> bool:
        if check_key not in self.next_checks:
            return True
        at = self.next_checks[check_key]
        return at is not None and now >= at
