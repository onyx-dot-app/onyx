"""External-dependency unit tests for the license metadata cache.

Runs `update_license_cache` and `get_cached_license_metadata` end-to-end
against real Redis. The cache singleton + 24h TTL + tier round-trip are
what makes a license re-upload reflect immediately in `get_tier()` — verified
manually during BUSINESS → ENTERPRISE → BUSINESS lifecycle testing.
"""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from ee.onyx.db.license import (
    _LICENSE_CACHE_LOCK_KEY,
    LICENSE_CACHE_TTL_SECONDS,
    LICENSE_METADATA_KEY,
    get_cached_license_metadata,
    refresh_license_cache,
    update_license_cache,
)
from ee.onyx.server.license.models import (
    CustomerTier,
    LicensePayload,
    LicenseSource,
    PlanType,
)
from onyx.cache.factory import get_cache_backend
from onyx.redis.redis_pool import get_redis_client
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE


@pytest.fixture(autouse=True)
def _setup(
    db_session: Session,  # noqa: ARG001 — fixture requested only for its side-effect (SQL engine init); pytest binds by name
    tenant_context: None,  # noqa: ARG001 — fixture requested only for its side-effect (tenant contextvar); pytest binds by name
) -> Generator[None, None, None]:
    """Per-test setup:

    - `db_session` (from parent conftest) initializes the SQL engine —
      `update_license_cache` calls `get_used_seats` which needs the engine.
    - `tenant_context` (from parent conftest) sets the tenant contextvar so
      the implicit `get_session_with_current_tenant()` inside `get_used_seats`
      resolves to the test tenant.
    - We wipe the license cache before and after each test for isolation.
    """
    redis_client = get_redis_client(tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    redis_client.delete(LICENSE_METADATA_KEY)
    yield
    redis_client.delete(LICENSE_METADATA_KEY)


def _payload(
    customer_tier: CustomerTier | None = CustomerTier.ENTERPRISE,
    stripe_customer_id: str | None = None,
) -> LicensePayload:
    """Build a minimal valid LicensePayload for cache round-trips.

    stripe_customer_id drives the derived source, so pass it to exercise
    AUTO_FETCH and omit it for MANUAL_UPLOAD.
    """
    now = datetime.now(timezone.utc)
    return LicensePayload(
        version="1.0",
        tenant_id="tenant_test_cache",
        organization_name="Cache Test Org",
        issued_at=now,
        expires_at=now + timedelta(days=365),
        seats=100,
        plan_type=PlanType.ANNUAL,
        customer_tier=customer_tier,
        stripe_customer_id=stripe_customer_id,
    )


def test_writes_under_expected_key() -> None:
    """The cache layer writes to the documented LICENSE_METADATA_KEY."""
    update_license_cache(_payload(), tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    redis_client = get_redis_client(tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    assert redis_client.exists(LICENSE_METADATA_KEY) == 1


def test_sets_24h_ttl() -> None:
    """The cache entry expires after LICENSE_CACHE_TTL_SECONDS (24h)."""
    update_license_cache(_payload(), tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    redis_client = get_redis_client(tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    ttl = redis_client.ttl(LICENSE_METADATA_KEY)
    assert LICENSE_CACHE_TTL_SECONDS - 10 <= ttl <= LICENSE_CACHE_TTL_SECONDS


def test_round_trip_preserves_tier_and_source() -> None:
    """Cached metadata round-trips customer_tier and source unchanged."""
    update_license_cache(
        _payload(CustomerTier.BUSINESS, stripe_customer_id="cus_round_trip"),
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
    )
    metadata = get_cached_license_metadata(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    )
    assert metadata is not None
    assert metadata.customer_tier == CustomerTier.BUSINESS
    assert metadata.source == LicenseSource.AUTO_FETCH


def test_singleton_subsequent_write_overwrites() -> None:
    """Re-upload replaces the cached entry; no accumulation. Makes live
    tier flips (BUSINESS↔ENTERPRISE) reactive within a single request."""
    update_license_cache(
        _payload(CustomerTier.BUSINESS),
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
    )
    update_license_cache(
        _payload(CustomerTier.ENTERPRISE, stripe_customer_id="cus_overwrite"),
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
    )
    metadata = get_cached_license_metadata(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    )
    assert metadata is not None
    assert metadata.customer_tier == CustomerTier.ENTERPRISE
    assert metadata.source == LicenseSource.AUTO_FETCH


def test_legacy_payload_keeps_customer_tier_none_through_cache() -> None:
    """Back-compat: a legacy payload with customer_tier=None survives the
    cache round trip with the field still None. tier_from_license_metadata
    then translates that None to Tier.ENTERPRISE at the resolver layer
    (covered in the unit test for the resolver)."""
    update_license_cache(
        _payload(customer_tier=None),
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
    )
    metadata = get_cached_license_metadata(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    )
    assert metadata is not None
    assert metadata.customer_tier is None


@pytest.mark.parametrize("contended", [False, True])
def test_a_refresh_uses_only_the_connection_of_its_session(
    db_session: Session, contended: bool
) -> None:
    """Automations that start together refresh a cold cache together. If each one
    needs one more connection to count the seats, they wait for each other until
    the pool timeout."""
    engine = db_session.connection().engine
    opened: list[object] = []

    def record(dbapi_connection: object, *_: object) -> None:
        opened.append(dbapi_connection)

    lock = get_cache_backend().lock(_LICENSE_CACHE_LOCK_KEY, timeout=30)
    if contended:
        assert lock.acquire(blocking=False)
    event.listen(engine, "checkout", record)
    try:
        with (
            patch("ee.onyx.db.license.get_license", return_value=MagicMock()),
            patch(
                "ee.onyx.utils.license.verify_license_signature",
                return_value=_payload(),
            ),
        ):
            metadata = refresh_license_cache(db_session)
    finally:
        event.remove(engine, "checkout", record)
        if contended:
            lock.release()
    assert metadata is not None
    assert (get_cached_license_metadata() is None) == contended
    assert opened == []
