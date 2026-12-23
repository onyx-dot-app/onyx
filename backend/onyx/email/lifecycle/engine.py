"""Picks and sends the one lifecycle email that is due for a person now."""

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.configs.app_configs import LIFECYCLE_EMAIL_DAY_SECONDS
from onyx.db.models import User
from onyx.email.definition import EmailDefinition
from onyx.email.lifecycle.models import (
    ConditionedEmail,
    EmailSequence,
    Period,
    RangedEmail,
    SentRecord,
)
from onyx.email.lifecycle.sent_record import (
    claim,
    load_sent_record,
    release,
    store_next_check,
)
from onyx.email.models import EmailOutcome
from onyx.email.opt_out import load_opt_out
from onyx.email.sender import send_optional_email, send_required_email

DAY = timedelta(seconds=LIFECYCLE_EMAIL_DAY_SECONDS)

_ALWAYS = (
    datetime.min.replace(tzinfo=timezone.utc),
    datetime.max.replace(tzinfo=timezone.utc),
)


def _window(email: EmailDefinition, period: Period) -> tuple[datetime, datetime] | None:
    """When ``email`` may go: its range, any time for an email with only a
    condition, and never for one with neither, which events send."""
    if isinstance(email, RangedEmail):
        return email.range.bounds(period, DAY)
    if isinstance(email, ConditionedEmail):
        return _ALWAYS
    return None


def due_by_range(
    emails: Sequence[EmailDefinition], period: Period, now: datetime
) -> list[EmailDefinition]:
    """The emails whose window holds ``now``, in order."""
    due: list[EmailDefinition] = []
    for email in emails:
        window = _window(email, period)
        if window is not None and window[0] <= now < window[1]:
            due.append(email)
    return due


def due_by_condition(
    db_session: Session, user: User, candidates: Sequence[EmailDefinition]
) -> EmailDefinition | None:
    """The first candidate with no condition, or whose condition holds."""
    for email in candidates:
        if not isinstance(email, ConditionedEmail) or email.condition(db_session, user):
            return email
    return None


def next_check(
    emails: Sequence[EmailDefinition],
    record: SentRecord,
    period: Period,
    now: datetime,
    *,
    opted_out: bool,
) -> datetime | None:
    """When the person's emails need looking at again: ``now`` while an
    unsent email may go, the start of the next window otherwise, and None when
    nothing is left. The gap after the last send pushes it later."""
    upcoming: list[datetime] = []
    for email in emails:
        window = _window(email, period)
        if record.pending(email, opted_out) and window is not None and window[1] > now:
            upcoming.append(max(window[0], now))
    if not upcoming:
        return None
    last = record.last_sent_at()
    return max(min(upcoming), last + DAY) if last is not None else min(upcoming)


def lifecycle_emails_due(
    user_id: UUID, sequence: EmailSequence, period: Period, now: datetime
) -> bool:
    """False until the sequence's stored next check for ``period``, so most
    runs stop at one read."""
    return load_sent_record(user_id).due(sequence.check_key(period), now)


def _send(user: User, email: EmailDefinition, fields: Mapping[str, str]) -> bool:
    """Whether the email went. An optional email does not go when the person
    unsubscribed after its claim."""
    if not email.optional:
        send_required_email(user.email, email, fields)
        return True
    outcome = send_optional_email(user.id, user.email, email, fields)
    return outcome is EmailOutcome.SENT


def run_lifecycle_emails(
    db_session: Session,
    user: User,
    sequence: EmailSequence,
    period: Period,
    now: datetime,
    fields: Mapping[str, str],
) -> str | None:
    """Sends ``user`` the first email of ``sequence`` that is due and not sent,
    unless any email went out less than a day ago, then stores the sequence's
    next check. Returns the key sent. A failed send is released and raised."""
    record = load_sent_record(user.id)
    opted_out = load_opt_out(user.id) is not None
    candidates = [
        email
        for email in due_by_range(sequence.emails, period, now)
        if record.pending(email, opted_out)
    ]
    last = record.last_sent_at()
    sent_key: str | None = None
    if candidates and (last is None or now - last >= DAY):
        email = due_by_condition(db_session, user, candidates)
        if email is not None and claim(
            user.id, email.key, now, DAY, optional=email.optional
        ):
            try:
                sent = _send(user, email.resolve(db_session, user), fields)
            except Exception:
                release(user.id, email.key)
                raise
            if sent:
                sent_key = email.key
            else:
                release(user.id, email.key)
    store_next_check(
        user.id,
        sequence.check_key(period),
        lambda stored: next_check(
            sequence.emails, stored, period, now, opted_out=opted_out
        ),
        now,
    )
    return sent_key
