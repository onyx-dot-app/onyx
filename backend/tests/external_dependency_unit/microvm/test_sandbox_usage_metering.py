"""Sandbox run time metering against Redis and Postgres: each interval counts
once per instance, also when passes race, and lands in the tenant's
`SANDBOX_SECONDS` usage."""

import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from onyx.cache.factory import get_cache_backend, get_shared_cache_backend
from onyx.microvm.models import HarnessBackend, NodeStateReport, ReportedVm, VmState
from onyx.server.features.sandbox.container.harness_sandbox import (
    ContainerHarnessSandbox,
)
from onyx.server.features.sandbox.container.models import (
    ContainerRecord,
    ContainerRuntimeKind,
    ContainerSpec,
    ContainerState,
    DaemonCredentials,
    RuntimeContainer,
)
from onyx.server.features.sandbox.container.runtime import ContainerRuntime
from onyx.server.features.sandbox.container.state import (
    clear_container_record,
    set_container_record,
)
from onyx.server.features.sandbox.models import RunningSandbox
from onyx.server.features.sandbox.usage_metering import (
    FIRST_INTERVAL_MAX_SECONDS,
    meter_node_report,
    meter_running_sandboxes,
    metering_mark_key,
)
from tests.external_dependency_unit.conftest import SandboxSecondsDelta
from tests.external_dependency_unit.microvm.conftest import TENANT_ID


@pytest.fixture
def instance_key() -> Generator[str, None, None]:
    """An instance key prefix; the marks of every key that starts with it are
    deleted afterwards."""
    key = f"test-{uuid4().hex}"
    yield key
    for backend in HarnessBackend:
        get_shared_cache_backend().delete_prefix(
            metering_mark_key(backend, TENANT_ID, key)
        )


def test_each_interval_counts_once(
    sandbox_seconds_delta: SandboxSecondsDelta, instance_key: str
) -> None:
    now = datetime.now(UTC)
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

    assert sandbox_seconds_delta() == pytest.approx(100)


def test_racing_passes_claim_an_interval_once(
    sandbox_seconds_delta: SandboxSecondsDelta, instance_key: str
) -> None:
    now = datetime.now(UTC)
    sandbox = RunningSandbox(
        tenant_id=TENANT_ID,
        instance_key=instance_key,
        started_at=now - timedelta(seconds=10),
    )
    meter_running_sandboxes(HarnessBackend.CONTAINER, [sandbox], now)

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
    assert sandbox_seconds_delta() == pytest.approx(35)


def test_first_interval_is_capped(
    sandbox_seconds_delta: SandboxSecondsDelta, instance_key: str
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
    assert sandbox_seconds_delta() == pytest.approx(FIRST_INTERVAL_MAX_SECONDS)


def test_node_report_meters_only_live_vms_of_valid_tenants(
    sandbox_seconds_delta: SandboxSecondsDelta, instance_key: str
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
    assert sandbox_seconds_delta() == pytest.approx(30)


class _ListedRuntime(ContainerRuntime):
    """Lists fixed containers; the sweep calls nothing else here."""

    kind = ContainerRuntimeKind.DOCKER

    def __init__(self, containers: list[RuntimeContainer]) -> None:
        self._containers = containers

    @property
    def egress_proxy_address(self) -> str:
        return "proxy:3128"

    def prepare(self) -> None:
        pass

    def create(
        self, spec: ContainerSpec, credentials: DaemonCredentials, deadline: float
    ) -> str:
        raise NotImplementedError

    def inspect(self, name: str) -> RuntimeContainer | None:
        return next((c for c in self._containers if c.name == name), None)

    def delete(self, name: str) -> None:
        raise NotImplementedError

    def list_containers(self, deadline: float) -> list[RuntimeContainer]:  # noqa: ARG002
        return self._containers


def test_the_sweep_meters_containers_from_their_start_not_their_creation(
    sandbox_seconds_delta: SandboxSecondsDelta, instance_key: str
) -> None:
    """A pod exists long before it runs (scheduling, image pull). The sweep
    counts from when its process started, and not at all before then."""
    now = datetime.now(UTC)
    tenant_cache = get_cache_backend(tenant_id=TENANT_ID)
    started = uuid4()
    pending = uuid4()
    containers = [
        RuntimeContainer(
            name=f"{instance_key}-{sandbox_id}",
            tenant_id=TENANT_ID,
            sandbox_id=sandbox_id,
            attempt=1,
            state=ContainerState.RUNNING,
            address=None,
            created_at=now - timedelta(minutes=10),
            started_at=started_at,
        )
        for sandbox_id, started_at in (
            (started, now - timedelta(seconds=60)),
            (pending, None),
        )
    ]
    for container in containers:
        if container.sandbox_id is None:
            raise RuntimeError("test containers name their sandbox")
        set_container_record(
            tenant_cache,
            container.sandbox_id,
            ContainerRecord(
                runtime=ContainerRuntimeKind.DOCKER,
                name=container.name,
                address="127.0.0.1:1",
                attempt=1,
                generation=1,
                cert_pem="",
                last_active=int(time.time()),
            ),
        )
    sandbox = ContainerHarnessSandbox(
        runtime=_ListedRuntime(containers), archives=None, orphan_grace_seconds=0
    )
    try:
        sandbox.sweep(time.monotonic() + 30)
    finally:
        for container in containers:
            if container.sandbox_id is not None:
                clear_container_record(tenant_cache, container.sandbox_id)

    assert 60 <= sandbox_seconds_delta() < 90
