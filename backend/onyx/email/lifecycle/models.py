"""Lifecycle emails: how it is decided when an email goes, by a day range in
a period, a condition, or both; and the record of what a person was sent."""

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.email.definition import EmailDefinition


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
