"""The web server and the model servers get no backend-only credential. The
backend pods keep all of them, and a secret that a deployment adds under
``auth`` still reaches every pod.

Lives in the ``craft_helm`` shard, the lane that provides ``helm`` and builds
the chart dependencies."""

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    render_chart,
)
from tests.utils.skip_or_fail import skip_or_fail

_API = "templates/api-deployment.yaml"
_NON_BACKEND = [
    "templates/webserver-deployment.yaml",
    "templates/inference-model-deployment.yaml",
    "templates/indexing-model-deployment.yaml",
]
_ALL_SECRETS = [
    "--set=webserver.replicaCount=1",
    "--set=inferenceCapability.replicaCount=1",
    "--set=indexCapability.replicaCount=1",
    "--set=auth.oauth.enabled=true",
    "--set=auth.oauth.values.oauth_client_id=id",
    "--set=auth.oauth.values.oauth_client_secret=secret",
    "--set=auth.smtp.enabled=true",
    "--set=auth.smtp.values.smtp_pass=pass",
    "--set=auth.dbreadonly.enabled=true",
    "--set=auth.dbreadonly.values.db_readonly_user=user",
    "--set=auth.dbreadonly.values.db_readonly_password=pass",
    "--set=auth.userauth.enabled=true",
    "--set=auth.userauth.values.user_auth_secret=secret",
    "--set=auth.registry.secretName=registry",
    "--set=auth.registry.secretKeys.HF_TOKEN=hf_token",
    "--set=auth.registry.values.hf_token=token",
]


def _container(template: str, extra_args: list[str]) -> dict:
    result = render_chart([*extra_args, "--show-only", template])
    if result.returncode != 0:
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    doc = next(d for d in yaml.safe_load_all(result.stdout) if d)
    return doc["spec"]["template"]["spec"]["containers"][0]


def _secret_env_names(container: dict) -> set[str]:
    return {
        env["name"]
        for env in container.get("env", [])
        if "secretKeyRef" in env.get("valueFrom", {})
    }


@pytest.mark.parametrize("template", _NON_BACKEND)
def test_only_deployment_added_secrets_reach_the_pod(template: str) -> None:
    assert _secret_env_names(_container(template, _ALL_SECRETS)) == {"HF_TOKEN"}


def test_backend_keeps_every_secret() -> None:
    assert _secret_env_names(_container(_API, _ALL_SECRETS)) >= {
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "DB_READONLY_USER",
        "DB_READONLY_PASSWORD",
        "REDIS_PASSWORD",
        "S3_AWS_ACCESS_KEY_ID",
        "S3_AWS_SECRET_ACCESS_KEY",
        "OPENSEARCH_ADMIN_USERNAME",
        "OPENSEARCH_ADMIN_PASSWORD",
        "OAUTH_CLIENT_ID",
        "OAUTH_CLIENT_SECRET",
        "SMTP_PASS",
        "USER_AUTH_SECRET",
        "HF_TOKEN",
    }


@pytest.mark.parametrize("template", _NON_BACKEND)
def test_no_env_key_without_an_entry(template: str) -> None:
    # A null env list fails strict manifest validation.
    args = [
        "--set=webserver.replicaCount=1",
        "--set=inferenceCapability.replicaCount=1",
        "--set=indexCapability.replicaCount=1",
        "--set=inferenceCapability.numThreads=0",
    ]
    container = _container(template, args)
    assert "env" not in container or container["env"]
