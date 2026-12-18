"""Docker harness cleanup respects container ownership."""

from contextlib import closing
from http import HTTPStatus
from unittest.mock import MagicMock, call, patch
from uuid import UUID, uuid4

import pytest
from docker import APIClient, DockerClient
from docker.errors import APIError, NotFound
from pydantic import SecretStr
from requests import Response

from onyx.cache.interface import CacheBackend, CacheLockLostError
from onyx.microvm.registry import get_sandbox_daemon_key, set_sandbox_daemon_key
from onyx.server.features.sandbox.container.docker_runtime import DockerRuntime
from onyx.server.features.sandbox.container.harness_sandbox import (
    ContainerHarnessSandbox,
    ContainerInstance,
)
from onyx.server.features.sandbox.container.models import (
    ContainerRecord,
    ContainerSpec,
    DaemonCredentials,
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


def _harness(docker: DockerClient) -> ContainerHarnessSandbox:
    runtime = DockerRuntime(
        docker_client=docker,
        image="sandbox:test",
        network=_NETWORK,
        proxy_host="proxy",
        publish_daemon_port=False,
    )
    return ContainerHarnessSandbox(runtime=runtime, archives=None)


def _api_error(status: HTTPStatus) -> APIError:
    response = Response()
    response.status_code = status.value
    response.reason = status.phrase
    return APIError(status.phrase, response=response)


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
    docker.api = MagicMock(spec=APIClient)
    docker.containers.get.return_value = existing
    docker.api.create_container.side_effect = _api_error(HTTPStatus.CONFLICT)
    harness = _harness(docker)
    docker.containers.get.reset_mock()

    with pytest.raises(APIError) as raised:
        harness._create(cache, sandbox, lock)

    assert raised.value.status_code == 409
    assert docker.api.create_container.call_args.kwargs["name"] == existing.name
    docker.containers.get.assert_not_called()
    docker.api.remove_container.assert_not_called()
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
    docker.api = MagicMock(spec=APIClient)
    docker.api.create_container.return_value = {"Id": created.id}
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


@pytest.mark.parametrize("pause_at", ["create", "publish"])
def test_expired_start_preserves_successor_daemon_key(pause_at: str) -> None:
    sandbox = HarnessSandboxKey(tenant_id="tenant", sandbox_id=uuid4())
    cache = FakeCache()
    old_lock = FakeLock()
    assert old_lock.acquire()
    successor_lock = FakeLock()
    harness = _harness(MagicMock(spec=DockerClient))
    successor_record: ContainerRecord | None = None
    successor_key: SecretStr | None = None
    renewals = 0

    def start_successor() -> None:
        nonlocal successor_record, successor_key
        old_lock.release()
        with successor_lock:
            successor_record = harness._create(cache, sandbox, successor_lock).record
            successor_key = get_sandbox_daemon_key(cache, sandbox.sandbox_id, attempt=2)

    def create(
        spec: ContainerSpec, _credentials: DaemonCredentials, _deadline: float
    ) -> str:
        if spec.attempt == 1 and pause_at == "create":
            start_successor()
        return f"{spec.name}:8052"

    def extend(_ttl_seconds: float) -> None:
        nonlocal renewals
        renewals += 1
        if renewals == 2 and pause_at == "publish":
            start_successor()

    def initialize(
        _cache: CacheBackend,
        _sandbox_id: UUID,
        record: ContainerRecord,
        _deadline: float,
    ) -> ContainerInstance:
        return ContainerInstance(record, MagicMock())

    with (
        patch.object(old_lock, "extend", side_effect=extend),
        patch.object(harness.runtime, "create", side_effect=create),
        patch.object(harness.runtime, "delete") as delete,
        patch.object(harness, "_initialize", side_effect=initialize),
        pytest.raises(CacheLockLostError),
    ):
        harness._create(cache, sandbox, old_lock)

    assert successor_record is not None and successor_record.attempt == 2
    assert successor_key is not None
    assert get_container_record(cache, sandbox.sandbox_id) == successor_record
    assert get_sandbox_daemon_key(cache, sandbox.sandbox_id, attempt=2) == successor_key
    delete.assert_not_called()


@pytest.mark.parametrize("retry_remove", [False, True])
def test_inspect_failure_removes_the_acknowledged_container_id(
    retry_remove: bool,
) -> None:
    sandbox = HarnessSandboxKey(tenant_id="tenant", sandbox_id=uuid4())
    cache = FakeCache()
    lock = FakeLock()
    assert lock.acquire()
    container_id = "created-container-id"
    inspect_error = _api_error(HTTPStatus.INTERNAL_SERVER_ERROR)
    remove_error = _api_error(HTTPStatus.SERVICE_UNAVAILABLE)

    with (
        closing(DockerClient(base_url="http://127.0.0.1:1", version="1.44")) as docker,
        patch.object(
            docker.api,
            "inspect_container",
            side_effect=[NotFound("host"), inspect_error],
        ) as inspect,
        patch.object(docker.api, "create_container", return_value={"Id": container_id}),
        patch.object(
            docker.api,
            "remove_container",
            side_effect=[remove_error, None] if retry_remove else None,
        ) as remove,
    ):
        harness = _harness(docker)
        with (
            patch.object(harness.runtime, "prepare"),
            pytest.raises(APIError) as raised,
        ):
            harness._create(cache, sandbox, lock)

    assert raised.value is inspect_error
    assert inspect.call_args == call(container_id)
    assert remove.call_args_list == [call(container_id, force=True)] * (
        2 if retry_remove else 1
    )
    assert get_container_record(cache, sandbox.sandbox_id) is None
    assert get_sandbox_daemon_key(cache, sandbox.sandbox_id, attempt=1) is None
