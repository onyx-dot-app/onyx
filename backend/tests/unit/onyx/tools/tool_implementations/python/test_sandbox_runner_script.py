"""The runner script's manifest mode, run with this host's Python."""

import json
import subprocess
import sys
from pathlib import Path

from onyx.tools.tool_implementations.python.sandbox_runner import _RUNNER


def test_a_file_over_the_hash_limit_is_listed_without_reading_it(
    tmp_path: Path,
) -> None:
    runner = tmp_path / "runner.py"
    runner.write_text(_RUNNER)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "aaa.bin").write_bytes(b"x" * 64)
    (workspace / "report.csv").write_bytes(b"a,b\n")

    out = subprocess.run(
        [sys.executable, str(runner), "--manifest", str(workspace), "10", "16"],
        check=True,
        capture_output=True,
    )
    manifest = json.loads(out.stdout)

    entries = {e["path"]: e for e in manifest["entries"]}
    assert entries["aaa.bin"] == {"path": "aaa.bin", "size": 64, "sha256": ""}
    assert entries["report.csv"]["sha256"]
    assert manifest["skipped"] == 0
