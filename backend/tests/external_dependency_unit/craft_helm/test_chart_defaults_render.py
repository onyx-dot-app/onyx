"""Autoscaled components scale on CPU only, unless the values set a memory target.
An idle Python process is near its memory request, so a default memory target
holds a component at maxReplicas."""

from typing import Any

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    CHART_DIR,
    render_chart,
)
from tests.utils.skip_or_fail import skip_or_fail

_VALUES: dict[str, Any] = yaml.safe_load((CHART_DIR / "values.yaml").read_text())
_AUTOSCALED = [
    name
    for name, component in _VALUES.items()
    if isinstance(component, dict) and "autoscaling" in component
]


def _autoscaler_metrics(engine: str, extra_values: dict[str, str]) -> list[list[str]]:
    """The metric names of each autoscaler, with every component autoscaled."""
    args = ["--set", f"autoscaling.engine={engine}"]
    for name in _AUTOSCALED:
        values = {"enabled": "true", **extra_values}
        for key, value in values.items():
            args += ["--set", f"{name}.autoscaling.{key}={value}"]
    result = render_chart(args)
    if result.returncode != 0:
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    if engine == "keda":
        return [
            [trigger["type"] for trigger in doc["spec"]["triggers"]]
            for doc in docs
            if doc["kind"] == "ScaledObject"
        ]
    return [
        [metric["resource"]["name"] for metric in doc["spec"]["metrics"]]
        for doc in docs
        if doc["kind"] == "HorizontalPodAutoscaler"
    ]


@pytest.mark.parametrize("engine", ["hpa", "keda"])
def test_autoscalers_use_only_cpu_by_default(engine: str) -> None:
    assert _autoscaler_metrics(engine, {}) == [["cpu"]] * len(_AUTOSCALED)


@pytest.mark.parametrize("engine", ["hpa", "keda"])
def test_a_memory_target_in_the_values_is_used(engine: str) -> None:
    metrics = _autoscaler_metrics(engine, {"targetMemoryUtilizationPercentage": "80"})
    assert metrics == [["cpu", "memory"]] * len(_AUTOSCALED)
