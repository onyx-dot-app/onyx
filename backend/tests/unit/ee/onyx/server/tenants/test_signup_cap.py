"""The playground's daily sign-up cap: each new tenant takes a slot, and a
sign-up past the cap is refused."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from ee.onyx.server.tenants import signup_cap
from ee.onyx.server.tenants.signup_cap import (
    PLAYGROUND_SIGNUP_FULL_CODE,
    admitted_today,
    playground_signup_slot,
)
from onyx.error_handling.exceptions import OnyxError
from tests.unit.fakes import FakeCache

CAP = 2


def _day(days_back: int = 0) -> str:
    return signup_cap.utc_day(datetime.now(timezone.utc) - timedelta(days=days_back))


def _admitted(cache: FakeCache, days_back: int = 0) -> int:
    return int(cache.get(signup_cap._admissions_key(_day(days_back))) or b"0")


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch) -> FakeCache:
    fake = FakeCache()
    monkeypatch.setattr(signup_cap, "get_shared_cache_backend", lambda: fake)
    monkeypatch.setattr(signup_cap, "PLAYGROUND_DAILY_SIGNUP_CAP", CAP)
    monkeypatch.setattr(signup_cap, "IS_PLAYGROUND", True)
    return fake


async def _sign_up() -> None:
    async with playground_signup_slot():
        pass


class TestSignupSlot:
    @pytest.mark.asyncio
    async def test_a_sign_up_under_the_cap_keeps_its_slot(
        self, cache: FakeCache
    ) -> None:
        await _sign_up()
        await _sign_up()

        assert _admitted(cache) == CAP

    @pytest.mark.asyncio
    async def test_past_the_cap_it_refuses(self, cache: FakeCache) -> None:
        await _sign_up()
        await _sign_up()

        for _ in range(2):
            with pytest.raises(OnyxError) as refusal:
                await _sign_up()
            assert refusal.value.detail == PLAYGROUND_SIGNUP_FULL_CODE

        assert _admitted(cache) == CAP

    @pytest.mark.asyncio
    async def test_a_refusal_calls_on_refused_once(self, cache: FakeCache) -> None:
        on_refused = AsyncMock()
        for _ in range(CAP):
            async with playground_signup_slot(on_refused=on_refused):
                pass
        on_refused.assert_not_called()

        with pytest.raises(OnyxError):
            async with playground_signup_slot(on_refused=on_refused):
                pass

        on_refused.assert_awaited_once_with()
        assert admitted_today(cache) == CAP

    @pytest.mark.asyncio
    async def test_a_failed_sign_up_gives_its_slot_back(self, cache: FakeCache) -> None:
        with pytest.raises(RuntimeError):
            async with playground_signup_slot():
                raise RuntimeError("build failed")

        assert _admitted(cache) == 0
        await _sign_up()
        await _sign_up()
        assert _admitted(cache) == CAP

    @pytest.mark.asyncio
    async def test_each_day_has_its_own_slots(self, cache: FakeCache) -> None:
        cache.set(signup_cap._admissions_key(_day(1)), CAP)

        await _sign_up()

        assert _admitted(cache) == 1

    @pytest.mark.asyncio
    async def test_a_cache_that_does_not_answer_lets_the_sign_up_in(
        self, cache: FakeCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(_key: str, ex: int | None = None) -> int:  # noqa: ARG001
            raise ConnectionError("cache down")

        monkeypatch.setattr(cache, "incr", broken)
        cache.set(signup_cap._admissions_key(_day()), CAP)

        with pytest.raises(RuntimeError):
            async with playground_signup_slot():
                raise RuntimeError("build failed")

        # Nothing was taken, so nothing is given back.
        assert _admitted(cache) == CAP

    @pytest.mark.asyncio
    async def test_other_deployments_take_no_slot(
        self, cache: FakeCache, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(signup_cap, "IS_PLAYGROUND", False)
        cache.set(signup_cap._admissions_key(_day()), CAP)

        await _sign_up()

        assert _admitted(cache) == CAP
