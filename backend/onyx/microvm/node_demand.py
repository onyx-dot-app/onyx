"""KVM node demand for the cluster autoscaler (`SANDBOX_FC_NODE_DEMAND_ENABLED`).

The cluster autoscaler adds a node only for a pending pod, and VMs are not
pods. The chart runs a Deployment of pause pods on the KVM nodes, at most one
per node (required pod anti-affinity). A beat task sets its replicas to the
node count that VM demand needs:

    clamp(ceil((slots used + headroom) / slots per node), min, max)

over the live nodes that accept new VMs, plus one for each pause pod on a
node that takes no new VM (stale, or draining with VMs). A pending pause pod
makes the autoscaler add a KVM node. With fewer replicas, a node without a pause pod
and without VMs can go. The host agent's scale-down guard keeps a node with
VMs, and the count never drops below the nodes that run VMs.

The shared cache feeds the count (node reports, the live-node rules of
`availability`); the Kubernetes API gives the pause pod nodes. While a registered node's reports stopped, its VMs are
unknown, so the task does not lower the replicas.
"""

import math

from kubernetes import client

from onyx.cache.interface import CacheBackend
from onyx.microvm.availability import list_node_statuses
from onyx.microvm.models import NodeDemand, SandboxNodeStatus
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _has_vms(node: SandboxNodeStatus) -> bool:
    # A node with no info yet may run VMs.
    return node.vm_slots_used is None or node.vm_slots_used > 0


def _pause_pod_serves_no_demand(node: SandboxNodeStatus) -> bool:
    """A pause pod here holds a replica, but the node takes no new VM: its
    reports stopped, or it drains with VMs (a cordon does not evict the pod).
    A draining node without VMs is about to go; its pod moves with it."""
    return not node.live or (node.draining and _has_vms(node))


def compute_node_demand(
    nodes: list[SandboxNodeStatus],
    *,
    pause_pod_nodes: list[str],
    headroom_vms: int,
    min_nodes: int,
    max_nodes: int,
    fallback_vms_per_node: int,
) -> NodeDemand | None:
    """The pause pod replicas that VM demand needs. `pause_pod_nodes` names
    the node of each scheduled pause pod. None when no live node reports a VM
    cap and there is no fallback."""
    live = [node for node in nodes if node.live]
    accepting = [node for node in live if not node.draining]
    # A draining node's cap still tells the size of a new node.
    caps = [node.max_vms for node in live if node.max_vms]
    vms_per_node = min(caps) if caps else fallback_vms_per_node
    if vms_per_node <= 0:
        return None
    slots_used = sum(node.vm_slots_used or 0 for node in accepting)
    slots_free = sum(
        max(node.max_vms - (node.vm_slots_used or 0), 0)
        for node in accepting
        if node.max_vms
    )
    nodes_with_vms = sum(1 for node in accepting if _has_vms(node))
    # Each such pod keeps a replica from asking for a node; one more replica
    # each makes up for it. A node that is not registered yet is a new node.
    by_id = {node.node_id: node for node in nodes}
    held = sum(
        1
        for node_name in pause_pod_nodes
        if node_name in by_id and _pause_pod_serves_no_demand(by_id[node_name])
    )
    needed = math.ceil((slots_used + headroom_vms) / vms_per_node)
    desired = max(min(max(needed, min_nodes), max_nodes), nodes_with_vms) + held
    return NodeDemand(
        desired_nodes=desired,
        live_nodes=len(live),
        nodes_with_vms=nodes_with_vms,
        held_pause_pods=held,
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


def _scheduled_pause_pod_nodes(
    core_api: client.CoreV1Api, namespace: str, selector: str | None
) -> list[str]:
    if not selector:
        return []
    pods = core_api.list_namespaced_pod(namespace, label_selector=selector)
    return [
        pod.spec.node_name
        for pod in pods.items
        if pod.spec is not None
        and pod.spec.node_name
        and (pod.metadata is None or pod.metadata.deletion_timestamp is None)
    ]


def scale_node_demand(
    shared_cache: CacheBackend,
    apps_api: client.AppsV1Api,
    core_api: client.CoreV1Api,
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
    scale = apps_api.read_namespaced_deployment_scale(deployment, namespace)
    current = (scale.spec.replicas if scale.spec else None) or 0
    demand = compute_node_demand(
        nodes,
        pause_pod_nodes=_scheduled_pause_pod_nodes(
            core_api, namespace, scale.status.selector if scale.status else None
        ),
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
            "live_nodes=%d nodes_with_vms=%d held=%d slots_used=%d slots_free=%d",
            namespace,
            deployment,
            current,
            replicas,
            demand.live_nodes,
            demand.nodes_with_vms,
            demand.held_pause_pods,
            demand.vm_slots_used,
            demand.vm_slots_free,
        )
    return demand
