"""The node demand task sets the KVM node demand Deployment replicas from node
reports in the shared cache (Redis). The Kubernetes API is mocked at the
client."""

import time
import uuid
from collections.abc import Callable, Generator
from unittest.mock import MagicMock

import pytest
from kubernetes import client
from kubernetes.client.exceptions import ApiException

from onyx.background.celery.tasks.sandbox import tasks
from onyx.cache.interface import CacheBackend
from onyx.microvm import registry
from onyx.microvm.configs import SANDBOX_FC_NODE_REPORT_TIMEOUT_SECONDS
from onyx.microvm.models import NodeInfo
from onyx.server.metrics.sandbox_node_demand_metrics import (
    NODE_DEMAND_DESIRED_NODES,
)

NAMESPACE = "onyx-sandbox-runtime"
DEPLOYMENT = "onyx-craft-fc-node-demand"

ReportNode = Callable[..., str]


@pytest.fixture
def report_node(shared_cache: CacheBackend) -> Generator[ReportNode, None, None]:
    """Register a node and record a report pass with these VM slots."""
    node_ids: list[str] = []

    def report(
        used: int, *, max_vms: int = 60, draining: bool = False, age: int = 0
    ) -> str:
        node_id = f"demand-{uuid.uuid4().hex[:8]}"
        node_ids.append(node_id)
        registry.set_node_agent_address(
            shared_cache, node_id=node_id, address="127.0.0.1:1"
        )
        registry.record_node_report(shared_cache, node_id, int(time.time()) - age)
        registry.record_node_info(
            shared_cache,
            node_id,
            NodeInfo(
                mem_total_mib=65_536,
                mem_available_mib=32_768,
                vm_count=used,
                templates=[],
                cpu_model="fake",
                firecracker_version="v1.17.0",
                host_kernel="6.18",
                agent_version="test",
                disk_free_mib=100_000,
                max_vms=max_vms,
                vm_slots_used=used,
                draining=draining,
            ),
            registration=registry.get_node_registration(shared_cache, node_id),
        )
        return node_id

    yield report
    for node_id in node_ids:
        registry.clear_node_agent_address(shared_cache, node_id=node_id)


@pytest.fixture
def apps_api(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The AppsV1Api that the task builds, with 1 replica to start."""
    api = MagicMock(spec=client.AppsV1Api)
    api.read_namespaced_deployment_scale.return_value = client.V1Scale(
        spec=client.V1ScaleSpec(replicas=1)
    )
    monkeypatch.setattr(tasks, "SANDBOX_FC_NODE_DEMAND_ENABLED", True)
    monkeypatch.setattr(tasks, "SANDBOX_FC_NODE_DEMAND_NAMESPACE", NAMESPACE)
    monkeypatch.setattr(tasks, "SANDBOX_FC_NODE_DEMAND_DEPLOYMENT", DEPLOYMENT)
    monkeypatch.setattr(tasks, "SANDBOX_FC_NODE_DEMAND_HEADROOM_VMS", 30)
    monkeypatch.setattr(tasks, "SANDBOX_FC_NODE_DEMAND_MIN_NODES", 1)
    monkeypatch.setattr(tasks, "SANDBOX_FC_NODE_DEMAND_MAX_NODES", 10)
    monkeypatch.setattr(tasks, "SANDBOX_FC_NODE_DEMAND_VMS_PER_NODE", 60)
    monkeypatch.setattr(tasks, "load_kube_config", lambda: None)
    monkeypatch.setattr(tasks.client, "AppsV1Api", lambda api_client: api)  # noqa: ARG005
    return api


def _set_replicas(apps_api: MagicMock, replicas: int) -> None:
    apps_api.read_namespaced_deployment_scale.return_value = client.V1Scale(
        spec=client.V1ScaleSpec(replicas=replicas)
    )


def _patched_replicas(apps_api: MagicMock) -> int | None:
    if not apps_api.patch_namespaced_deployment_scale.called:
        return None
    name, namespace, body = apps_api.patch_namespaced_deployment_scale.call_args.args
    assert (name, namespace) == (DEPLOYMENT, NAMESPACE)
    return body["spec"]["replicas"]


@pytest.mark.usefixtures("shared_cache")
def test_full_nodes_scale_up(report_node: ReportNode, apps_api: MagicMock) -> None:
    report_node(60)
    report_node(45)
    tasks.scale_sandbox_fc_node_demand_task()
    # ceil((105 + 30) / 60)
    assert _patched_replicas(apps_api) == 3
    assert NODE_DEMAND_DESIRED_NODES._value.get() == 3


@pytest.mark.usefixtures("shared_cache")
def test_no_patch_when_the_count_holds(
    report_node: ReportNode, apps_api: MagicMock
) -> None:
    report_node(10)
    tasks.scale_sandbox_fc_node_demand_task()
    assert _patched_replicas(apps_api) is None


@pytest.mark.usefixtures("shared_cache")
def test_idle_nodes_scale_down_but_nodes_with_vms_stay(
    report_node: ReportNode, apps_api: MagicMock
) -> None:
    _set_replicas(apps_api, 4)
    report_node(1)
    report_node(1)
    report_node(0)
    report_node(0)
    tasks.scale_sandbox_fc_node_demand_task()
    # Headroom needs one node; the two nodes with VMs keep theirs.
    assert _patched_replicas(apps_api) == 2


@pytest.mark.usefixtures("shared_cache")
def test_draining_node_slots_do_not_count(
    report_node: ReportNode, apps_api: MagicMock
) -> None:
    report_node(0)
    report_node(60, draining=True)
    tasks.scale_sandbox_fc_node_demand_task()
    assert _patched_replicas(apps_api) is None


@pytest.mark.usefixtures("shared_cache")
def test_stale_node_blocks_scale_down(
    report_node: ReportNode, apps_api: MagicMock
) -> None:
    _set_replicas(apps_api, 3)
    report_node(0)
    report_node(60, age=SANDBOX_FC_NODE_REPORT_TIMEOUT_SECONDS + 60)
    tasks.scale_sandbox_fc_node_demand_task()
    assert _patched_replicas(apps_api) is None


@pytest.mark.usefixtures("shared_cache")
def test_kubernetes_error_skips_the_pass(
    report_node: ReportNode, apps_api: MagicMock
) -> None:
    report_node(60)
    apps_api.read_namespaced_deployment_scale.side_effect = ApiException(status=403)
    tasks.scale_sandbox_fc_node_demand_task()
    assert _patched_replicas(apps_api) is None


@pytest.mark.usefixtures("shared_cache")
def test_cache_error_skips_the_pass(
    monkeypatch: pytest.MonkeyPatch, apps_api: MagicMock
) -> None:
    def fail(*_args: object) -> None:
        raise ConnectionError("cache down")

    monkeypatch.setattr(tasks, "scale_node_demand", fail)
    tasks.scale_sandbox_fc_node_demand_task()
    apps_api.read_namespaced_deployment_scale.assert_not_called()


@pytest.mark.usefixtures("shared_cache")
def test_off_does_nothing(
    monkeypatch: pytest.MonkeyPatch, report_node: ReportNode, apps_api: MagicMock
) -> None:
    monkeypatch.setattr(tasks, "SANDBOX_FC_NODE_DEMAND_ENABLED", False)
    report_node(60)
    tasks.scale_sandbox_fc_node_demand_task()
    apps_api.read_namespaced_deployment_scale.assert_not_called()
