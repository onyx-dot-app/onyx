"""The license middleware on a deployment with no license, against real Redis.

The license row is a stand-in, because the shared test database can hold a real
license that a test must not delete.
"""

import asyncio
import threading
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
import pytest
from redis.exceptions import RedisError
from sqlalchemy.orm import Session
from starlette.responses import Response

from ee.onyx.db.license import (
    _LICENSE_CACHE_LOCK_KEY,
    CachedLicense,
    get_license_metadata,
    invalidate_license_cache,
    read_license_cache,
    refresh_license_cache,
)
from ee.onyx.server.license.models import LicensePayload, PlanType
from ee.onyx.server.middleware.license_enforcement import license_enforcement_middleware
from ee.onyx.utils.license import publish_license_cache
from onyx.cache.factory import get_cache_backend
from onyx.db.models import License


class _StoredLicense:
    """Replaces the license row and records which thread reads it."""

    def __init__(self) -> None:
        self.payload: LicensePayload | None = None
        self.reader_threads: list[int] = []
        self.hold_first_read = False
        self._second_read = threading.Event()

    def get(self, _db_session: Session) -> License | None:
        self.reader_threads.append(threading.get_ident())
        if len(self.reader_threads) > 1:
            self._second_read.set()
        elif self.hold_first_read:
            # The rest of the burst arrives while the first read is open.
            self._second_read.wait(timeout=0.5)
        return License(license_data="blob") if self.payload else None


def _payload(seats: int, expired: bool = False) -> LicensePayload:
    now = datetime.now(timezone.utc)
    return LicensePayload(
        version="1.0",
        tenant_id="tenant_no_license_test",
        organization_name="No License Test Org",
        issued_at=now - timedelta(days=400),
        expires_at=now + timedelta(days=-100 if expired else 300),
        seats=seats,
        plan_type=PlanType.ANNUAL,
    )


@pytest.fixture
def stored(
    db_session: Session,  # noqa: ARG001 - starts the SQL engine
    tenant_context: None,  # noqa: ARG001
) -> Generator[_StoredLicense, None, None]:
    row = _StoredLicense()
    invalidate_license_cache()
    with (
        patch("ee.onyx.db.license.get_license", row.get),
        patch("ee.onyx.db.license.get_used_seats", return_value=5),
        patch(
            "ee.onyx.utils.license.verify_license_signature",
            side_effect=lambda _: row.payload,
        ),
        patch(
            "ee.onyx.server.middleware.license_enforcement.maybe_schedule_license_reclaim"
        ),
    ):
        yield row
    invalidate_license_cache()


async def _get(count: int = 1) -> list[int]:
    app = license_enforcement_middleware(Response(status_code=200), MagicMock())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        responses = await asyncio.gather(
            *(client.get("/persona") for _ in range(count))
        )
    return [response.status_code for response in responses]


@pytest.mark.asyncio
async def test_requests_share_one_database_read_off_the_event_loop(
    stored: _StoredLicense,
) -> None:
    stored.hold_first_read = True
    assert await _get(count=30) == [200] * 30
    assert await _get() == [200]

    assert len(stored.reader_threads) == 1
    assert threading.get_ident() not in stored.reader_threads


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload, status",
    [
        pytest.param(_payload(seats=10), 200, id="valid"),
        pytest.param(_payload(seats=1), 402, id="over-the-seat-limit"),
        pytest.param(_payload(seats=10, expired=True), 402, id="expired"),
    ],
)
async def test_a_stored_license_applies_to_the_next_request(
    stored: _StoredLicense,
    db_session: Session,
    payload: LicensePayload,
    status: int,
) -> None:
    assert await _get() == [200]
    assert read_license_cache() == CachedLicense(metadata=None)

    stored.payload = payload
    publish_license_cache(db_session)

    cached = read_license_cache()
    assert cached and cached.metadata and cached.metadata.seats == payload.seats
    assert await _get() == [status]


def test_a_publish_without_the_lock_drops_the_no_license_answer(
    stored: _StoredLicense, db_session: Session
) -> None:
    refresh_license_cache(db_session)
    stored.payload = _payload(seats=10)

    with get_cache_backend().lock(_LICENSE_CACHE_LOCK_KEY, timeout=30):
        assert refresh_license_cache(db_session) is not None

    assert read_license_cache() is None


def test_a_cache_outage_still_serves_the_stored_license(
    stored: _StoredLicense, db_session: Session
) -> None:
    stored.payload = _payload(seats=10)

    with patch("ee.onyx.db.license.get_cache_backend") as mock_get_cache:
        backend = mock_get_cache.return_value
        backend.lock.side_effect = RedisError("down")
        backend.delete_if_value.side_effect = RedisError("down")
        metadata = refresh_license_cache(db_session)

    assert metadata and metadata.seats == 10


def test_seat_checks_do_not_trust_the_no_license_answer(
    stored: _StoredLicense, db_session: Session
) -> None:
    refresh_license_cache(db_session)
    stored.payload = _payload(seats=10)

    metadata = get_license_metadata(db_session)

    assert metadata and metadata.seats == 10
