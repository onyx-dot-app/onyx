"""The engine picks the one lifecycle email due for a person: by range first,
then by condition, never two within a day, and it stores when to look again."""

from collections.abc import Sequence
from datetime import datetime, timezone
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from onyx.email.definition import EmailDefinition, PromptLinks
from onyx.email.layout.blocks import Block, Paragraph
from onyx.email.lifecycle import engine
from onyx.email.lifecycle.engine import (
    DAY,
    due_by_condition,
    due_by_range,
    lifecycle_emails_due,
    next_check,
    run_lifecycle_emails,
)
from onyx.email.lifecycle.models import (
    BeforeEnd,
    ConditionedEmail,
    EmailSequence,
    FromStart,
    Period,
    RangedConditionedEmail,
    RangedEmail,
    SentRecord,
)
from onyx.email.lifecycle.sent_record import load_sent_record
from onyx.email.models import EmailOutcome
from onyx.email.opt_out import opt_out

DB = MagicMock()

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
PERIOD = Period(start=START, end=START + 14 * DAY)
BODY = (Paragraph(text="x"),)


def _ranged(key: str, from_day: int, to_day: int) -> RangedEmail:
    return RangedEmail(
        key=key,
        subject=key,
        heading=key,
        body=BODY,
        range=FromStart(from_day=from_day, to_day=to_day),
    )


def _conditioned(key: str, holds: bool, calls: list[str]) -> ConditionedEmail:
    def condition(_db: object, _user: object) -> bool:
        calls.append(key)
        return holds

    return ConditionedEmail(
        key=key, subject=key, heading=key, body=BODY, condition=condition
    )


pytestmark = pytest.mark.usefixtures("kv")


def _sequence(emails: Sequence[EmailDefinition], name: str = "test") -> EmailSequence:
    return EmailSequence(name=name, emails=tuple(emails))


def _run(
    user: MagicMock,
    emails: Sequence[EmailDefinition],
    now: datetime,
    fields: dict[str, str] | None = None,
    name: str = "test",
) -> str | None:
    return run_lifecycle_emails(
        DB, user, _sequence(emails, name), PERIOD, now, fields or {}
    )


@pytest.fixture
def send(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Every send, as (recipient, email, fields, user_id); user_id is None for
    a required email."""
    send = MagicMock()

    def optional(
        user_id: UUID, recipient: str, email: EmailDefinition, fields: object
    ) -> EmailOutcome:
        send(recipient, email, fields, user_id)
        return EmailOutcome.SENT

    monkeypatch.setattr(engine, "send_optional_email", optional)
    monkeypatch.setattr(
        engine,
        "send_required_email",
        lambda recipient, email, fields: send(recipient, email, fields, None),
    )
    return send


@pytest.fixture
def user() -> MagicMock:
    person = MagicMock()
    person.id = uuid4()
    person.email = "ada@acme.com"
    return person


class TestDueByRange:
    def test_keeps_the_ranges_that_hold_now_and_every_conditioned_email(
        self,
    ) -> None:
        calls: list[str] = []
        emails: list[EmailDefinition] = [
            _ranged("early", 0, 1),
            _ranged("now", 1, 3),
            _ranged("later", 3, 7),
            _conditioned("any_time", True, calls),
            EmailDefinition(key="event", subject="s", heading="h", body=BODY),
        ]

        due = due_by_range(emails, PERIOD, START + 2 * DAY)

        assert [email.key for email in due] == ["now", "any_time"]

    def test_the_end_of_a_range_is_out(self) -> None:
        assert due_by_range([_ranged("a", 1, 3)], PERIOD, START + 3 * DAY) == []


class TestDueByCondition:
    def test_first_match_in_order_and_no_further_conditions(
        self, user: MagicMock
    ) -> None:
        calls: list[str] = []
        candidates = [
            _conditioned("no", False, calls),
            _conditioned("yes", True, calls),
            _conditioned("unread", True, calls),
        ]

        assert due_by_condition(DB, user, candidates) == candidates[1]
        assert calls == ["no", "yes"]

    def test_an_email_with_no_condition_is_chosen_at_once(
        self, user: MagicMock
    ) -> None:
        calls: list[str] = []
        ranged = _ranged("plain", 1, 3)

        assert (
            due_by_condition(DB, user, [ranged, _conditioned("x", True, calls)])
            == ranged
        )
        assert calls == []


class TestNextCheck:
    def test_the_start_of_the_next_unsent_range(self) -> None:
        emails = [_ranged("a", 1, 3), _ranged("b", 7, 11)]
        record = SentRecord(sent={"a": [START + DAY]})

        assert (
            next_check(emails, record, PERIOD, START + 2 * DAY, opted_out=False)
            == START + 7 * DAY
        )

    def test_now_while_an_unsent_email_may_go(self) -> None:
        now = START + 2 * DAY
        assert (
            next_check([_ranged("a", 1, 3)], SentRecord(), PERIOD, now, opted_out=False)
            == now
        )

    def test_none_when_everything_is_sent_or_missed(self) -> None:
        emails = [_ranged("a", 1, 3), _ranged("b", 3, 4)]
        record = SentRecord(sent={"a": [START + DAY]})

        assert (
            next_check(emails, record, PERIOD, START + 5 * DAY, opted_out=False) is None
        )

    def test_a_day_after_the_last_send_at_the_earliest(self) -> None:
        sent_at = START + 6 * DAY + DAY / 2
        record = SentRecord(sent={"a": [sent_at]})
        emails = [_ranged("a", 1, 3), _ranged("b", 7, 11)]

        assert (
            next_check(emails, record, PERIOD, sent_at, opted_out=False)
            == sent_at + DAY
        )

    def test_an_end_range_moves_with_the_period(self) -> None:
        ending = RangedEmail(
            key="ending",
            subject="s",
            heading="h",
            body=BODY,
            range=BeforeEnd(from_days_before=3, to_days_before=1),
        )
        longer = Period(start=START, end=PERIOD.end + 14 * DAY)

        assert (
            next_check([ending], SentRecord(), longer, START, opted_out=False)
            == longer.end - 3 * DAY
        )

    def test_optional_emails_are_left_out_after_an_opt_out(self) -> None:
        optional = _ranged("nudge", 1, 3).model_copy(update={"optional": True})
        emails = [optional, _ranged("notice", 7, 11)]
        record = SentRecord()

        assert (
            next_check(emails, record, PERIOD, START, opted_out=True) == START + 7 * DAY
        )


class TestRun:
    def test_sends_the_first_due_email_and_stores_the_next_check(
        self, user: MagicMock, send: MagicMock
    ) -> None:
        emails = [_ranged("a", 1, 3), _ranged("b", 1, 3), _ranged("c", 7, 11)]
        now = START + DAY

        assert _run(user, emails, now, {"f": "v"}) == "a"

        sent_to, sent_email, fields, user_id = send.call_args.args
        assert (sent_to, sent_email.key, fields) == ("ada@acme.com", "a", {"f": "v"})
        assert user_id is None
        record = load_sent_record(user.id)
        assert record.sent == {"a": [now]}
        assert record.next_checks == {_sequence(emails).check_key(PERIOD): now + DAY}
        assert not lifecycle_emails_due(
            user.id, _sequence(emails), PERIOD, now + DAY / 2
        )

    def test_nothing_goes_within_a_day_of_the_last_email(
        self, user: MagicMock, send: MagicMock
    ) -> None:
        emails = [_ranged("a", 1, 3), _ranged("b", 1, 3)]
        _run(user, emails, START + DAY)
        send.reset_mock()

        assert _run(user, emails, START + 1.5 * DAY) is None
        send.assert_not_called()
        assert _run(user, emails, START + 2 * DAY) == "b"

    def test_a_condition_that_does_not_hold_waits_for_the_next_run(
        self, user: MagicMock, send: MagicMock
    ) -> None:
        calls: list[str] = []
        email = RangedConditionedEmail(
            key="waits",
            subject="s",
            heading="h",
            body=BODY,
            range=FromStart(from_day=1, to_day=3),
            condition=lambda _db, _user: bool(calls.append("checked")),
        )
        now = START + DAY

        assert _run(user, [email], now) is None
        send.assert_not_called()
        assert load_sent_record(user.id).due(_sequence([email]).check_key(PERIOD), now)

    def test_a_failed_send_is_released_and_raised(
        self, user: MagicMock, send: MagicMock
    ) -> None:
        send.side_effect = ConnectionError("smtp down")

        with pytest.raises(ConnectionError):
            _run(user, [_ranged("a", 1, 3)], START + DAY)

        assert load_sent_record(user.id).sent == {}

    def test_data_blocks_are_resolved_for_the_person(
        self, user: MagicMock, send: MagicMock
    ) -> None:
        email = RangedEmail(
            key="a",
            subject="s",
            heading="h",
            body=(
                PromptLinks(
                    intro="Try:",
                    source=lambda _db, person: [f"For {person.email}?"],
                ),
            ),
            range=FromStart(from_day=1, to_day=3),
        )

        _run(user, [email], START + DAY)

        sent_email = send.call_args.args[1]
        texts = [b.as_text({}) for b in sent_email.body if isinstance(b, Block)]
        assert any("For ada@acme.com?" in text for text in texts)

    def test_a_finished_record_is_never_due(
        self, user: MagicMock, send: MagicMock
    ) -> None:
        _run(user, [_ranged("a", 1, 3)], START + DAY)

        assert not lifecycle_emails_due(
            user.id, _sequence([_ranged("a", 1, 3)]), PERIOD, START + 100 * DAY
        )
        send.assert_called_once()

    def test_sequences_keep_their_own_next_check_and_share_the_daily_gap(
        self, user: MagicMock, send: MagicMock
    ) -> None:
        trial = [_ranged("trial_day1", 1, 3)]
        marketing = [_ranged("marketing_day1", 1, 3), _ranged("marketing_day9", 9, 11)]

        assert _run(user, trial, START + DAY, name="trial") == "trial_day1"
        assert _run(user, marketing, START + DAY, name="marketing") is None

        record = load_sent_record(user.id)
        assert record.next_checks == {
            _sequence(trial, "trial").check_key(PERIOD): None,
            _sequence(marketing, "marketing").check_key(PERIOD): START + 2 * DAY,
        }
        assert _run(user, marketing, START + 2 * DAY, name="marketing") == (
            "marketing_day1"
        )
        assert send.call_count == 2

    @pytest.mark.usefixtures("send")
    def test_a_finished_sequence_that_gains_an_email_is_due_again(
        self, user: MagicMock
    ) -> None:
        first = [_ranged("a", 1, 3)]
        _run(user, first, START + DAY)
        assert not lifecycle_emails_due(
            user.id, _sequence(first), PERIOD, START + 5 * DAY
        )

        grown = [*first, _ranged("b", 5, 7)]

        assert lifecycle_emails_due(user.id, _sequence(grown), PERIOD, START + 5 * DAY)
        assert _run(user, grown, START + 5 * DAY) == "b"

    @pytest.mark.usefixtures("send")
    def test_a_finished_sequence_is_due_again_when_its_period_moves(
        self, user: MagicMock
    ) -> None:
        emails = [_ranged("a", 1, 3)]
        _run(user, emails, START + DAY)
        later = START + 5 * DAY
        assert not lifecycle_emails_due(user.id, _sequence(emails), PERIOD, later)

        extended = Period(start=PERIOD.start, end=PERIOD.end + 14 * DAY)

        assert lifecycle_emails_due(user.id, _sequence(emails), extended, later)

    def test_after_an_opt_out_only_the_notices_go(
        self, user: MagicMock, send: MagicMock
    ) -> None:
        nudge = _ranged("nudge", 1, 3).model_copy(update={"optional": True})
        emails = [nudge, _ranged("notice", 1, 3)]
        opt_out(user.id, START)

        assert _run(user, emails, START + DAY) == "notice"
        assert _run(user, emails, START + 2 * DAY + DAY / 2) is None
        assert send.call_count == 1


class TestSendPath:
    def test_an_optional_email_goes_with_the_persons_id(
        self, user: MagicMock, send: MagicMock
    ) -> None:
        optional = _ranged("nudge", 1, 3).model_copy(update={"optional": True})

        _run(user, [optional], START + DAY)

        assert send.call_args.args[3] == user.id

    def test_an_opt_out_after_the_claim_releases_it(
        self, user: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        optional = _ranged("nudge", 1, 3).model_copy(update={"optional": True})
        monkeypatch.setattr(
            engine,
            "send_optional_email",
            lambda *_args: EmailOutcome.OPTED_OUT,
        )

        assert _run(user, [optional], START + DAY) is None
        assert load_sent_record(user.id).sent == {}
