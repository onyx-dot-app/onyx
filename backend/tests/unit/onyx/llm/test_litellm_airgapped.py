"""LiteLLM downloads its model list when a process imports it for the first time, so each
case needs a new process."""

import os
import subprocess
import sys

import pytest

_IMPORT_LITELLM = """
import socket
def refuse(host, *args, **kwargs):
    print("LOOKUP", host)
    raise socket.gaierror("no network")
socket.getaddrinfo = refuse
import onyx.llm.litellm_singleton
import litellm
print("MODELS", len(litellm.model_cost) > 0)
"""


@pytest.mark.parametrize(("airgapped", "lookups"), [("true", 0), ("false", 1), ("", 1)])
def test_an_airgapped_process_does_not_download_the_litellm_model_list(
    airgapped: str, lookups: int
) -> None:
    env: dict[str, str] = {
        # With a proxy, the process looks up the proxy and not GitHub.
        **{k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")},
        "PYTHONPATH": os.pathsep.join(sys.path),
        "ONYX_AIRGAPPED": airgapped,
    }
    # The conftest sets it for all other tests.
    env.pop("LITELLM_LOCAL_MODEL_COST_MAP", None)
    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_LITELLM],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("LOOKUP raw.githubusercontent.com") == lookups
    assert "MODELS True" in result.stdout
