"""The bundled Postgres runs with JIT off. The value must render as the string
"off": an unquoted off is a YAML boolean, which the Cluster CRD rejects.

Lives in the ``craft_helm`` shard, the lane that provides ``helm`` and builds
the chart dependencies."""

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    render_chart,
)
from tests.utils.skip_or_fail import skip_or_fail


def test_cluster_turns_jit_off() -> None:
    result = render_chart(["--show-only", "templates/postgres-cluster.yaml"])
    if result.returncode != 0:
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    cluster = yaml.safe_load(result.stdout)
    assert cluster["spec"]["postgresql"]["parameters"] == {"jit": "off"}
