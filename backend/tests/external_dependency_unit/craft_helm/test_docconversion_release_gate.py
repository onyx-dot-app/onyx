"""The docconversion worker exists only in Onyx images from v6.0.0 on. The
chart is published with the newest release as its appVersion, so for an
older release it must deploy no docconversion worker: that pod cannot start."""

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    CHART_DIR,
    helm_template_command,
    skip_or_fail,
)

_WORKER = "onyx-celery-worker-docconversion"
_KEDA = ["--set", "autoscaling.engine=keda"]
_AUTOSCALING = [
    "--set",
    "celery_worker_docconversion.autoscaling.enabled=true",
    "--set",
    "celery_worker_docconversion.autoscaling.minReplicas=2",
    "--set",
    "celery_worker_docconversion.podDisruptionBudget.enabled=true",
]


def _render(args: list[str], app_version: str | None, tmp_path: Path) -> list[Any]:
    command = helm_template_command(args)
    if app_version is not None:
        chart = tmp_path / "onyx"
        if not chart.exists():
            shutil.copytree(CHART_DIR, chart, symlinks=True)
            chart_yaml = chart / "Chart.yaml"
            text = chart_yaml.read_text()
            assert "\nappVersion: latest\n" in text
            chart_yaml.write_text(
                text.replace("\nappVersion: latest\n", f"\nappVersion: {app_version}\n")
            )
        command[command.index(str(CHART_DIR))] = str(chart)
        command[command.index(str(CHART_DIR / "values-ci.yaml"))] = str(
            chart / "values-ci.yaml"
        )
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _worker_kinds(docs: list[Any]) -> set[str]:
    return {d["kind"] for d in docs if d["metadata"]["name"] == _WORKER}


@pytest.mark.parametrize(
    "args,app_version",
    [
        # The published chart with the default global.version "latest".
        ([], "v5.2.0"),
        (["--set-string", "global.version=v5.2.0"], None),
        (["--set-string", "global.version=v5.1.3-dev"], None),
        (["--set-string", "celery_shared.image.tag=v5.2.0"], None),
        # The worker runs the Celery image, whatever the other tags are.
        (
            [
                "--set-string",
                "global.version=v6.0.0",
                "--set-string",
                "api.image.tag=v6.0.0",
                "--set-string",
                "celery_shared.image.tag=v5.2.0",
            ],
            None,
        ),
    ],
)
def test_a_release_before_v6_gets_no_docconversion_worker(
    args: list[str], app_version: str | None, tmp_path: Path
) -> None:
    for extra in ([], _AUTOSCALING, [*_AUTOSCALING, *_KEDA]):
        assert _worker_kinds(_render([*args, *extra], app_version, tmp_path)) == set()


@pytest.mark.parametrize(
    "args,app_version",
    [
        ([], None),
        ([], "v6.0.0"),
        (["--set-string", "global.version=v6.0.0"], None),
        (["--set-string", "global.version=edge"], None),
        (
            [
                "--set-string",
                "global.version=v5.2.0",
                "--set-string",
                "api.image.tag=v5.2.0",
                "--set-string",
                "celery_shared.image.tag=v6.0.0",
            ],
            None,
        ),
    ],
)
def test_v6_and_main_images_get_the_docconversion_worker(
    args: list[str], app_version: str | None, tmp_path: Path
) -> None:
    assert "Deployment" in _worker_kinds(_render(args, app_version, tmp_path))
    assert {"HorizontalPodAutoscaler", "PodDisruptionBudget"} <= _worker_kinds(
        _render([*args, *_AUTOSCALING], app_version, tmp_path)
    )
