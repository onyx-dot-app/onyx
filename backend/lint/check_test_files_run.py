#!/usr/bin/env python3
"""Fail when a tracked test file is selected by no CI runner in test_runners.toml."""

import re
import subprocess
import tomllib
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_CONFIG = Path(__file__).resolve().parent / "test_runners.toml"
_TEST_FILE = re.compile(
    r"(^|/)test_[^/]*\.py$|/tests/(.*/)?[^/]*_test\.py$|_test\.go$|\.tftest\.hcl$"
    r"|\.(test|spec)\.[cm]?[jt]sx?$|(^|/)test[-_][^/]*\.sh$"
)


def _patterns_from_ci(root: Path) -> list[str]:
    """Paths that web Jest and the .github/scripts jobs name one by one."""
    jest = (root / "web/jest.config.js").read_text(encoding="utf-8")
    patterns = [
        rf"web/{re.escape(directory)}.*{re.escape(suffix)}$"
        for directory, suffix in re.findall(
            r'^\s*"\*\*/([^"*]+/)\*\*/\*(\.test\.tsx?)"', jest, re.MULTILINE
        )
    ]
    workflows = sorted((root / ".github/workflows").glob("*.yml"))
    for file in [root / ".pre-commit-config.yaml", *workflows]:
        patterns += [
            rf"\.github/scripts/{re.escape(name)}$"
            for name in re.findall(
                r"(?:-s \.github/scripts -p |bash \.github/scripts/)(test\S+)",
                file.read_text(encoding="utf-8"),
            )
        ]
    return patterns


def check(root: Path, config_path: Path, files: list[str]) -> list[str]:
    config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    errors = []
    selected = _patterns_from_ci(root)
    for runner in config["runners"]:
        selected.append(runner["files"])
        if runner["text"] not in (root / runner["ci"]).read_text(encoding="utf-8"):
            errors.append(f"{runner['ci']} no longer contains: {runner['text']}")

    unused = set(config["not_run"])
    for file in filter(_TEST_FILE.search, files):
        if any(re.match(pattern, file) for pattern in selected):
            continue
        excuses = {pattern for pattern in config["not_run"] if re.match(pattern, file)}
        unused -= excuses
        if not excuses:
            errors.append(f"{file}: no CI job runs this test file")
    errors += [f"Remove the stale not_run entry: {entry}" for entry in sorted(unused)]
    return errors


def main() -> int:
    files = subprocess.run(
        ["git", "ls-files"], cwd=_ROOT, check=True, capture_output=True, text=True
    ).stdout.splitlines()
    errors = check(_ROOT, _CONFIG, files)
    if errors:
        print("\n".join(errors))
        print("Run each test file in a CI job. List the job in", _CONFIG.name)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
