"""Pods that make no Kubernetes API call get no service account token. An
install whose values show a possible user of the token keeps it, and
``automountServiceAccountToken`` on the component overrides both.

Lives in the ``craft_helm`` shard, the lane that provides ``helm`` and builds
the chart dependencies."""

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    render_chart,
)
from tests.utils.skip_or_fail import skip_or_fail

_NO_TOKEN = {
    "webserver": "web-server",
    "inferenceCapability": "inference-model",
    "indexCapability": "indexing-model",
    "celery_beat": "celery-beat",
    "mcpServer": "mcp-server",
    "webhookServer": "webhook-server",
    "discordbot": "discordbot",
    "objectStore": "object-store",
}
# The Slack bot runs chat turns in its own process, and a turn can start a
# sandbox pod.
_TOKEN = {
    "api-server",
    "slackbot",
    "celery-worker-heavy",
    "celery-worker-light",
    "celery-worker-primary",
    "celery-worker-scheduled-tasks",
}
_ENABLED = [
    "--set=webserver.replicaCount=1",
    "--set=inferenceCapability.replicaCount=1",
    "--set=indexCapability.replicaCount=1",
    "--set=mcpServer.enabled=true",
    "--set=webhookServer.enabled=true",
    "--set=discordbot.enabled=true",
    "--set=slackbot.enabled=true",
]


def _automount(extra_args: list[str] | None = None) -> dict[str, bool | None]:
    """automountServiceAccountToken of each Deployment, None when not set."""
    result = render_chart([*_ENABLED, *(extra_args or [])])
    if result.returncode != 0:
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    return {
        doc["metadata"]["name"].removeprefix("onyx-"): doc["spec"]["template"][
            "spec"
        ].get("automountServiceAccountToken")
        for doc in yaml.safe_load_all(result.stdout)
        if doc and doc["kind"] == "Deployment"
    }


def test_only_pods_without_api_calls_lose_the_token() -> None:
    automount = _automount()
    assert {automount[name] for name in _NO_TOKEN.values()} == {False}
    assert {automount[name] for name in _TOKEN} == {None}


def test_override_restores_the_token() -> None:
    automount = _automount(
        [f"--set={key}.automountServiceAccountToken=true" for key in _NO_TOKEN]
    )
    assert {automount[name] for name in _NO_TOKEN.values()} == {True}


def test_pod_annotations_leave_the_token_to_the_service_account() -> None:
    # The Vault agent injector refuses a pod without the token mount.
    annotation = "podAnnotations.vault\\.hashicorp\\.com/agent-inject"
    automount = _automount(
        [
            f"--set-string=webserver.{annotation}=true",
            f"--set-string=objectStore.{annotation}=true",
            f"--set-string=mcpServer.{annotation}=true",
            "--set=mcpServer.automountServiceAccountToken=false",
        ]
    )
    assert automount["web-server"] is None
    assert automount["object-store"] is None
    assert automount["mcp-server"] is False
    assert automount["discordbot"] is False


def test_token_path_in_the_config_leaves_the_token_to_the_service_account() -> None:
    path = "/var/run/secrets/kubernetes.io/serviceaccount/token"
    automount = _automount([f"--set=configMap.AWS_WEB_IDENTITY_TOKEN_FILE={path}"])
    assert {automount[name] for name in _NO_TOKEN.values()} == {None}


def test_reused_values_without_the_key() -> None:
    # `helm upgrade --reuse-values` keeps values from before the key existed.
    automount = _automount(
        [f"--set={key}.automountServiceAccountToken=null" for key in _NO_TOKEN]
    )
    assert {automount[name] for name in _NO_TOKEN.values()} == {False}
