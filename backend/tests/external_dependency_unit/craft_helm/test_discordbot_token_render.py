"""``discordbot.botToken`` reaches the bot through a Secret, never as a literal
in the pod spec, and a new token restarts the bot.

Lives in the ``craft_helm`` shard, the lane that provides ``helm`` and builds
the chart dependencies."""

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    render_chart,
)
from tests.utils.skip_or_fail import skip_or_fail

_DEPLOYMENT = "onyx-discordbot"
_SECRET = "onyx-discordbot-token"


def _render(*args: str) -> tuple[dict, dict | None]:
    """The bot Deployment and the chart's token Secret, None when not rendered."""
    result = render_chart(["--set=discordbot.enabled=true", *args])
    if result.returncode != 0:
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    docs = {
        (doc["kind"], doc["metadata"]["name"]): doc
        for doc in yaml.safe_load_all(result.stdout)
        if doc
    }
    return docs["Deployment", _DEPLOYMENT], docs.get(("Secret", _SECRET))


def _token_env(deployment: dict) -> list[dict]:
    env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
    return [entry for entry in env if entry["name"] == "DISCORD_BOT_TOKEN"]


def _secret_ref(name: str, key: str) -> list[dict]:
    return [
        {
            "name": "DISCORD_BOT_TOKEN",
            "valueFrom": {"secretKeyRef": {"name": name, "key": key}},
        }
    ]


def test_token_value_renders_into_a_secret() -> None:
    deployment, secret = _render("--set=discordbot.botToken=bot-token-1")
    assert secret is not None
    assert secret["stringData"] == {"token": "bot-token-1"}
    assert _token_env(deployment) == _secret_ref(_SECRET, "token")
    assert "bot-token-1" not in yaml.safe_dump(deployment)


def test_new_token_restarts_the_bot() -> None:
    first, _ = _render("--set=discordbot.botToken=bot-token-1")
    second, _ = _render("--set=discordbot.botToken=bot-token-2")
    assert first["spec"]["template"] != second["spec"]["template"]


def test_existing_secret_wins_over_the_value() -> None:
    deployment, secret = _render(
        "--set=discordbot.botToken=bot-token-1",
        "--set=discordbot.botTokenSecretName=mine",
        "--set=discordbot.botTokenSecretKey=key",
    )
    assert secret is None
    assert _token_env(deployment) == _secret_ref("mine", "key")


def test_no_token_renders_no_secret() -> None:
    deployment, secret = _render()
    assert secret is None
    assert _token_env(deployment) == []
