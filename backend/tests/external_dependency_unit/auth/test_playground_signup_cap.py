"""The playground's sign-up cap against the real shared cache: sign-ups that
arrive together never pass it."""

import asyncio
from collections.abc import Iterator
from uuid import uuid4

import pytest

from ee.onyx.server.tenants import signup_cap
from ee.onyx.server.tenants.models import PlaygroundEmail
from ee.onyx.server.tenants.signup_cap import playground_signup_slot
from onyx.cache.factory import get_shared_cache_backend
from onyx.error_handling.exceptions import OnyxError

CAP = 10
ARRIVALS = 20


@pytest.fixture
def day(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A day of its own, so the test never meets real sign-ups in the cache."""
    test_day = f"test-{uuid4().hex}"
    monkeypatch.setattr(signup_cap, "_utc_day", lambda _now: test_day)
    monkeypatch.setattr(signup_cap, "PLAYGROUND_DAILY_SIGNUP_CAP", CAP)
    monkeypatch.setattr(signup_cap, "EMAIL_CONFIGURED", True)
    monkeypatch.setattr(signup_cap, "IS_PLAYGROUND", True)
    yield test_day
    cache = get_shared_cache_backend()
    cache.delete(signup_cap._admissions_key(test_day))
    cache.set_replace(signup_cap._refused_key(test_day), [])
    cache.delete_prefix(f"playground_refusal_emailed:{test_day}:")


@pytest.fixture
def refusal_emails(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    def record(user_email: str, _email: PlaygroundEmail) -> None:
        sent.append(user_email)

    monkeypatch.setattr(signup_cap, "send_playground_email", record)
    return sent


def _admitted(day: str) -> int:
    return int(get_shared_cache_backend().get(signup_cap._admissions_key(day)) or 0)


@pytest.mark.asyncio
async def test_sign_ups_that_arrive_together_never_pass_the_cap(
    day: str, refusal_emails: list[str]
) -> None:
    admitted: list[int] = []
    refused: list[int] = []
    # Holds every admitted sign-up inside its slot, as a running build does,
    # until all of them have arrived.
    everyone_arrived = asyncio.Event()

    def note_arrival() -> None:
        if len(admitted) + len(refused) == ARRIVALS:
            everyone_arrived.set()

    async def sign_up(number: int) -> None:
        try:
            async with playground_signup_slot(f"person{number}@acme.com"):
                admitted.append(number)
                note_arrival()
                await everyone_arrived.wait()
        except OnyxError:
            refused.append(number)
            note_arrival()

    await asyncio.wait_for(
        asyncio.gather(*(sign_up(number) for number in range(ARRIVALS))),
        # Only guards against a hang; a cold cache connection can take seconds.
        timeout=120,
    )

    assert len(admitted) == CAP
    assert len(refused) == ARRIVALS - CAP
    assert _admitted(day) == CAP
    assert sorted(refusal_emails) == sorted(
        f"person{number}@acme.com" for number in refused
    )


@pytest.mark.asyncio
async def test_one_address_refused_twice_at_once_gets_one_email(
    day: str, refusal_emails: list[str]
) -> None:
    get_shared_cache_backend().set(signup_cap._admissions_key(day), CAP)

    async def sign_up() -> None:
        with pytest.raises(OnyxError):
            async with playground_signup_slot("again@acme.com"):
                pass

    await asyncio.gather(*(sign_up() for _ in range(5)))

    assert refusal_emails == ["again@acme.com"]
