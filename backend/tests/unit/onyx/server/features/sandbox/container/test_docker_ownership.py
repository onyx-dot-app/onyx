"""Docker harness cleanup respects container ownership."""

from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from docker import DockerClient
from docker.errors import APIError
from pydantic import SecretStr
from requests import Response

from onyx.microvm.registry import get_sandbox_daemon_key, set_sandbox_daemon_key
from onyx.server.features.sandbox.container.docker_runtime import DockerRuntime
from onyx.server.features.sandbox.container.harness_sandbox import (
    ContainerHarnessSandbox,
)
from onyx.server.features.sandbox.container.runtime import container_name
from onyx.server.features.sandbox.container.state import get_container_record
from onyx.server.features.sandbox.firecracker.harness_state import last_attempt
from onyx.server.features.sandbox.harness_base import HarnessSandboxError
from onyx.server.features.sandbox.labels import (
    LABEL_DOCKER_NETWORK,
    LABEL_SANDBOX_KIND,
    SANDBOX_KIND_HARNESS,
)
from onyx.server.features.sandbox.models import HarnessSandboxKey
from tests.unit.fakes import FakeCache, FakeLock

_NETWORK = "onyx_craft_sandbox"


def _container(container_id: str, labels: dict[str, str]) -> MagicMock:
    container = MagicMock()
    container.id = container_id
    container.labels = labels
    return container


def _matches(labels: dict[str, str], wanted: list[list[str]]) -> bool:
    return all(labels.get(key) == value for key, value in wanted)


class _FakeContainers:
    """Applies ``label`` filters the way the Docker API does: every
    ``key=value`` entry must match."""

    def __init__(self, containers: list[MagicMock]) -> None:
        self._containers = containers

    def list(
        self,
        *,
        all: bool,
        filters: dict[str, list[str]],  # noqa: A002 - Docker SDK name
    ) -> list[MagicMock]:
        assert all
        wanted = [entry.split("=", 1) for entry in filters["label"]]
        return [c for c in self._containers if _matches(c.labels, wanted)]


def _labels(network: str, *, harness: bool = True) -> dict[str, str]:
    labels = {
        "onyx.app/component": "craft-sandbox",
        "app.kubernetes.io/managed-by": "onyx",
        LABEL_DOCKER_NETWORK: network,
    }
    if harness:
        labels[LABEL_SANDBOX_KIND] = SANDBOX_KIND_HARNESS
    return labels


def test_sweep_lists_only_this_deployments_harness_containers() -> None:
    docker = MagicMock()
    docker.containers = _FakeContainers(
        [
            _container("ours", _labels(_NETWORK)),
            _container("other", _labels("other_onyx_sandbox")),
            _container("craft", _labels(_NETWORK, harness=False)),
        ]
    )
    runtime = DockerRuntime.__new__(DockerRuntime)
    runtime._cleanup_docker = docker
    runtime._network_name = _NETWORK

    ids = runtime._owned_container_ids(
        [f"{LABEL_SANDBOX_KIND}={SANDBOX_KIND_HARNESS}"], deadline=float("inf")
    )

    assert ids == ["ours"]


def _harness(docker: MagicMock) -> ContainerHarnessSandbox:
    runtime = DockerRuntime(
        docker_client=docker,
        image="sandbox:test",
        network=_NETWORK,
        proxy_host="proxy",
        publish_daemon_port=False,
    )
    return ContainerHarnessSandbox(runtime=runtime, archives=None)


def test_create_name_conflict_keeps_the_existing_docker_container() -> None:
    sandbox = HarnessSandboxKey(tenant_id="tenant", sandbox_id=uuid4())
    cache = FakeCache()
    lock = FakeLock()
    assert lock.acquire()
    existing_key = SecretStr("existing-daemon-key")
    set_sandbox_daemon_key(cache, sandbox.sandbox_id, attempt=1, key=existing_key)
    existing = _container("existing", _labels(_NETWORK))
    existing.name = container_name(sandbox.sandbox_id, 1)
    docker = MagicMock(spec=DockerClient)
    docker.containers.get.return_value = existing
    response = Response()
    response.status_code = 409
    response.reason = "Conflict"
    docker.containers.create.side_effect = APIError(
        "The container name is already in use.", response=response
    )
    harness = _harness(docker)

    with pytest.raises(APIError) as raised:
        harness._create(cache, sandbox, lock)

    assert raised.value.status_code == 409
    assert docker.containers.create.call_args.kwargs["name"] == existing.name
    existing.remove.assert_not_called()
    assert get_sandbox_daemon_key(cache, sandbox.sandbox_id, attempt=1) == existing_key
    assert last_attempt(cache, sandbox.sandbox_id) == 1


def test_failed_initialization_removes_the_new_docker_container() -> None:
    sandbox = HarnessSandboxKey(tenant_id="tenant", sandbox_id=uuid4())
    cache = FakeCache()
    lock = FakeLock()
    assert lock.acquire()
    created = _container("created", _labels(_NETWORK))
    created.name = container_name(sandbox.sandbox_id, 1)
    created.attrs = {"State": {"Status": "running"}}
    created.put_archive.return_value = True
    docker = MagicMock(spec=DockerClient)
    docker.containers.create.return_value = created
    docker.containers.get.return_value = created
    harness = _harness(docker)

    with (
        patch.object(harness, "_initialize", return_value=None),
        pytest.raises(HarnessSandboxError, match="daemon did not answer"),
    ):
        harness._create(cache, sandbox, lock)

    created.remove.assert_called_once_with(force=True)
    assert get_container_record(cache, sandbox.sandbox_id) is None
    assert get_sandbox_daemon_key(cache, sandbox.sandbox_id, attempt=1) is None
