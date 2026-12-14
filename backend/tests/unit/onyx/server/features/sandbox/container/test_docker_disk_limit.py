"""The Docker backend's writable-layer limit: the storage quota, its
fallback, and the sweep that deletes a sandbox above it."""

import time
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from docker.errors import APIError
from pydantic import SecretStr

from onyx.configs.sandbox_configs import _env_size_bytes
from onyx.server.features.sandbox.container.docker_runtime import DockerRuntime
from onyx.server.features.sandbox.container.harness_sandbox import (
    ContainerHarnessSandbox,
)
from onyx.server.features.sandbox.container.models import (
    ContainerRuntimeKind,
    ContainerSpec,
    ContainerState,
    DaemonCredentials,
    RuntimeContainer,
)

_LIMIT = 1024**3


def _spec(name: str = "harness-sandbox") -> ContainerSpec:
    return ContainerSpec(
        tenant_id="tenant_a",
        sandbox_id=uuid4(),
        attempt=1,
        name=name,
    )


def _credentials() -> DaemonCredentials:
    return DaemonCredentials(
        key=SecretStr("key"),
        cert_pem="cert",
        private_key_pem=SecretStr("private-key"),
    )


def _container(name: str) -> MagicMock:
    container = MagicMock()
    container.name = name
    container.labels = {}
    container.attrs = {
        "Created": "2026-01-01T00:00:00Z",
        "State": {
            "Status": "running",
            "Running": True,
            "StartedAt": "2026-01-01T00:00:00Z",
        },
    }
    return container


def _runtime(docker: MagicMock, *, disk_limit_bytes: int | None) -> DockerRuntime:
    with patch(
        "onyx.server.features.sandbox.container.docker_runtime.detect_compose_project",
        return_value=None,
    ):
        runtime = DockerRuntime(
            docker_client=docker,
            image="img:container",
            network="net",
            proxy_host="sandbox-proxy",
            proxy_ca_volume="ca",
            publish_daemon_port=False,
            disk_limit_bytes=disk_limit_bytes,
        )
    runtime.prepare = MagicMock()
    return runtime


def test_create_falls_back_when_the_daemon_has_no_storage_quota() -> None:
    docker = MagicMock()
    docker.containers.create.side_effect = [
        APIError("storage-opt size is not supported: quota support not available"),
        _container("sandbox-1"),
    ]
    runtime = _runtime(docker, disk_limit_bytes=_LIMIT)

    address = runtime.create(_spec(), _credentials(), time.monotonic() + 10)

    assert address == "sandbox-1:8052"
    first, second = docker.containers.create.call_args_list
    assert first.kwargs["storage_opt"] == {"size": str(_LIMIT)}
    assert "storage_opt" not in second.kwargs
    # The next create does not probe again.
    docker.containers.create.reset_mock()
    docker.containers.create.side_effect = None
    docker.containers.create.return_value = _container("sandbox-2")
    runtime.create(_spec(), _credentials(), time.monotonic() + 10)
    assert "storage_opt" not in docker.containers.create.call_args.kwargs


def test_create_keeps_the_quota_when_the_daemon_supports_it() -> None:
    docker = MagicMock()
    docker.containers.create.return_value = _container("sandbox")
    runtime = _runtime(docker, disk_limit_bytes=_LIMIT)

    runtime.create(_spec(), _credentials(), time.monotonic() + 10)

    assert docker.containers.create.call_args.kwargs["storage_opt"] == {
        "size": str(_LIMIT)
    }


def test_create_does_not_retry_other_api_errors() -> None:
    docker = MagicMock()
    docker.containers.create.side_effect = APIError("No such image")
    runtime = _runtime(docker, disk_limit_bytes=_LIMIT)

    with pytest.raises(APIError):
        runtime.create(_spec(), _credentials(), time.monotonic() + 10)

    assert docker.containers.create.call_count == 1


def test_list_containers_marks_the_containers_over_the_limit() -> None:
    runtime = DockerRuntime.__new__(DockerRuntime)
    runtime._network_name = "net"
    runtime._publish = False
    runtime._port = 8052
    runtime._disk_limit_bytes = 100
    runtime._cleanup_docker = MagicMock()
    runtime._cleanup_docker.api.containers.return_value = [
        {"Id": "small", "SizeRw": 100},
        {"Id": "large", "SizeRw": 101},
        {"Id": "unknown", "SizeRw": None},
    ]
    containers = {name: _container(name) for name in ("small", "large", "unknown")}
    runtime._docker = MagicMock()
    runtime._docker.containers.get.side_effect = containers.__getitem__

    found = {c.name: c for c in runtime.list_containers(time.monotonic() + 10)}

    assert found["small"].size_rw == 100
    assert found["small"].disk_limit_exceeded is False
    assert found["large"].size_rw == 101
    assert found["large"].disk_limit_exceeded is True
    assert found["unknown"].disk_limit_exceeded is False


def test_sweep_deletes_a_container_over_the_disk_limit() -> None:
    over = RuntimeContainer(
        name="harness-over",
        tenant_id="tenant_a",
        sandbox_id=uuid4(),
        attempt=1,
        state=ContainerState.RUNNING,
        address="harness-over:8052",
        created_at=datetime.now(UTC),
        size_rw=2 * _LIMIT,
        disk_limit_exceeded=True,
    )
    runtime = MagicMock()
    runtime.kind = ContainerRuntimeKind.DOCKER
    runtime.list_containers.return_value = [over]
    sandbox = ContainerHarnessSandbox(
        runtime=runtime,
        archives=None,
        idle_timeout_seconds=0,
        start_timeout_seconds=1,
        turn_end_save_interval_seconds=0,
        orphan_grace_seconds=900,
    )

    with patch(
        "onyx.server.features.sandbox.container.harness_sandbox.meter_running_sandboxes"
    ):
        idle = sandbox.sweep(time.monotonic() + 10)

    assert idle == []
    runtime.delete.assert_called_once_with(over.name)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("20g", 20 * _LIMIT),
        ("20Gi", 20 * _LIMIT),
        ("512m", 512 * 1024**2),
        ("2147483648", 2 * _LIMIT),
        ("0", None),
        ("", 20 * _LIMIT),
        ("not-a-size", 20 * _LIMIT),
    ],
)
def test_the_disk_limit_setting_parses_sizes(raw: str, expected: int | None) -> None:
    assert _env_size_bytes("SANDBOX_DOCKER_DISK_LIMIT", raw, 20 * _LIMIT) == expected
