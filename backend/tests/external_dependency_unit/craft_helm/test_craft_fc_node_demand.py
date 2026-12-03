"""Render tests for the Firecracker node demand Deployment
(craft.hostAgent.nodeDemand).

Off by default. On, the chart runs low-priority pause pods on the KVM nodes,
at most one per node, gives the heavy worker "get" and "patch" on that one
Deployment's scale, and sets the backend keys. A wrong render here fails
only at runtime: no KVM node is ever added for VM demand."""

from typing import Any

import pytest

from tests.external_dependency_unit.craft_helm.rendering import render_chart
from tests.external_dependency_unit.craft_helm.test_craft_fc_host_agent import (
    _AGENT_NS,
    _FIRECRACKER,
    _KVM_TOLERATION,
    _SANDBOX_TOLERATION,
    _by_kind,
    _configmap_data,
    _render,
)

_TEMPLATE = "templates/craft-fc-node-demand.yaml"
_ON = [*_FIRECRACKER, "--set", "craft.hostAgent.nodeDemand.enabled=true"]
_NAME = "onyx-craft-fc-node-demand"
_LABELS = {
    "app.kubernetes.io/name": "onyx",
    "app.kubernetes.io/instance": "onyx",
    "app.kubernetes.io/component": "craft-fc-node-demand",
}


def _pod_spec(docs: list[dict[str, Any]]) -> dict[str, Any]:
    return _by_kind(docs, "Deployment")["spec"]["template"]["spec"]


def test_off_by_default() -> None:
    assert _render(_FIRECRACKER, _TEMPLATE) == []
    assert not [k for k in _configmap_data(_FIRECRACKER) if "NODE_DEMAND" in k]


def test_needs_firecracker() -> None:
    assert (
        _render(
            ["--set", "craft.hostAgent.nodeDemand.enabled=true"],
            _TEMPLATE,
        )
        == []
    )


def test_pause_pods_one_per_kvm_node() -> None:
    docs = _render(_ON, _TEMPLATE)
    deployment = _by_kind(docs, "Deployment")
    assert deployment["metadata"]["name"] == _NAME
    assert deployment["metadata"]["namespace"] == _AGENT_NS
    # The worker owns the count; an upgrade must not reset it.
    assert "replicas" not in deployment["spec"]
    spec = _pod_spec(docs)
    assert spec["nodeSelector"] == {
        "onyx.app/kvm": "true",
        "onyx.app/workload": "sandbox",
    }
    assert spec["tolerations"] == [_SANDBOX_TOLERATION, _KVM_TOLERATION]
    assert spec["affinity"]["podAntiAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ] == [
        {
            "topologyKey": "kubernetes.io/hostname",
            "labelSelector": {"matchLabels": _LABELS},
        }
    ]
    assert deployment["spec"]["template"]["metadata"]["labels"] == _LABELS
    requests = spec["containers"][0]["resources"]["requests"]
    assert requests == {"cpu": "10m", "memory": "16Mi"}
    assert spec["automountServiceAccountToken"] is False
    # A surge pod would need another KVM node.
    assert deployment["spec"]["strategy"]["rollingUpdate"] == {
        "maxSurge": 0,
        "maxUnavailable": 1,
    }


def test_priority_is_low_but_not_expendable() -> None:
    docs = _render(_ON, _TEMPLATE)
    priority_class = _by_kind(docs, "PriorityClass")
    assert _pod_spec(docs)["priorityClassName"] == priority_class["metadata"]["name"]
    # The cluster autoscaler ignores pending pods below -10.
    assert -10 <= priority_class["value"] < 0
    assert priority_class["preemptionPolicy"] == "Never"

    named = _render(
        [*_ON, "--set-string", "craft.hostAgent.nodeDemand.priorityClassName=low"],
        _TEMPLATE,
    )
    assert not [d for d in named if d["kind"] == "PriorityClass"]
    assert _pod_spec(named)["priorityClassName"] == "low"


def test_worker_may_scale_only_this_deployment() -> None:
    docs = _render(
        [*_ON, "--set", "craft.extraBoundServiceAccounts={worker}"], _TEMPLATE
    )
    role = _by_kind(docs, "Role")
    assert role["metadata"]["namespace"] == _AGENT_NS
    assert role["rules"] == [
        {
            "apiGroups": ["apps"],
            "resources": ["deployments/scale"],
            "resourceNames": [_NAME],
            "verbs": ["get", "patch"],
        },
        # The nodes of the pause pods.
        {"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]},
    ]
    binding = _by_kind(docs, "RoleBinding")
    assert binding["roleRef"]["name"] == role["metadata"]["name"]
    assert binding["subjects"] == [
        {"kind": "ServiceAccount", "name": "default", "namespace": "onyx"},
        {"kind": "ServiceAccount", "name": "worker", "namespace": "onyx"},
    ]


def test_backend_keys() -> None:
    data = _configmap_data(
        [
            *_ON,
            "--set",
            "craft.hostAgent.nodeDemand.headroomVms=10",
            "--set",
            "craft.hostAgent.nodeDemand.maxNodes=8",
            "--set",
            "craft.hostAgent.maxVms=40",
            # The chart value wins over a configMap value; no duplicate key.
            "--set-string",
            "configMap.SANDBOX_FC_NODE_DEMAND_MIN_NODES=5",
        ]
    )
    assert {k: v for k, v in data.items() if "NODE_DEMAND" in k} == {
        "SANDBOX_FC_NODE_DEMAND_ENABLED": "true",
        "SANDBOX_FC_NODE_DEMAND_NAMESPACE": _AGENT_NS,
        "SANDBOX_FC_NODE_DEMAND_DEPLOYMENT": _NAME,
        "SANDBOX_FC_NODE_DEMAND_HEADROOM_VMS": "10",
        "SANDBOX_FC_NODE_DEMAND_MIN_NODES": "1",
        "SANDBOX_FC_NODE_DEMAND_MAX_NODES": "8",
        "SANDBOX_FC_NODE_DEMAND_VMS_PER_NODE": "40",
    }


def test_needs_a_vm_cap() -> None:
    result = render_chart(
        [*_ON, "--set", "craft.hostAgent.maxVms=0", "--show-only", _TEMPLATE]
    )
    assert result.returncode != 0
    assert "craft.hostAgent.nodeDemand needs craft.hostAgent.maxVms" in result.stderr


@pytest.mark.parametrize("template", ["templates/craft-fc-host-agent.yaml", _TEMPLATE])
def test_host_agent_node_selector_is_shared(template: str) -> None:
    docs = _render([*_ON, "--set", "craft.hostAgent.nodeSelector.pool=kvm"], template)
    kind = "DaemonSet" if "host-agent" in template else "Deployment"
    spec = _by_kind(docs, kind)["spec"]["template"]["spec"]
    assert spec["nodeSelector"] == {"pool": "kvm"}


@pytest.mark.parametrize(
    "off",
    [
        ["--set", "vectorDB.enabled=false"],
        ["--set", "celery_worker_heavy.replicaCount=0"],
        ["--set", "celery_beat.replicaCount=0"],
    ],
)
def test_needs_beat_and_the_heavy_worker(off: list[str]) -> None:
    result = render_chart([*_ON, *off, "--show-only", _TEMPLATE])
    assert result.returncode != 0
    assert "needs Celery beat and the heavy worker" in result.stderr
