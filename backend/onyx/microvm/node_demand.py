"""KVM node demand for the cluster autoscaler (`SANDBOX_FC_NODE_DEMAND_ENABLED`).

The cluster autoscaler adds a node only for a pending pod, and VMs are not
pods. The chart runs a Deployment of pause pods on the KVM nodes, at most one
per node (required pod anti-affinity). A beat task sets its replicas to the
node count that VM demand needs:

    clamp(ceil((slots used + headroom) / slots per node), min, max)

over the live nodes that accept new VMs. A pending pause pod makes the
autoscaler add a KVM node. With fewer replicas, a node without a pause pod
and without VMs can go. The host agent's scale-down guard keeps a node with
VMs, and the count never drops below the nodes that run VMs.

Only the shared cache feeds the count (node reports, the live-node rules of
`availability`). While a registered node's reports stopped, its VMs are
unknown, so the task does not lower the replicas.
"""

import math

from kubernetes import client

from onyx.cache.interface import CacheBackend
from onyx.microvm.availability import list_node_statuses
from onyx.microvm.models import NodeDemand, SandboxNodeStatus
from onyx.utils.logger import setup_logger

logger = setup_logger()


def compute_node_demand(
    nodes: list[SandboxNodeStatus],
    *,
    headroom_vms: int,
    min_nodes: int,
    max_nodes: int,
    fallback_vms_per_node: int,
) -> NodeDemand | None:
    """The node count that VM demand needs. None when no live node reports
    a VM cap and there is no fallback."""
    live = [node for node in nodes if node.live]
    accepting = [node for node in live if not node.draining]
    caps = [node.max_vms for node in accepting if node.max_vms]
    vms_per_node = min(caps) if caps else fallback_vms_per_node
    if vms_per_node <= 0:
        return None
    slots_used = sum(node.vm_slots_used or 0 for node in accepting)
    slots_free = sum(
        max(node.max_vms - (node.vm_slots_used or 0), 0)
        for node in accepting
        if node.max_vms
    )
    # A node with no info yet may run VMs: count it as a node with VMs.
    nodes_with_vms = sum(
        1 for node in accepting if node.vm_slots_used is None or node.vm_slots_used
    )
    needed = math.ceil((slots_used + headroom_vms) / vms_per_node)
    desired = max(min(max(needed, min_nodes), max_nodes), nodes_with_vms)
    return NodeDemand(
        desired_nodes=desired,
        live_nodes=len(live),
        nodes_with_vms=nodes_with_vms,
        vm_slots_used=slots_used,
        vm_slots_free=slots_free,
    )


def next_node_demand_replicas(
    demand: NodeDemand, *, current_replicas: int, stale_nodes: int
) -> int:
    """The replicas to set. A node whose reports stopped can still run VMs
    that no report counts, so then the replicas only go up."""
    if stale_nodes and demand.desired_nodes < current_replicas:
        return current_replicas
    return demand.desired_nodes


def scale_node_demand(
    shared_cache: CacheBackend,
    apps_api: client.AppsV1Api,
    *,
    namespace: str,
    deployment: str,
    headroom_vms: int,
    min_nodes: int,
    max_nodes: int,
    fallback_vms_per_node: int,
    now: int,
) -> NodeDemand | None:
    """Set the pause pod replicas to the node demand. Patches only a change.
    None when the demand is unknown (nothing changes). Raises on a cache or
    Kubernetes API error."""
    nodes = list_node_statuses(shared_cache, now)
    demand = compute_node_demand(
        nodes,
        headroom_vms=headroom_vms,
        min_nodes=min_nodes,
        max_nodes=max_nodes,
        fallback_vms_per_node=fallback_vms_per_node,
    )
    if demand is None:
        logger.warning(
            "sandbox_fc_node_demand_unknown: no live node reports its VM cap "
            "and SANDBOX_FC_NODE_DEMAND_VMS_PER_NODE is 0"
        )
        return None
    scale = apps_api.read_namespaced_deployment_scale(deployment, namespace)
    current = (scale.spec.replicas if scale.spec else None) or 0
    replicas = next_node_demand_replicas(
        demand,
        current_replicas=current,
        stale_nodes=sum(1 for node in nodes if not node.live),
    )
    if replicas != current:
        apps_api.patch_namespaced_deployment_scale(
            deployment, namespace, {"spec": {"replicas": replicas}}
        )
        logger.info(
            "sandbox_fc_node_demand_scaled deployment=%s/%s replicas=%d->%d "
            "live_nodes=%d nodes_with_vms=%d slots_used=%d slots_free=%d",
            namespace,
            deployment,
            current,
            replicas,
            demand.live_nodes,
            demand.nodes_with_vms,
            demand.vm_slots_used,
            demand.vm_slots_free,
        )
    return demand
