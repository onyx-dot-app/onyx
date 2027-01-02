"""A server that has not loaded a model must not pay for torch (about 280 MB)."""

import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import torch

from model_server import encoders, utils
from model_server.constants import GPUStatus

_BACKEND_DIR = Path(__file__).resolve().parents[3]
_START_SERVER = """
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient

from model_server.main import app

with patch("ctypes.CDLL", side_effect=OSError), patch(
    "sys.platform", "linux"
), TestClient(app) as client:
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/gpu-status").json()["type"] == "none"
print(sorted({"torch", "transformers", "sentence_transformers", "litellm"} & sys.modules.keys()))
"""


def test_server_without_gpu_starts_without_torch(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _START_SERVER],
        cwd=tmp_path,
        env={"PYTHONPATH": str(_BACKEND_DIR)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "[]"


def test_simultaneous_first_loads_set_up_torch_once() -> None:
    models = [f"custom/model-{i % 2}" for i in range(20)]
    second_setup = threading.Event()

    def set_up_slowly() -> None:
        # Without the lock, the load of the other model gets here during the wait.
        if set_up.call_count > 1:
            second_setup.set()
        second_setup.wait(timeout=0.5)

    with (
        patch.object(encoders, "_GLOBAL_MODELS_DICT", {}),
        patch.object(encoders, "_TORCH_IS_SET_UP", False),
        patch.object(encoders, "load_embedding_model", return_value=MagicMock()),
        patch.object(torch, "set_num_threads"),
        patch(
            "transformers.logging.set_verbosity_error", side_effect=set_up_slowly
        ) as set_up,
        ThreadPoolExecutor(len(models)) as callers,
    ):
        list(
            callers.map(lambda model: encoders.get_embedding_model(model, 512), models)
        )
    set_up.assert_called_once()


@pytest.mark.parametrize(
    ("platform", "has_driver", "cuda", "mps", "expected"),
    [
        ("linux", True, True, False, GPUStatus.CUDA),
        ("linux", True, False, False, GPUStatus.NONE),
        ("linux", False, True, False, GPUStatus.NONE),
        ("darwin", False, False, True, GPUStatus.MAC_MPS),
    ],
    ids=["gpu", "driver without a gpu", "no driver", "mac"],
)
def test_gpu_type(
    platform: str,
    has_driver: bool,
    cuda: bool,
    mps: bool,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(utils.sys, "platform", platform)
    monkeypatch.setattr(
        utils.ctypes, "CDLL", MagicMock(side_effect=None if has_driver else OSError)
    )
    monkeypatch.setattr(torch.cuda, "is_available", lambda: cuda)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: mps)
    assert utils.get_gpu_type() == expected
