#!/usr/bin/env python3
"""Fail when a tracked test file is selected by no CI runner in test_runners.toml."""

import re
import subprocess
import tomllib
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_CONFIG = Path(__file__).resolve().parent / "test_runners.toml"
# test_a.py, tests/a_test.py, a_test.go, a.tftest.hcl, a.test.ts, a.spec.jsx,
# a.test.mjs and test-a.sh.
_TEST_FILE = re.compile(
    r"(^|/)test_[^/]*\.py$|(^|/)tests/(.*/)?[^/]*_test\.py$|_test\.go$|\.tftest\.hcl$"
    r"|\.(test|spec)\.[cm]?[jt]sx?$|(^|/)test[-_][^/]*\.sh$"
)
# A comment line or a trailing comment, but not the "//" of a URL.
_COMMENT = re.compile(r"(?:^|(?<=\s))(?:#|//).*", re.MULTILINE)
# A web Jest testMatch line, such as "**/src/lib/**/*.test.ts".
_JEST_MATCH = re.compile(r'"\*\*/([^"*]+/)\*\*/\*(\.test\.tsx?)"')
_WEB_JEST_COMMAND = "working-directory: ./web run: bun run test"
# The file name in `unittest discover -s .github/scripts -p test_a.py` and in
# `bash .github/scripts/test-a.sh`.
_SCRIPT_TEST = re.compile(
    r"(?:-s \.github/scripts -p |bash \.github/scripts/)(test\S+)"
)


def _active_text(file: Path) -> str:
    """The file without comments, with each run of whitespace as a space."""
    active = _COMMENT.sub("", file.read_text(encoding="utf-8"))
    return " ".join(active.split())


def _patterns_from_ci(root: Path) -> list[str]:
    """Paths that web Jest and the .github/scripts jobs name one by one."""
    workflows = root / ".github/workflows"
    patterns = []
    if _WEB_JEST_COMMAND in _active_text(workflows / "pr-jest-tests.yml"):
        patterns += [
            rf"web/{re.escape(directory)}.*{re.escape(suffix)}$"
            for directory, suffix in _JEST_MATCH.findall(
                _active_text(root / "web/jest.config.js")
            )
        ]
    for file in [root / ".pre-commit-config.yaml", *sorted(workflows.glob("*.yml"))]:
        patterns += [
            rf"\.github/scripts/{re.escape(name)}$"
            for name in _SCRIPT_TEST.findall(_active_text(file))
        ]
    return patterns


def check(root: Path, config_path: Path, files: list[str]) -> list[str]:
    config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    errors = []
    selected = _patterns_from_ci(root)
    for runner in config["runners"]:
        selected.append(runner["files"])
        if runner["text"] not in _active_text(root / runner["ci"]):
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
        ["git", "ls-files", "-z"], cwd=_ROOT, check=True, capture_output=True, text=True
    ).stdout.split("\0")
    errors = check(_ROOT, _CONFIG, files)
    if errors:
        print("\n".join(errors))
        print("Run each test file in a CI job. List the job in", _CONFIG.name)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
