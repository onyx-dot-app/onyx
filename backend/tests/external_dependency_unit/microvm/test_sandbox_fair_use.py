"""Fair-use limits on harness sandbox starts, against Redis: per-tenant caps
by tier, the non-paying cluster share, the start check of the Firecracker
backend (with fake host agents) and the idle timeout by tier."""

import time
from collections.abc import Callable, Generator
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend, CacheLockLostError
from onyx.cache.redis_backend import RedisCacheLock
from onyx.microvm import availability
from onyx.microvm.models import HarnessBackend, NodeInfo, TemplateInfo
from onyx.microvm.registry import (
    get_node_registration,
    record_node_info,
    record_node_report,
)
from onyx.server.features.sandbox import fair_use
from onyx.server.features.sandbox.container.models import (
    ContainerRecord,
    ContainerRuntimeKind,
)
from onyx.server.features.sandbox.container.state import (
    clear_container_record,
    set_container_record,
)
from onyx.server.features.sandbox.fair_use import (
    SandboxBusyError,
    is_idle_for_tenant,
    mark_container_seen,
    sandbox_start_admission,
)
from onyx.server.features.sandbox.firecracker.harness_sandbox import (
    FirecrackerHarnessSandbox,
)
from onyx.server.features.sandbox.harness_base import HarnessSandboxError
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    SandboxTier,
    TenantSandboxPlan,
)
from tests.external_dependency_unit.microvm.conftest import (
    TENANT_ID,
    AddNode,
    NewSandboxId,
)
from tests.external_dependency_unit.microvm.fake_agent import InsecureClientFactory

NON_PAYING = TenantSandboxPlan(tier=SandboxTier.NON_PAYING)
CONTAINER = HarnessBackend.CONTAINER

SetPlan = Callable[[str, TenantSandboxPlan], None]
NewTenant = Callable[[], str]
Start = Callable[[str], UUID]


@pytest.fixture
def plans(monkeypatch: pytest.MonkeyPatch) -> Generator[SetPlan, None, None]:
    """Turn the limits on with no Firecracker nodes and no container
    capacity; tenants are paying unless set."""
    shared = fair_use.get_shared_cache_backend()
    shared.delete(fair_use._NON_PAYING_SET_KEY)
    by_tenant: dict[str, TenantSandboxPlan] = {}
    monkeypatch.setattr(fair_use, "SANDBOX_FAIR_USE_LIMITS_ENABLED", True)
    monkeypatch.setattr(fair_use, "HARNESS_SANDBOX_ENABLED", True)
    monkeypatch.setattr(fair_use, "CONTAINER_HARNESS_ENABLED", False)
    # The defaults, pinned so the environment cannot change them. The cluster
    # share keeps its default (off); the share tests turn it on.
    monkeypatch.setattr(fair_use, "SANDBOX_NON_PAYING_MAX_PER_TENANT", 2)
    monkeypatch.setattr(fair_use, "SANDBOX_NON_PAYING_IDLE_TIMEOUT_SECONDS", 600)
    monkeypatch.setattr(fair_use, "SANDBOX_PAID_MAX_PER_SEAT", 1.0)
    monkeypatch.setattr(fair_use, "SANDBOX_PAID_MAX_PER_TENANT", 50)
    monkeypatch.setattr(
        fair_use,
        "tenant_sandbox_plan",
        lambda tenant_id: by_tenant.get(
            tenant_id, TenantSandboxPlan(tier=SandboxTier.PAYING)
        ),
    )

    def set_plan(tenant_id: str, plan: TenantSandboxPlan) -> None:
        by_tenant[tenant_id] = plan

    yield set_plan
    shared.delete(fair_use._NON_PAYING_SET_KEY)


@pytest.fixture
def new_tenant() -> Generator[NewTenant, None, None]:
    tenants: list[str] = []

    def new() -> str:
        tenants.append(f"fairuse_{uuid4().hex[:10]}")
        return tenants[-1]

    yield new
    for tenant_id in tenants:
        get_cache_backend(tenant_id=tenant_id).delete_prefix("sandbox_")


def _record(sandbox_id: UUID, last_active: int | None = None) -> ContainerRecord:
    return ContainerRecord(
        runtime=ContainerRuntimeKind.DOCKER,
        name=f"harness-{sandbox_id}",
        address="127.0.0.1:1",
        attempt=1,
        generation=1,
        cert_pem="",
        last_active=int(time.time()) if last_active is None else last_active,
    )


def _start(tenant_id: str) -> UUID:
    """A start that the limits admit and that leaves a running container."""
    sandbox_id = uuid4()
    with sandbox_start_admission(
        tenant_id, sandbox_id, backend=CONTAINER, start_may_run=lambda: False
    ):
        set_container_record(
            get_cache_backend(tenant_id=tenant_id), sandbox_id, _record(sandbox_id)
        )
    return sandbox_id


def _stop(tenant_id: str, sandbox_id: UUID) -> None:
    clear_container_record(get_cache_backend(tenant_id=tenant_id), sandbox_id)


def test_non_paying_tenant_cap_and_stop_frees_a_slot(
    plans: SetPlan, new_tenant: NewTenant
) -> None:
    tenant = new_tenant()
    plans(tenant, NON_PAYING)
    first = _start(tenant)
    _start(tenant)
    with pytest.raises(SandboxBusyError) as refused:
        _start(tenant)
    # The sandbox tools turn it into a tool error with this message.
    assert isinstance(refused.value, HarnessSandboxError)
    assert str(refused.value).startswith(
        "Sandboxes are busy. Your trial plan allows 2 running sandboxes at once"
    )
    _stop(tenant, first)
    _start(tenant)


def test_restart_of_a_counted_sandbox_counts_only_the_others(
    plans: SetPlan, new_tenant: NewTenant
) -> None:
    """A counted sandbox whose container died restarts while the tenant is at
    its cap: the check counts only the other sandboxes."""
    tenant = new_tenant()
    plans(tenant, NON_PAYING)
    restarted = _start(tenant)
    _start(tenant)
    _stop(tenant, restarted)
    with sandbox_start_admission(
        tenant, restarted, backend=CONTAINER, start_may_run=lambda: False
    ):
        pass


def test_stale_container_record_frees_its_slot(
    plans: SetPlan, new_tenant: NewTenant
) -> None:
    """A record whose pod is gone (no sweep sees it, no recent activity)
    stops counting."""
    tenant = new_tenant()
    plans(tenant, NON_PAYING)
    first = _start(tenant)
    _start(tenant)
    with pytest.raises(SandboxBusyError):
        _start(tenant)
    stale = int(time.time()) - fair_use._CONTAINER_RECORD_COUNTS_SECONDS - 1
    set_container_record(
        get_cache_backend(tenant_id=tenant), first, _record(first, stale)
    )
    # The sweep still sees the container: an idle but busy one keeps its slot.
    mark_container_seen(tenant, first)
    with pytest.raises(SandboxBusyError):
        _start(tenant)
    get_cache_backend(tenant_id=tenant).delete(
        fair_use._CONTAINER_SEEN_PREFIX + str(first)
    )
    _start(tenant)


def test_failed_start_whose_vm_may_run_keeps_its_slot(
    plans: SetPlan, new_tenant: NewTenant
) -> None:
    """A Create with an unknown outcome (placement keeps its reservation) may
    leave a running VM: the start mark stays until its TTL."""
    tenant = new_tenant()
    plans(tenant, NON_PAYING)
    with pytest.raises(RuntimeError):
        with sandbox_start_admission(
            tenant, uuid4(), backend=CONTAINER, start_may_run=lambda: True
        ):
            raise RuntimeError("Create outcome unknown")
    _start(tenant)
    with pytest.raises(SandboxBusyError):
        _start(tenant)


def test_failed_start_frees_its_slot(plans: SetPlan, new_tenant: NewTenant) -> None:
    tenant = new_tenant()
    plans(tenant, NON_PAYING)
    _start(tenant)
    with pytest.raises(RuntimeError):
        with sandbox_start_admission(
            tenant, uuid4(), backend=CONTAINER, start_may_run=lambda: False
        ):
            raise RuntimeError("no node accepts")
    _start(tenant)


def test_paying_tenant_cap_per_seat_and_maximum(
    plans: SetPlan, new_tenant: NewTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    seated = new_tenant()
    plans(seated, TenantSandboxPlan(tier=SandboxTier.PAYING, seats=3))
    for _ in range(3):
        _start(seated)
    with pytest.raises(SandboxBusyError):
        _start(seated)

    monkeypatch.setattr(fair_use, "SANDBOX_PAID_MAX_PER_TENANT", 2)
    large = new_tenant()
    plans(large, TenantSandboxPlan(tier=SandboxTier.PAYING, seats=500))
    _start(large)
    _start(large)
    with pytest.raises(SandboxBusyError):
        _start(large)


def _full_node(
    add_node: AddNode,
    shared_cache: CacheBackend,
    monkeypatch: pytest.MonkeyPatch,
    max_vms: int = 10,
) -> None:
    """A live node with `max_vms` VM slots that accepts new sandboxes."""
    monkeypatch.setattr(availability, "SANDBOX_FC_TEMPLATE", "tpl-1")
    node_id = f"fairuse-{uuid4().hex[:6]}"
    add_node(node_id)
    record_node_report(shared_cache, node_id, int(time.time()))
    info = NodeInfo(
        mem_total_mib=65536,
        mem_available_mib=65536,
        vm_count=0,
        templates=[
            TemplateInfo(
                version="tpl-1",
                vcpus=2,
                mem_mib=8192,
                scratch_gib=32,
                guest_kernel="test",
                firecracker_version="test",
            )
        ],
        cpu_model="test",
        firecracker_version="test",
        host_kernel="test",
        agent_version="test",
        disk_free_mib=100_000,
        max_vms=max_vms,
    )
    assert record_node_info(
        shared_cache,
        node_id,
        info,
        registration=get_node_registration(shared_cache, node_id),
    )


def test_non_paying_cluster_share(
    plans: SetPlan,
    new_tenant: NewTenant,
    add_node: AddNode,
    shared_cache: CacheBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fair_use, "SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT", 30.0)
    _full_node(add_node, shared_cache, monkeypatch)
    # 30% of 10 VM slots: three non-paying sandboxes in the cluster.
    trials = [new_tenant() for _ in range(4)]
    for tenant in trials:
        plans(tenant, NON_PAYING)
    first = _start(trials[0])
    _start(trials[1])
    _start(trials[2])
    with pytest.raises(SandboxBusyError) as refused:
        _start(trials[3])
    assert str(refused.value) == (
        "Sandboxes are busy right now. Try again in a few minutes."
    )
    # Paying tenants are not in the share.
    _start(new_tenant())
    _stop(trials[0], first)
    _start(trials[3])


def test_the_share_drops_another_tenants_member_only_under_its_lock(
    plans: SetPlan,
    new_tenant: NewTenant,
    add_node: AddNode,
    shared_cache: CacheBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A share check never erases a member that a start of that tenant may be
    recording: it drops another tenant's stopped member only under that
    tenant's lock."""
    monkeypatch.setattr(fair_use, "SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT", 30.0)
    _full_node(add_node, shared_cache, monkeypatch, max_vms=100)
    restarting, checking = new_tenant(), new_tenant()
    plans(restarting, NON_PAYING)
    plans(checking, NON_PAYING)
    stopped = _start(restarting)
    _stop(restarting, stopped)
    member = f"{restarting}/{stopped}"

    # The restarting tenant's start holds its lock while it records the start.
    held = get_cache_backend(tenant_id=restarting).lock(
        fair_use._TENANT_LOCK, timeout=30
    )
    assert held.acquire(blocking_timeout=1)
    try:
        _start(checking)
        assert shared_cache.set_contains(fair_use._NON_PAYING_SET_KEY, member)
    finally:
        held.release()
    _start(checking)
    assert not shared_cache.set_contains(fair_use._NON_PAYING_SET_KEY, member)


def test_capacity_counts_accepting_nodes_and_a_node_without_a_cap_is_unknown(
    plans: SetPlan,  # noqa: ARG001
    add_node: AddNode,
    shared_cache: CacheBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = int(time.time())
    _full_node(add_node, shared_cache, monkeypatch)
    assert fair_use.cluster_sandbox_capacity(shared_cache, now) == 10
    # A node without the template does not accept new sandboxes.
    monkeypatch.setattr(availability, "SANDBOX_FC_TEMPLATE", "tpl-other")
    assert fair_use.cluster_sandbox_capacity(shared_cache, now) == 0
    _full_node(add_node, shared_cache, monkeypatch, max_vms=0)
    # max_vms 0 is "no cap": the capacity is unknown, not 10.
    assert fair_use.cluster_sandbox_capacity(shared_cache, now) == 0


def test_cluster_share_is_off_by_default_and_a_full_cluster_still_starts(
    plans: SetPlan,
    new_tenant: NewTenant,
    add_node: AddNode,
    shared_cache: CacheBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert fair_use.SANDBOX_NON_PAYING_CLUSTER_SHARE_PERCENT == 0
    _full_node(add_node, shared_cache, monkeypatch)
    # Far more non-paying sandboxes than 10 slots; no capacity read at all.
    with patch.object(
        fair_use,
        "cluster_sandbox_capacity",
        side_effect=AssertionError("capacity read while the share is off"),
    ):
        for _ in range(12):
            tenant = new_tenant()
            plans(tenant, NON_PAYING)
            _start(tenant)
            _start(tenant)


def test_an_unchecked_start_is_counted_by_later_checks(
    plans: SetPlan, new_tenant: NewTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start whose tenant lock wait runs out runs unchecked, but joins the
    sets, so later checks count it."""
    tenant = new_tenant()
    plans(tenant, NON_PAYING)
    monkeypatch.setattr(fair_use, "_LOCK_WAIT_SECONDS", 0.1)
    tenant_cache = get_cache_backend(tenant_id=tenant)
    held = tenant_cache.lock(fair_use._TENANT_LOCK, timeout=30)
    assert held.acquire(blocking_timeout=1)
    try:
        with patch.object(fair_use, "record_sandbox_start") as record:
            _start(tenant)
        record.assert_called_once_with(SandboxTier.NON_PAYING.value, "unchecked")
    finally:
        held.release()
    _start(tenant)
    with pytest.raises(SandboxBusyError):
        _start(tenant)


def test_a_lost_lock_at_release_does_not_fail_the_start(
    plans: SetPlan, new_tenant: NewTenant
) -> None:
    tenant = new_tenant()
    plans(tenant, NON_PAYING)
    release = RedisCacheLock.release

    def release_then_lose(lock: RedisCacheLock) -> None:
        release(lock)
        raise CacheLockLostError("lease ran out")

    with patch.object(RedisCacheLock, "release", release_then_lose):
        _start(tenant)


def test_limits_off_admit_everything(
    plans: SetPlan, new_tenant: NewTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fair_use, "SANDBOX_FAIR_USE_LIMITS_ENABLED", False)
    tenant = new_tenant()
    plans(tenant, NON_PAYING)
    for _ in range(4):
        _start(tenant)


def test_idle_timeout_by_tier_reads_no_billing(
    plans: SetPlan, new_tenant: NewTenant
) -> None:
    trial = new_tenant()
    plans(trial, NON_PAYING)
    paying = new_tenant()
    trial_sandbox = _start(trial)
    paying_sandbox = _start(paying)
    with patch.object(
        fair_use,
        "tenant_sandbox_plan",
        side_effect=AssertionError("billing read on the idle path"),
    ):
        assert not is_idle_for_tenant(trial, trial_sandbox, 599, 900)
        assert is_idle_for_tenant(trial, trial_sandbox, 600, 900)
        assert not is_idle_for_tenant(paying, paying_sandbox, 600, 900)
        assert is_idle_for_tenant(paying, paying_sandbox, 900, 900)
    # The trial converts: the next start of its sandbox records it as paying.
    plans(trial, TenantSandboxPlan(tier=SandboxTier.PAYING))
    _stop(trial, trial_sandbox)
    with sandbox_start_admission(
        trial, trial_sandbox, backend=CONTAINER, start_may_run=lambda: False
    ):
        pass
    assert not is_idle_for_tenant(trial, trial_sandbox, 600, 900)


def test_firecracker_refuses_new_vm_at_the_limit_but_keeps_running_ones(
    plans: SetPlan,
    add_node: AddNode,
    client_factory: InsecureClientFactory,
    new_sandbox_id: NewSandboxId,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    node = add_node(f"fch-{uuid4().hex[:6]}")
    plans(TENANT_ID, NON_PAYING)
    monkeypatch.setattr(fair_use, "SANDBOX_NON_PAYING_MAX_PER_TENANT", 1)
    tenant_cache = get_cache_backend(tenant_id=TENANT_ID)
    tenant_cache.delete(fair_use._TENANT_SET_KEY)
    sandbox = FirecrackerHarnessSandbox(template="tpl-1", client_factory=client_factory)
    first = HarnessSandboxRef(
        tenant_id=TENANT_ID, sandbox_id=new_sandbox_id(), session_id=uuid4()
    )
    second = HarnessSandboxRef(
        tenant_id=TENANT_ID, sandbox_id=new_sandbox_id(), session_id=uuid4()
    )
    try:
        sandbox.ensure_running(first)
        assert str(first.sandbox_id) in node.agent.vms

        with pytest.raises(SandboxBusyError):
            sandbox.ensure_running(second)
        # No Create reached the node.
        assert str(second.sandbox_id) not in node.agent.vms

        # Lower the limit below what runs: the running VM keeps serving.
        monkeypatch.setattr(fair_use, "SANDBOX_NON_PAYING_MAX_PER_TENANT", 0)
        sandbox.ensure_running(first)
    finally:
        tenant_cache.delete(fair_use._TENANT_SET_KEY)
