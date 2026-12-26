"""The chart sets OMP_NUM_THREADS on a model server only when numThreads is a
positive count and the server has no CPU limit. Torch reads OMP_NUM_THREADS in
every model server image. With a CPU limit, the model server sizes its threads
from the limit.

Lives in the ``craft_helm`` shard, the lane that provides ``helm`` and builds
the chart dependencies."""

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    render_chart,
)
from tests.utils.skip_or_fail import skip_or_fail

_INFERENCE = "templates/inference-model-deployment.yaml"
_INDEXING = "templates/indexing-model-deployment.yaml"
_ENABLED = [
    "--set",
    "inferenceCapability.replicaCount=1",
    "--set",
    "indexCapability.replicaCount=1",
]


def _num_threads(template: str, extra_args: list[str]) -> str | None:
    """The OMP_NUM_THREADS value of the template's container, or None."""
    result = render_chart([*_ENABLED, *extra_args, "--show-only", template])
    if result.returncode != 0:
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    doc = next(d for d in yaml.safe_load_all(result.stdout) if d)
    container = doc["spec"]["template"]["spec"]["containers"][0]
    env_vars = container.get("env") or []
    values = [env.get("value") for env in env_vars if env["name"] == "OMP_NUM_THREADS"]
    assert len(values) <= 1
    return values[0] if values else None


def test_defaults_set_the_thread_bound() -> None:
    assert _num_threads(_INFERENCE, []) == "4"
    assert _num_threads(_INDEXING, []) == "6"


@pytest.mark.parametrize(
    ("template", "key"),
    [(_INFERENCE, "inferenceCapability"), (_INDEXING, "indexCapability")],
)
def test_cpu_limit_leaves_the_threads_to_the_limit(template: str, key: str) -> None:
    assert _num_threads(template, ["--set", f"{key}.resources.limits.cpu=3"]) is None


@pytest.mark.parametrize(
    ("template", "key"),
    [(_INFERENCE, "inferenceCapability"), (_INDEXING, "indexCapability")],
)
@pytest.mark.parametrize(
    "value_args",
    [
        ["--set", "{key}.numThreads="],
        ["--set", "{key}.numThreads=null"],
        ["--set", "{key}.numThreads=0"],
        ["--set-string", "{key}.numThreads=0"],
    ],
)
def test_empty_or_zero_num_threads_sets_no_env(
    template: str, key: str, value_args: list[str]
) -> None:
    args = [arg.format(key=key) for arg in value_args]
    assert _num_threads(template, args) is None
