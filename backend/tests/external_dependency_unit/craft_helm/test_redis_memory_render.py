"""The bundled Redis holds queued tasks and saved sandbox sessions, which have no
TTL. Its eviction policy must never delete them, and the pod needs memory above
``maxmemory``, or the kernel stops Redis before Redis can evict.

Lives in the ``craft_helm`` shard, the lane that provides ``helm`` and builds
the chart dependencies."""

import re

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import render_chart
from tests.utils.skip_or_fail import skip_or_fail

_POLICIES_THAT_KEEP_KEYS_WITHOUT_TTL = {
    "noeviction",
    "volatile-lru",
    "volatile-lfu",
    "volatile-random",
    "volatile-ttl",
}
_MIN_LIMIT_TO_MAXMEMORY = 1.25
_MIB = 1024 * 1024


def _show(template: str) -> dict:
    result = render_chart(["--show-only", f"charts/redis/templates/{template}"])
    if result.returncode != 0:
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    return next(doc for doc in yaml.safe_load_all(result.stdout) if doc)


def _redis_config() -> dict[str, str]:
    data = _show("extra-config.yaml")["data"]["redis-additional.conf"]
    return dict(line.split(maxsplit=1) for line in data.splitlines() if line.strip())


def test_a_full_redis_keeps_keys_without_a_ttl() -> None:
    assert _redis_config()["maxmemory-policy"] in _POLICIES_THAT_KEEP_KEYS_WITHOUT_TTL


def test_the_pod_has_memory_above_maxmemory() -> None:
    resources = _show("redis-standalone.yaml")["spec"]["kubernetesConfig"]["resources"]
    limit = re.fullmatch(r"(\d+)Mi", resources["limits"]["memory"])
    maxmemory = re.fullmatch(r"(\d+)mb", _redis_config()["maxmemory"])
    assert limit and maxmemory

    # Redis reads "mb" as MiB.
    assert int(limit[1]) * _MIB >= (int(maxmemory[1]) * _MIB * _MIN_LIMIT_TO_MAXMEMORY)
