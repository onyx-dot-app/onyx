"""Firecracker node demand gauges (`onyx.microvm.node_demand`), set by the
heavy worker that ran the last node demand pass."""

from prometheus_client import Gauge

from onyx.microvm.models import NodeDemand

NODE_DEMAND_DESIRED_NODES = Gauge(
    "onyx_sandbox_fc_node_demand_desired_nodes",
    "KVM nodes that Firecracker VM demand needs (pause pod replicas)",
)
NODE_DEMAND_LIVE_NODES = Gauge(
    "onyx_sandbox_fc_node_demand_live_nodes",
    "Registered KVM nodes whose state reports did not stop",
)
NODE_DEMAND_VM_SLOTS_USED = Gauge(
    "onyx_sandbox_fc_node_demand_vm_slots_used",
    "VM slots in use on the live KVM nodes that accept new VMs",
)
NODE_DEMAND_VM_SLOTS_FREE = Gauge(
    "onyx_sandbox_fc_node_demand_vm_slots_free",
    "Free VM slots on the live KVM nodes that accept new VMs",
)


def observe_node_demand(demand: NodeDemand) -> None:
    NODE_DEMAND_DESIRED_NODES.set(demand.desired_nodes)
    NODE_DEMAND_LIVE_NODES.set(demand.live_nodes)
    NODE_DEMAND_VM_SLOTS_USED.set(demand.vm_slots_used)
    NODE_DEMAND_VM_SLOTS_FREE.set(demand.vm_slots_free)
