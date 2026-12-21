"""The record of what one person was sent: an email is claimed once, never
within the gap after another, and released after a failed send."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from onyx.configs.constants import KV_LIFECYCLE_EMAILS_KEY
from onyx.server.features.lifecycle_emails.models import ClaimResult, SentRecord
from onyx.server.features.lifecycle_emails.sent_record import (
    claim,
    load_opt_out,
    load_sent_record,
    opt_out,
    release,
    store_next_check,
)
from tests.unit.fakes import FakeKvStore

NOW = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
GAP = timedelta(days=1)
USER_ID = uuid4()


pytestmark = pytest.mark.usefixtures("kv")


def test_an_email_is_claimed_once() -> None:
    assert claim(USER_ID, "day1", NOW, GAP) is ClaimResult.CLAIMED
    assert claim(USER_ID, "day1", NOW + 2 * GAP, GAP) is ClaimResult.SENT_ALREADY

    assert load_sent_record(USER_ID).sent == {"day1": [NOW]}


def test_no_claim_within_the_gap_after_another_email() -> None:
    assert claim(USER_ID, "day1", NOW, GAP) is ClaimResult.CLAIMED

    assert claim(USER_ID, "day3", NOW + GAP / 2, GAP) is ClaimResult.TOO_SOON
    assert claim(USER_ID, "day3", NOW + GAP, GAP) is ClaimResult.CLAIMED


def test_release_lets_the_email_be_claimed_again() -> None:
    claim(USER_ID, "day1", NOW, GAP)

    release(USER_ID, "day1")

    assert claim(USER_ID, "day1", NOW, GAP) is ClaimResult.CLAIMED


def test_release_makes_the_sequences_due_again() -> None:
    """A run that overlapped the failed send may have stored the sequence as
    finished, counting the claim as sent."""
    claim(USER_ID, "day1", NOW, GAP)
    store_next_check(USER_ID, "trial", lambda _record: None, NOW)

    release(USER_ID, "day1")

    assert load_sent_record(USER_ID).due("trial", NOW)


def test_each_person_has_a_record_of_their_own() -> None:
    claim(USER_ID, "day1", NOW, GAP)

    assert load_sent_record(uuid4()) == SentRecord()


def test_a_new_record_is_due() -> None:
    assert load_sent_record(USER_ID).due("trial", NOW)


def test_due_from_the_stored_next_check() -> None:
    store_next_check(USER_ID, "trial", lambda _record: NOW + GAP, NOW)

    record = load_sent_record(USER_ID)
    assert not record.due("trial", NOW)
    assert record.due("trial", NOW + GAP)
    assert record.due("marketing", NOW)


def test_a_sequence_that_stays_due_writes_nothing(kv: FakeKvStore) -> None:
    writes = kv.writes

    store_next_check(USER_ID, "trial", lambda _record: NOW, NOW)

    assert kv.writes == writes


def test_none_marks_a_sequence_finished(kv: FakeKvStore) -> None:
    store_next_check(USER_ID, "trial", lambda _record: None, NOW)
    writes = kv.writes

    store_next_check(USER_ID, "trial", lambda _record: None, NOW)

    assert not load_sent_record(USER_ID).due("trial", NOW + 100 * GAP)
    assert kv.writes == writes


def test_an_opt_out_keeps_the_first_time() -> None:
    assert load_opt_out(USER_ID) is None

    opt_out(USER_ID, NOW)
    opt_out(USER_ID, NOW + GAP)

    assert load_opt_out(USER_ID) == NOW


def test_an_opt_out_survives_a_rewrite_of_the_sent_record(kv: FakeKvStore) -> None:
    """Older code rewrites the sent record without knowing about opt-outs."""
    opt_out(USER_ID, NOW)

    kv.store(KV_LIFECYCLE_EMAILS_KEY.format(USER_ID), {"sent": {}, "next_checks": {}})

    assert load_opt_out(USER_ID) == NOW


def test_an_optional_email_is_not_claimed_after_an_opt_out() -> None:
    opt_out(USER_ID, NOW)

    assert claim(USER_ID, "nudge", NOW, GAP, optional=True) is ClaimResult.OPTED_OUT
    assert claim(USER_ID, "notice", NOW, GAP) is ClaimResult.CLAIMED
