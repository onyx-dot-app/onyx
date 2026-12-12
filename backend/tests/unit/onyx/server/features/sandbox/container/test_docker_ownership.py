"""The Docker harness sweep lists only this deployment's sandbox containers."""

from unittest.mock import MagicMock

from onyx.server.features.sandbox.container.docker_runtime import DockerRuntime
from onyx.server.features.sandbox.labels import (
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


class _FakeApi:
    """Applies ``label`` filters the way the Docker API does: every
    ``key=value`` entry must match."""

    def __init__(self, containers: list[MagicMock]) -> None:
        self._containers = containers
        self.sizes: list[bool] = []

    def containers(
        self,
        *,
        all: bool,  # noqa: A002 - Docker SDK name
        filters: dict[str, list[str]],
        size: bool,
    ) -> list[dict[str, object]]:
        assert all
        self.sizes.append(size)
        wanted = [entry.split("=", 1) for entry in filters["label"]]
        return [
            {"Id": c.id, "Labels": c.labels, "SizeRw": 4096}
            for c in self._containers
            if _matches(c.labels, wanted)
        ]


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
    api = _FakeApi(
        [
            _container("ours", _labels(_NETWORK)),
            _container("other", _labels("other_onyx_sandbox")),
            _container("craft", _labels(_NETWORK, harness=False)),
        ]
    )
    docker = MagicMock()
    docker.api = api
    runtime = DockerRuntime.__new__(DockerRuntime)
    runtime._cleanup_docker = docker
    runtime._network_name = _NETWORK

    listed = runtime._owned_containers(
        [f"{LABEL_SANDBOX_KIND}={SANDBOX_KIND_HARNESS}"],
        deadline=float("inf"),
        size=True,
    )

    assert [item["Id"] for item in listed] == ["ours"]
    assert listed[0]["SizeRw"] == 4096
    assert api.sizes == [True]
