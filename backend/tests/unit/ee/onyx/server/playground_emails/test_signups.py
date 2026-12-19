"""The emails to the people the daily sign-up cap refuses: one "we got your
request" a day, and "workspaces are available" on a later day while today has
room."""

from datetime import datetime, timedelta, timezone
from time import monotonic
from unittest.mock import AsyncMock, MagicMock

import pytest

from ee.onyx.server.playground_emails import signups
from ee.onyx.server.playground_emails.catalog import SIGNUP_FULL, SIGNUPS_OPEN
from ee.onyx.server.playground_emails.models import ToldSignups
from ee.onyx.server.playground_emails.signups import (
    note_refused_signup,
    tell_refused_signups,
)
from ee.onyx.server.tenants import signup_cap
from tests.unit.fakes import FakeCache

CAP = 2


def _day(days_back: int = 0) -> str:
    return signup_cap.utc_day(datetime.now(timezone.utc) - timedelta(days=days_back))


def _refused(cache: FakeCache, days_back: int = 0) -> set[bytes]:
    return cache.sets.get(signups._refused_key(_day(days_back)), set())


def _refuse_on(cache: FakeCache, days_back: int, user_email: str) -> None:
    cache.set_add(signups._refused_key(_day(days_back)), user_email)


def _admit_today(cache: FakeCache, count: int) -> None:
    cache.set(signup_cap._admissions_key(_day()), count)


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch) -> FakeCache:
    fake = FakeCache()
    monkeypatch.setattr(signups, "get_shared_cache_backend", lambda: fake)
    monkeypatch.setattr(signups, "PLAYGROUND_DAILY_SIGNUP_CAP", CAP)
    monkeypatch.setattr(signups, "PLAYGROUND_EMAILS_ON", True)
    return fake


class TestNoteRefusedSignup:
    @pytest.fixture
    def send_quietly(self, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
        send = AsyncMock()
        monkeypatch.setattr(signups, "send_quietly", send)
        return send

    @pytest.mark.asyncio
    async def test_emails_once_a_day_and_keeps_the_address(
        self, cache: FakeCache, send_quietly: AsyncMock
    ) -> None:
        await note_refused_signup("c@acme.com")
        await note_refused_signup("c@acme.com")

        send_quietly.assert_awaited_once_with("c@acme.com", SIGNUP_FULL)
        assert _refused(cache) == {b"c@acme.com"}

    @pytest.mark.asyncio
    async def test_a_refusal_yesterday_does_not_count_today(
        self, cache: FakeCache, send_quietly: AsyncMock
    ) -> None:
        _refuse_on(cache, 1, "c@acme.com")

        await note_refused_signup("c@acme.com")

        send_quietly.assert_awaited_once_with("c@acme.com", SIGNUP_FULL)

    @pytest.mark.asyncio
    async def test_a_cache_error_is_swallowed(
        self, cache: FakeCache, send_quietly: AsyncMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(cache, "set_add", MagicMock(side_effect=ConnectionError))

        await note_refused_signup("c@acme.com")

        send_quietly.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("cache")
    async def test_nothing_happens_while_emails_are_off(
        self, send_quietly: AsyncMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(signups, "PLAYGROUND_EMAILS_ON", False)

        await note_refused_signup("c@acme.com")

        send_quietly.assert_not_called()


class TestTellRefusedSignups:
    @pytest.fixture(autouse=True)
    def members(self, monkeypatch: pytest.MonkeyPatch) -> set[str]:
        """The addresses that have a workspace by now."""
        have: set[str] = set()
        monkeypatch.setattr(signups, "user_owns_a_tenant", have.__contains__)
        return have

    @pytest.fixture
    def sent(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """The addresses told, in order."""
        told: list[str] = []

        def send(user_email: str, email: object) -> None:
            assert email is SIGNUPS_OPEN
            told.append(user_email)

        monkeypatch.setattr(signups, "send_lifecycle_email", send)
        return told

    @pytest.fixture
    def failing(self, monkeypatch: pytest.MonkeyPatch) -> MagicMock:
        send = MagicMock(side_effect=ConnectionError("smtp down"))
        monkeypatch.setattr(signups, "send_lifecycle_email", send)
        return send

    @staticmethod
    def _tell() -> ToldSignups:
        return tell_refused_signups(deadline=monotonic() + 60)

    def test_tells_the_days_before_today_and_forgets_them(
        self, cache: FakeCache, sent: list[str]
    ) -> None:
        for days_back, user_email in enumerate(
            ["today@acme.com", "one@acme.com", "two@acme.com", "three@acme.com"]
        ):
            _refuse_on(cache, days_back, user_email)

        assert self._tell() == ToldSignups(sent=2)

        assert sorted(sent) == ["one@acme.com", "two@acme.com"]
        assert _refused(cache, 1) == set()
        assert _refused(cache, 2) == set()
        assert _refused(cache, 0) == {b"today@acme.com"}
        assert self._tell() == ToldSignups()

    def test_an_address_with_a_workspace_by_now_is_forgotten_untold(
        self, cache: FakeCache, sent: list[str], members: set[str]
    ) -> None:
        _refuse_on(cache, 1, "joined@acme.com")
        _refuse_on(cache, 1, "waiting@acme.com")
        members.add("joined@acme.com")

        assert self._tell() == ToldSignups(sent=1)

        assert sent == ["waiting@acme.com"]
        assert _refused(cache, 1) == set()

    def test_a_person_told_today_is_not_told_again_tomorrow(
        self, cache: FakeCache, sent: list[str]
    ) -> None:
        _refuse_on(cache, 1, "again@acme.com")
        _refuse_on(cache, 0, "again@acme.com")

        assert self._tell() == ToldSignups(sent=1)

        assert sent == ["again@acme.com"]
        assert _refused(cache, 0) == set()

    def test_tells_the_older_day_first(
        self, cache: FakeCache, sent: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(signups, "_MAX_EMAILS_PER_RUN", 1)
        _refuse_on(cache, 1, "yesterday@acme.com")
        _refuse_on(cache, 2, "older@acme.com")

        assert self._tell() == ToldSignups(sent=1)
        assert sent == ["older@acme.com"]

    def test_one_run_sends_a_bounded_number(
        self, cache: FakeCache, sent: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(signups, "_MAX_EMAILS_PER_RUN", 2)
        for user_email in ["a@acme.com", "b@acme.com", "c@acme.com"]:
            _refuse_on(cache, 1, user_email)

        assert self._tell() == ToldSignups(sent=2)
        assert self._tell() == ToldSignups(sent=1)
        assert len(sent) == 3

    @pytest.mark.parametrize(("admitted", "told"), [(CAP, 0), (CAP - 1, 1)])
    def test_tells_no_more_than_today_has_room_for(
        self, cache: FakeCache, sent: list[str], admitted: int, told: int
    ) -> None:
        _admit_today(cache, admitted)
        for user_email in ["a@acme.com", "b@acme.com"]:
            _refuse_on(cache, 1, user_email)

        assert self._tell() == ToldSignups(sent=told)
        assert len(sent) == told
        assert len(_refused(cache, 1)) == 2 - told

    def test_stops_when_sign_ups_fill_today_during_the_run(
        self, cache: FakeCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            signups, "send_lifecycle_email", lambda *_: _admit_today(cache, CAP)
        )
        for user_email in ["a@acme.com", "b@acme.com"]:
            _refuse_on(cache, 1, user_email)

        assert self._tell() == ToldSignups(sent=1)
        assert len(_refused(cache, 1)) == 1

    @pytest.mark.usefixtures("sent")
    def test_stops_at_the_deadline(self, cache: FakeCache) -> None:
        _refuse_on(cache, 1, "one@acme.com")

        assert tell_refused_signups(deadline=monotonic() - 1) == ToldSignups()
        assert _refused(cache, 1) == {b"one@acme.com"}

    def test_the_deadline_also_stops_the_scan_past_waiting_addresses(
        self, cache: FakeCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for n in range(3):
            _refuse_on(cache, 1, f"waiting{n}@acme.com")
        exists = MagicMock(wraps=cache.exists)
        monkeypatch.setattr(cache, "exists", exists)

        tell_refused_signups(deadline=monotonic() - 1)

        exists.assert_not_called()

    def test_a_failed_send_stays_for_the_next_run(
        self, cache: FakeCache, failing: MagicMock
    ) -> None:
        _refuse_on(cache, 1, "one@acme.com")

        told = self._tell()

        assert (told.sent, told.failed) == (0, 1)
        assert told.last_error == repr(failing.side_effect)
        assert _refused(cache, 1) == {b"one@acme.com"}

    def test_stops_after_failures_in_a_row(
        self, cache: FakeCache, failing: MagicMock
    ) -> None:
        for number in range(signups._MAX_FAILURES_IN_A_ROW + 2):
            _refuse_on(cache, 1, f"p{number}@acme.com")

        told = self._tell()

        assert told.failed == signups._MAX_FAILURES_IN_A_ROW
        assert failing.call_count == signups._MAX_FAILURES_IN_A_ROW

    def test_an_address_refused_on_two_days_gets_one_email(
        self, cache: FakeCache, sent: list[str]
    ) -> None:
        _refuse_on(cache, 1, "twice@acme.com")
        _refuse_on(cache, 2, "twice@acme.com")

        assert self._tell() == ToldSignups(sent=1)

        assert sent == ["twice@acme.com"]
        assert _refused(cache, 1) == set()
        assert _refused(cache, 2) == set()

    def test_a_failed_address_waits_so_the_next_one_gets_its_turn(
        self, cache: FakeCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(signups, "_MAX_FAILURES_IN_A_ROW", 1)
        attempts: list[str] = []

        def send(user_email: str, _email: object) -> None:
            attempts.append(user_email)
            if user_email == "broken@acme.com":
                raise ConnectionError("rejected")

        monkeypatch.setattr(signups, "send_lifecycle_email", send)
        _refuse_on(cache, 2, "broken@acme.com")
        _refuse_on(cache, 1, "fine@acme.com")

        assert self._tell().failed == 1
        assert self._tell() == ToldSignups(sent=1)

        assert attempts == ["broken@acme.com", "fine@acme.com"]
        assert _refused(cache, 2) == {b"broken@acme.com"}

    def test_addresses_waiting_to_be_retried_do_not_use_up_the_run(
        self, cache: FakeCache, sent: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(signups, "_MAX_EMAILS_PER_RUN", 2)
        for n in range(3):
            waiting = f"waiting{n}@acme.com"
            _refuse_on(cache, 2, waiting)
            cache.set(signups._retry_after_key(waiting.encode()), "1", ex=3600)
        _refuse_on(cache, 1, "fine@acme.com")

        assert self._tell() == ToldSignups(sent=1)

        assert sent == ["fine@acme.com"]
