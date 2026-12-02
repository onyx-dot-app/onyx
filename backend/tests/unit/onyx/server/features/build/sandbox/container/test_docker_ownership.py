"""The Docker harness sweep lists only this deployment's sandbox containers."""

from unittest.mock import MagicMock

from onyx.server.features.build.sandbox.container.docker_runtime import DockerRuntime
from onyx.server.features.build.sandbox.labels import (
    LABEL_DOCKER_NETWORK,
    LABEL_SANDBOX_KIND,
    SANDBOX_KIND_HARNESS,
)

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
            # Another Onyx deployment on the same Docker host.
            _container("other", _labels("other_onyx_sandbox")),
            # A leftover Craft sandbox.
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
