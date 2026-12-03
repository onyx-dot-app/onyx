"""The KVM node count that Firecracker VM demand needs (`node_demand`)."""

import pytest

from onyx.microvm.models import NodeDemand, SandboxNodeStatus
from onyx.microvm.node_demand import compute_node_demand, next_node_demand_replicas


def _node(
    node_id: str,
    *,
    used: int | None = 0,
    max_vms: int | None = 60,
    live: bool = True,
    draining: bool = False,
) -> SandboxNodeStatus:
    return SandboxNodeStatus(
        node_id=node_id,
        live=live,
        draining=draining,
        has_template=True,
        last_report_age_seconds=10,
        agent_version="test",
        templates=[],
        vm_count=used,
        max_vms=max_vms,
        vm_slots_used=used,
    )


def _desired(
    nodes: list[SandboxNodeStatus],
    *,
    headroom: int = 30,
    min_nodes: int = 1,
    max_nodes: int = 1000,
    fallback: int = 0,
    pause_pod_nodes: list[str] | None = None,
) -> int | None:
    demand = compute_node_demand(
        nodes,
        pause_pod_nodes=pause_pod_nodes or [],
        headroom_vms=headroom,
        min_nodes=min_nodes,
        max_nodes=max_nodes,
        fallback_vms_per_node=fallback,
    )
    return None if demand is None else demand.desired_nodes


@pytest.mark.parametrize(
    ("used", "headroom", "expected"),
    [
        # ceil((used + headroom) / 60)
        ([0], 30, 1),
        ([30], 30, 1),
        ([31], 30, 2),
        ([60, 55], 30, 3),
        ([60, 60], 0, 2),
        ([10], 0, 1),
    ],
)
def test_headroom_sets_the_node_count(
    used: list[int], headroom: int, expected: int
) -> None:
    nodes = [_node(f"n{i}", used=u) for i, u in enumerate(used)]
    assert _desired(nodes, headroom=headroom) == expected


def test_min_and_max_clamp_the_headroom_count() -> None:
    assert _desired([_node("a")], headroom=0, min_nodes=2) == 2
    assert _desired([_node("a", used=60), _node("b", used=60)], max_nodes=2) == 2
    assert _desired([_node("a")], headroom=0, min_nodes=0) == 0


def test_nodes_with_vms_are_never_released() -> None:
    # Five nodes with one VM each fit on one node, but each keeps its node,
    # even over the max.
    nodes = [_node(f"n{i}", used=1) for i in range(5)]
    assert _desired(nodes, headroom=0, max_nodes=3) == 5


def test_a_node_without_info_counts_as_a_node_with_vms() -> None:
    nodes = [_node("a"), _node("b", used=None, max_vms=None)]
    demand = compute_node_demand(
        nodes,
        pause_pod_nodes=[],
        headroom_vms=0,
        min_nodes=0,
        max_nodes=10,
        fallback_vms_per_node=0,
    )
    assert demand is not None
    assert demand.nodes_with_vms == 1
    assert demand.desired_nodes == 1


def test_draining_and_stale_nodes_add_no_slots() -> None:
    nodes = [
        _node("a", used=10),
        _node("draining", used=60, draining=True),
        _node("stale", used=60, live=False),
    ]
    demand = compute_node_demand(
        nodes,
        pause_pod_nodes=["a"],
        headroom_vms=30,
        min_nodes=1,
        max_nodes=10,
        fallback_vms_per_node=0,
    )
    assert demand == NodeDemand(
        desired_nodes=1,
        live_nodes=2,
        nodes_with_vms=1,
        held_pause_pods=0,
        vm_slots_used=10,
        vm_slots_free=50,
    )


def test_smallest_reported_cap_sets_the_slots_per_node() -> None:
    nodes = [_node("a", used=0, max_vms=60), _node("b", used=0, max_vms=20)]
    assert _desired(nodes, headroom=30, min_nodes=0) == 2


def test_fallback_cap_without_reports() -> None:
    assert _desired([], headroom=30, fallback=60) == 1
    assert _desired([], headroom=90, fallback=60) == 2
    # No cap from a node or the settings: the demand is unknown.
    assert _desired([], fallback=0) is None
    assert _desired([_node("a", max_vms=0)], fallback=0) is None


def test_stale_nodes_block_only_scale_down() -> None:
    demand = NodeDemand(
        desired_nodes=2,
        live_nodes=2,
        nodes_with_vms=0,
        held_pause_pods=0,
        vm_slots_used=0,
        vm_slots_free=120,
    )
    assert next_node_demand_replicas(demand, current_replicas=4, stale_nodes=1) == 4
    assert next_node_demand_replicas(demand, current_replicas=1, stale_nodes=1) == 2
    assert next_node_demand_replicas(demand, current_replicas=4, stale_nodes=0) == 2


def test_pause_pods_on_nodes_without_new_vms_add_replicas() -> None:
    # One node, drained and cordoned: its pause pod stays, so the count must
    # go above it for the autoscaler to add a node.
    draining = [_node("a", used=5, draining=True)]
    assert _desired(draining, pause_pod_nodes=["a"]) == 2
    assert _desired(draining) == 1
    # A stale node's pause pod holds a replica too.
    stale = [_node("a", used=10), _node("b", used=10, live=False)]
    assert _desired(stale, pause_pod_nodes=["a", "b"]) == 2
    # An empty draining node is about to go, and a node that has not
    # registered yet is a new node.
    empty = [_node("a"), _node("b", draining=True)]
    assert _desired(empty, pause_pod_nodes=["a", "b", "new"]) == 1
