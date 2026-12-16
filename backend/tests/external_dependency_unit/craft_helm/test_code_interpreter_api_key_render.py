"""The api server and the Slack bot read the Code Interpreter API key from the
Secret that the code-interpreter subchart uses.

Lives in the ``craft_helm`` shard, the lane that provides ``helm`` and builds
the chart dependencies."""

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    render_chart,
    skip_or_fail,
)

_API_TEMPLATE = "templates/api-deployment.yaml"
_SLACKBOT_TEMPLATE = "templates/slackbot.yaml"
_ENV_NAME = "CODE_INTERPRETER_API_KEY"
_ENABLED = ["--set", "codeInterpreter.enabled=true", "--set", "slackbot.enabled=true"]


def _api_key_env(template: str, extra_args: list[str]) -> dict | None:
    result = render_chart([*extra_args, "--show-only", template])
    if result.returncode != 0:
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    doc = next(d for d in yaml.safe_load_all(result.stdout) if d)
    env = doc["spec"]["template"]["spec"]["containers"][0].get("env") or []
    return next((e for e in env if e["name"] == _ENV_NAME), None)


@pytest.mark.parametrize("template", [_API_TEMPLATE, _SLACKBOT_TEMPLATE])
def test_reads_the_generated_secret_by_default(template: str) -> None:
    env = _api_key_env(template, _ENABLED)
    assert env is not None
    # Optional: subchart releases before 0.5.0 do not create this Secret.
    assert env["valueFrom"]["secretKeyRef"] == {
        "name": "onyx-code-interpreter-api-key",
        "key": "api-key",
        "optional": True,
    }


def test_reads_an_existing_secret() -> None:
    env = _api_key_env(
        _API_TEMPLATE,
        [
            *_ENABLED,
            "--set",
            "code-interpreter.auth.existingSecret=my-key",
            "--set",
            "code-interpreter.auth.existingSecretKey=token",
        ],
    )
    assert env is not None
    assert env["valueFrom"]["secretKeyRef"] == {
        "name": "my-key",
        "key": "token",
        "optional": False,
    }


def test_follows_the_subchart_fullname_override() -> None:
    env = _api_key_env(
        _API_TEMPLATE, [*_ENABLED, "--set", "code-interpreter.fullnameOverride=ci"]
    )
    assert env is not None
    assert env["valueFrom"]["secretKeyRef"]["name"] == "ci-api-key"


@pytest.mark.parametrize(
    "extra_args",
    [
        ["--set", "codeInterpreter.enabled=false"],
        [*_ENABLED, "--set", "code-interpreter.auth.allowUnauthenticated=true"],
    ],
)
def test_no_key_when_interpreter_off_or_unauthenticated(
    extra_args: list[str],
) -> None:
    assert _api_key_env(_API_TEMPLATE, extra_args) is None
