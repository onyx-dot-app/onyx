"""Sandbox run time metering against Redis and Postgres: each interval counts
once per instance, also when passes race, and lands in the tenant's
`SANDBOX_SECONDS` usage."""

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.cache.factory import get_shared_cache_backend
from onyx.db.usage import UsageType, current_calendar_period, get_usage
from onyx.microvm.models import HarnessBackend, NodeStateReport, ReportedVm, VmState
from onyx.server.features.sandbox import usage_metering
from onyx.server.features.sandbox.usage_metering import (
    FIRST_INTERVAL_MAX_SECONDS,
    RunningSandbox,
    meter_node_report,
    meter_running_sandboxes,
)
from tests.external_dependency_unit.microvm.conftest import TENANT_ID


@pytest.fixture
def instance_key() -> Generator[str, None, None]:
    key = f"test-{uuid4().hex}"
    yield key
    get_shared_cache_backend().delete_prefix(f"{usage_metering._MARK_PREFIX}")


def _usage(db_session: Session, now: datetime) -> float:
    db_session.expire_all()
    return get_usage(
        db_session, UsageType.SANDBOX_SECONDS, current_calendar_period(now)
    )


def test_each_interval_counts_once(db_session: Session, instance_key: str) -> None:
    now = datetime.now(UTC)
    before = _usage(db_session, now)
    sandboxes = [
        RunningSandbox(
            tenant_id=TENANT_ID,
            instance_key=f"{instance_key}-{i}",
            started_at=now - timedelta(seconds=30),
        )
        for i in range(2)
    ]

    first = meter_running_sandboxes(HarnessBackend.FIRECRACKER, sandboxes, now)
    assert first == {TENANT_ID: pytest.approx(60)}
    # The same pass again (another replica with the same report) adds nothing.
    assert meter_running_sandboxes(HarnessBackend.FIRECRACKER, sandboxes, now) == {}
    later = now + timedelta(seconds=20)
    second = meter_running_sandboxes(HarnessBackend.FIRECRACKER, sandboxes, later)
    assert second == {TENANT_ID: pytest.approx(40)}

    assert _usage(db_session, now) - before == pytest.approx(100)


def test_racing_passes_claim_an_interval_once(
    db_session: Session,
    instance_key: str,
) -> None:
    now = datetime.now(UTC)
    sandbox = RunningSandbox(
        tenant_id=TENANT_ID,
        instance_key=instance_key,
        started_at=now - timedelta(seconds=10),
    )
    meter_running_sandboxes(HarnessBackend.CONTAINER, [sandbox], now)
    before = _usage(db_session, now)

    later = now + timedelta(seconds=25)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda _: meter_running_sandboxes(
                    HarnessBackend.CONTAINER, [sandbox], later
                ),
                range(8),
            )
        )

    assert sum(r.get(TENANT_ID, 0.0) for r in results) == pytest.approx(25)
    assert _usage(db_session, now) - before == pytest.approx(25)


def test_first_interval_is_capped(
    db_session: Session,  # noqa: ARG001 - initializes SqlEngine
    instance_key: str,
) -> None:
    """An instance with no mark (first pass, or a lost mark) counts from its
    start, at most the cap, so a lost mark never counts a long run twice."""
    now = datetime.now(UTC)
    sandbox = RunningSandbox(
        tenant_id=TENANT_ID,
        instance_key=instance_key,
        started_at=now - timedelta(days=2),
    )
    recorded = meter_running_sandboxes(HarnessBackend.FIRECRACKER, [sandbox], now)
    assert recorded == {TENANT_ID: pytest.approx(FIRST_INTERVAL_MAX_SECONDS)}


def test_node_report_meters_only_live_vms_of_valid_tenants(
    db_session: Session,  # noqa: ARG001 - initializes SqlEngine
    instance_key: str,
) -> None:
    now = datetime.now(UTC)
    started = now - timedelta(seconds=15)

    def vm(state: VmState, tenant_id: str = TENANT_ID) -> ReportedVm:
        return ReportedVm(
            sandbox_id=str(uuid4()),
            tenant_id=tenant_id,
            attempt=1,
            generation=1,
            state=state,
            template="t",
            vcpus=2,
            mem_mib=512,
            scratch_gib=4,
            pid=1,
            started_at=started,
        )

    report = NodeStateReport(
        node_id=instance_key,
        vms=[
            vm(VmState.RUNNING),
            vm(VmState.STARTING),
            vm(VmState.EXITED),
            vm(VmState.RUNNING, tenant_id=""),
        ],
    )
    assert meter_node_report(report, now) == {TENANT_ID: pytest.approx(30)}
