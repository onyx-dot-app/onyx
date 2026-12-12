"""The playground's daily sign-up cap: each new tenant takes a slot, a sign-up
past the cap is refused, and the emails around both."""

from datetime import datetime, timedelta, timezone
from time import monotonic

import pytest

from ee.onyx.server.tenants import signup_cap
from ee.onyx.server.tenants.models import PlaygroundEmail
from ee.onyx.server.tenants.playground_emails import (
    PLAYGROUND_READY_EMAIL,
    PLAYGROUND_SIGNUP_FULL_EMAIL,
    PLAYGROUND_SIGNUPS_OPEN_EMAIL,
)
from ee.onyx.server.tenants.signup_cap import (
    PLAYGROUND_SIGNUP_FULL_CODE,
    playground_signup_slot,
    send_email_quietly,
    tell_refused_signups,
)
from onyx.error_handling.exceptions import OnyxError
from tests.unit.fakes import FakeCache

CAP = 2


def _day(days_back: int = 0) -> str:
    return signup_cap._utc_day(datetime.now(timezone.utc) - timedelta(days=days_back))


def _admitted(cache: FakeCache, days_back: int = 0) -> int:
    return int(cache.get(signup_cap._admissions_key(_day(days_back))) or b"0")


def _refused(cache: FakeCache, days_back: int = 0) -> set[bytes]:
    return cache.sets.get(signup_cap._refused_key(_day(days_back)), set())


def _refuse_on(cache: FakeCache, days_back: int, user_email: str) -> None:
    cache.set_add(signup_cap._refused_key(_day(days_back)), user_email)


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch) -> FakeCache:
    fake = FakeCache()
    monkeypatch.setattr(signup_cap, "get_shared_cache_backend", lambda: fake)
    monkeypatch.setattr(signup_cap, "PLAYGROUND_DAILY_SIGNUP_CAP", CAP)
    monkeypatch.setattr(signup_cap, "IS_PLAYGROUND", True)
    monkeypatch.setattr(signup_cap, "EMAIL_CONFIGURED", True)
    return fake


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Each email the module sends, as (address, subject)."""
    emails: list[tuple[str, str]] = []

    def record(user_email: str, email: PlaygroundEmail) -> None:
        emails.append((user_email, email.subject))

    monkeypatch.setattr(signup_cap, "send_playground_email", record)
    return emails


@pytest.fixture
def failing_sender(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_user_email: str, _email: PlaygroundEmail) -> None:
        raise ConnectionError("smtp down")

    monkeypatch.setattr(signup_cap, "send_playground_email", broken)


def _tell() -> tuple[int, int]:
    return tell_refused_signups(deadline=monotonic() + 60)


async def _sign_up(user_email: str) -> None:
    async with playground_signup_slot(user_email):
        pass


class TestSignupSlot:
    @pytest.mark.asyncio
    async def test_a_sign_up_under_the_cap_keeps_its_slot(
        self, cache: FakeCache, sent: list[tuple[str, str]]
    ) -> None:
        await _sign_up("a@acme.com")
        await _sign_up("b@acme.com")

        assert _admitted(cache) == CAP
        assert sent == []

    @pytest.mark.asyncio
    async def test_past_the_cap_it_refuses_and_emails_once_a_day(
        self, cache: FakeCache, sent: list[tuple[str, str]]
    ) -> None:
        await _sign_up("a@acme.com")
        await _sign_up("b@acme.com")

        for _ in range(2):
            with pytest.raises(OnyxError) as refusal:
                await _sign_up("c@acme.com")
            assert refusal.value.detail == PLAYGROUND_SIGNUP_FULL_CODE

        assert _admitted(cache) == CAP
        assert _refused(cache) == {b"c@acme.com"}
        assert sent == [("c@acme.com", PLAYGROUND_SIGNUP_FULL_EMAIL.subject)]

    @pytest.mark.asyncio
    async def test_a_failed_sign_up_gives_its_slot_back(
        self, cache: FakeCache, sent: list[tuple[str, str]]
    ) -> None:
        with pytest.raises(RuntimeError):
            async with playground_signup_slot("a@acme.com"):
                raise RuntimeError("build failed")

        assert _admitted(cache) == 0
        await _sign_up("b@acme.com")
        await _sign_up("c@acme.com")
        assert _admitted(cache) == CAP
        assert sent == []

    @pytest.mark.asyncio
    async def test_each_day_has_its_own_slots(
        self, cache: FakeCache, sent: list[tuple[str, str]]
    ) -> None:
        cache.set(signup_cap._admissions_key(_day(1)), CAP)

        await _sign_up("a@acme.com")

        assert _admitted(cache) == 1
        assert sent == []

    @pytest.mark.asyncio
    async def test_a_refusal_yesterday_gives_no_priority_today(
        self, cache: FakeCache, sent: list[tuple[str, str]]
    ) -> None:
        _refuse_on(cache, 1, "c@acme.com")
        await _sign_up("a@acme.com")
        await _sign_up("b@acme.com")

        with pytest.raises(OnyxError):
            await _sign_up("c@acme.com")

        assert sent == [("c@acme.com", PLAYGROUND_SIGNUP_FULL_EMAIL.subject)]

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("cache", "failing_sender")
    async def test_a_failed_email_still_refuses(self) -> None:
        await _sign_up("a@acme.com")
        await _sign_up("b@acme.com")

        with pytest.raises(OnyxError) as refusal:
            await _sign_up("c@acme.com")

        assert refusal.value.detail == PLAYGROUND_SIGNUP_FULL_CODE

    @pytest.mark.asyncio
    async def test_a_cache_that_does_not_answer_lets_the_sign_up_in(
        self, cache: FakeCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(_key: str, ex: int | None = None) -> int:  # noqa: ARG001
            raise ConnectionError("cache down")

        monkeypatch.setattr(cache, "incr", broken)
        cache.set(signup_cap._admissions_key(_day()), CAP)

        with pytest.raises(RuntimeError):
            async with playground_signup_slot("a@acme.com"):
                raise RuntimeError("build failed")

        # Nothing was taken, so nothing is given back.
        assert _admitted(cache) == CAP

    @pytest.mark.asyncio
    async def test_other_deployments_take_no_slot(
        self, cache: FakeCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(signup_cap, "IS_PLAYGROUND", False)
        cache.set(signup_cap._admissions_key(_day()), CAP)

        await _sign_up("a@acme.com")

        assert _admitted(cache) == CAP


class TestTellRefusedSignups:
    def test_tells_the_days_before_today_and_forgets_them(
        self, cache: FakeCache, sent: list[tuple[str, str]]
    ) -> None:
        for days_back, user_email in enumerate(
            ["today@acme.com", "one@acme.com", "two@acme.com", "three@acme.com"]
        ):
            _refuse_on(cache, days_back, user_email)

        assert _tell() == (2, 0)

        assert sorted(sent) == [
            ("one@acme.com", PLAYGROUND_SIGNUPS_OPEN_EMAIL.subject),
            ("two@acme.com", PLAYGROUND_SIGNUPS_OPEN_EMAIL.subject),
        ]
        assert _refused(cache, 1) == set()
        assert _refused(cache, 2) == set()
        assert _refused(cache, 0) == {b"today@acme.com"}
        assert _tell() == (0, 0)

    @pytest.mark.usefixtures("failing_sender")
    def test_a_failed_send_stays_for_the_next_run(self, cache: FakeCache) -> None:
        _refuse_on(cache, 1, "one@acme.com")

        assert _tell() == (0, 1)
        assert _refused(cache, 1) == {b"one@acme.com"}

    def test_one_run_sends_a_bounded_number(
        self,
        cache: FakeCache,
        sent: list[tuple[str, str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(signup_cap, "_MAX_EMAILS_PER_RUN", 2)
        for user_email in ["a@acme.com", "b@acme.com", "c@acme.com"]:
            _refuse_on(cache, 1, user_email)

        assert _tell() == (2, 0)
        assert len(_refused(cache, 1)) == 1
        assert _tell() == (1, 0)
        assert len(sent) == 3

    def test_tells_nobody_while_today_is_full(
        self, cache: FakeCache, sent: list[tuple[str, str]]
    ) -> None:
        cache.set(signup_cap._admissions_key(_day()), CAP)
        _refuse_on(cache, 1, "one@acme.com")

        assert _tell() == (0, 0)
        assert sent == []
        assert _refused(cache, 1) == {b"one@acme.com"}

    def test_tells_no_more_than_today_has_room_for(
        self, cache: FakeCache, sent: list[tuple[str, str]]
    ) -> None:
        cache.set(signup_cap._admissions_key(_day()), CAP - 1)
        for user_email in ["a@acme.com", "b@acme.com"]:
            _refuse_on(cache, 1, user_email)

        assert _tell() == (1, 0)
        assert len(sent) == 1
        assert len(_refused(cache, 1)) == 1

    def test_stops_when_sign_ups_fill_today_during_the_batch(
        self, cache: FakeCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def record_then_fill(_user_email: str, _email: PlaygroundEmail) -> None:
            cache.set(signup_cap._admissions_key(_day()), CAP)

        monkeypatch.setattr(signup_cap, "send_playground_email", record_then_fill)
        for user_email in ["a@acme.com", "b@acme.com"]:
            _refuse_on(cache, 1, user_email)

        assert _tell() == (1, 0)
        assert len(_refused(cache, 1)) == 1

    def test_stops_at_the_deadline(
        self, cache: FakeCache, sent: list[tuple[str, str]]
    ) -> None:
        _refuse_on(cache, 1, "one@acme.com")

        assert tell_refused_signups(deadline=monotonic() - 1) == (0, 0)
        assert sent == []

    def test_tells_the_older_day_first(
        self,
        cache: FakeCache,
        sent: list[tuple[str, str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(signup_cap, "_MAX_EMAILS_PER_RUN", 1)
        _refuse_on(cache, 1, "yesterday@acme.com")
        _refuse_on(cache, 2, "older@acme.com")

        assert _tell() == (1, 0)
        assert sent == [("older@acme.com", PLAYGROUND_SIGNUPS_OPEN_EMAIL.subject)]

    def test_without_an_email_sender_nothing_is_sent(
        self,
        cache: FakeCache,
        sent: list[tuple[str, str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(signup_cap, "EMAIL_CONFIGURED", False)
        _refuse_on(cache, 1, "one@acme.com")

        assert _tell() == (0, 0)
        assert sent == []
        assert _refused(cache, 1) == {b"one@acme.com"}


class TestSendEmailQuietly:
    @pytest.mark.asyncio
    @pytest.mark.usefixtures("cache", "failing_sender")
    async def test_a_failed_send_is_swallowed(self) -> None:
        await send_email_quietly("a@acme.com", PLAYGROUND_READY_EMAIL)

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("cache")
    async def test_without_an_email_sender_nothing_is_sent(
        self, sent: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(signup_cap, "EMAIL_CONFIGURED", False)

        await send_email_quietly("a@acme.com", PLAYGROUND_READY_EMAIL)

        assert sent == []
