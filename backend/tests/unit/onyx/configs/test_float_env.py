"""A float setting that is not a number must not stop the import of the
configuration modules: every service imports them."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from onyx.configs.app_configs import _float_env_or_default

_BACKEND_DIR = Path(__file__).resolve().parents[4]


def test_unset_and_empty_values_use_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SOME_BUDGET", raising=False)
    assert _float_env_or_default("SOME_BUDGET", 1.5) == 1.5
    monkeypatch.setenv("SOME_BUDGET", "")
    assert _float_env_or_default("SOME_BUDGET", 1.5) == 1.5


def test_number_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_BUDGET", "0.25")
    assert _float_env_or_default("SOME_BUDGET", 1.5) == 0.25


def test_bad_value_is_logged_and_uses_the_default(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SOME_BUDGET", "soon")
    assert _float_env_or_default("SOME_BUDGET", 1.5) == 1.5
    assert "SOME_BUDGET='soon' is not a number" in caplog.text


def test_bad_recheck_budget_does_not_stop_the_ee_import() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from ee.onyx.configs import app_configs\n"
            "print(app_configs.PERSONAL_INDEX_RECHECK_BUDGET_S)\n",
        ],
        cwd=_BACKEND_DIR,
        env={**os.environ, "PERSONAL_INDEX_RECHECK_BUDGET_S": "soon"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "1.5"
