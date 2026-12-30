"""The bundled Postgres. The Cluster CRD accepts only strings as parameters, and
an unquoted off is a YAML boolean.

Lives in the ``craft_helm`` shard, the lane that provides ``helm`` and builds
the chart dependencies."""

from typing import Any

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    render_chart,
)
from tests.utils.skip_or_fail import skip_or_fail


def _cluster_spec(*args: str) -> dict[str, Any]:
    result = render_chart(["--show-only", "templates/postgres-cluster.yaml", *args])
    if result.returncode != 0:
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    return yaml.safe_load(result.stdout)["spec"]


def test_default_parameters() -> None:
    assert _cluster_spec()["postgresql"]["parameters"] == {
        "jit": "off",
        "max_connections": "300",
    }


def test_reused_values_without_the_parameters_key_get_the_defaults() -> None:
    parameters = _cluster_spec("--set", "postgresql.cluster.parameters=null")[
        "postgresql"
    ]["parameters"]
    assert parameters == {"jit": "off", "max_connections": "300"}


def test_own_parameters_are_added_as_strings() -> None:
    parameters = _cluster_spec(
        "--set",
        "postgresql.cluster.parameters.max_connections=800",
        "--set",
        "postgresql.cluster.parameters.work_mem=8MB",
    )["postgresql"]["parameters"]
    assert parameters == {"jit": "off", "max_connections": "800", "work_mem": "8MB"}


def test_a_restart_does_not_wait_for_the_connection_pools() -> None:
    assert _cluster_spec()["smartShutdownTimeout"] == 0
