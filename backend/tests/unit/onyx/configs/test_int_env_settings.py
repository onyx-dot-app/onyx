"""An int setting that is not an integer must not stop the import of
app_configs: every service imports it. Each case imports the module in a new
process with the bad value set."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[4]


def _import_app_configs(env: dict[str, str], names: list[str]) -> dict[str, Any]:
    script = (
        "import json\n"
        "from onyx.configs import app_configs\n"
        f"print(json.dumps({{n: getattr(app_configs, n) for n in {names!r}}}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_BACKEND_DIR,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    "name",
    [
        "GOOGLE_DRIVE_QUOTA_PER_PROJECT",
        "GOOGLE_DRIVE_QUOTA_PER_USER",
        "GOOGLE_DOCS_READS_PER_PROJECT",
        "GOOGLE_DOCS_READS_PER_USER",
    ],
)
def test_a_bad_limiter_budget_turns_the_limiter_off(name: str) -> None:
    values = _import_app_configs({name: "12,000"}, ["SOURCE_API_LIMITER_ENABLED"])

    assert values == {"SOURCE_API_LIMITER_ENABLED": False}


def test_valid_limiter_budgets_keep_the_limiter_on() -> None:
    values = _import_app_configs(
        {"GOOGLE_DRIVE_QUOTA_PER_PROJECT": "12000"},
        ["SOURCE_API_LIMITER_ENABLED", "GOOGLE_DRIVE_QUOTA_PER_PROJECT"],
    )

    assert values == {
        "SOURCE_API_LIMITER_ENABLED": True,
        "GOOGLE_DRIVE_QUOTA_PER_PROJECT": 12000,
    }


@pytest.mark.parametrize(
    "name, default",
    [
        ("CELERY_WORKER_DOCCONVERSION_CONCURRENCY", 2),
        ("DOCCONVERSION_WINDOW_BATCHES", 32),
        ("DOCCONVERSION_STALL_SECONDS", 300),
    ],
)
def test_a_bad_conversion_setting_gives_its_default(name: str, default: int) -> None:
    assert _import_app_configs({name: "two"}, [name]) == {name: default}


@pytest.mark.parametrize("value", ["one-hour", "0", "-5"])
def test_a_bad_lifecycle_email_day_gives_one_day(value: str) -> None:
    name = "LIFECYCLE_EMAIL_DAY_SECONDS"

    assert _import_app_configs({name: value}, [name]) == {name: 24 * 60 * 60}


def test_a_lifecycle_email_day_can_be_shortened() -> None:
    name = "LIFECYCLE_EMAIL_DAY_SECONDS"

    assert _import_app_configs({name: "3600"}, [name]) == {name: 3600}


@pytest.mark.parametrize(
    "raw, expected", [("", 15), ("abc", 15), ("400", 400), ("0", 0)]
)
def test_a_bad_daily_invite_limit_keeps_the_default(raw: str, expected: int) -> None:
    """The setting is for cloud trials only, so a bad value must not stop a
    deployment that never reads it. 0 still turns the limit off."""
    name = "TRIAL_INVITES_PER_TENANT_PER_DAY"

    assert _import_app_configs({name: raw}, [name]) == {name: expected}
