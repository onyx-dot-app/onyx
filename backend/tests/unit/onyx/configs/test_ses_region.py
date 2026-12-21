"""SES_REGION falls back to AWS_REGION, which botocore does not read. Each case
imports app_configs in a new process with only the given region variables."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[4]
_REGION_VARS = ("SES_REGION", "AWS_REGION", "AWS_DEFAULT_REGION")


def _ses_region(env: dict[str, str]) -> str | None:
    base_env = {k: v for k, v in os.environ.items() if k not in _REGION_VARS}
    script = (
        "import json\n"
        "from onyx.configs import app_configs\n"
        "print(json.dumps(app_configs.SES_REGION))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_BACKEND_DIR,
        env={**base_env, **env},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"AWS_REGION": "eu-west-1"}, "eu-west-1"),
        ({"SES_REGION": "us-east-1", "AWS_REGION": "eu-west-1"}, "us-east-1"),
        ({"AWS_DEFAULT_REGION": "ap-south-1"}, None),
        ({}, None),
    ],
)
def test_ses_region_resolution(env: dict[str, str], expected: str | None) -> None:
    assert _ses_region(env) == expected
