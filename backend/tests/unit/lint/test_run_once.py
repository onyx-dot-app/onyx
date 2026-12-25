import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "lint" / "run_once.py"

Check = Callable[..., int]

# A Git hook exports GIT_DIR and more. With them, the commands below would change
# the repository that runs the tests.
_ENV = {
    name: value
    for name, value in os.environ.items()
    if name != "CI" and not name.startswith("GIT_")
} | {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, env=_ENV, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("a = 1\n")
    (root / "other.txt").write_text("other\n")
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "first")
    return root


@pytest.fixture
def check(repo: Path, tmp_path: Path) -> Check:
    """Run a check through the script and return how many times it has run."""
    log = tmp_path / "runs"
    log.touch()

    def run(exit_code: int = 0, edit: str = "", ci: bool = False) -> int:
        body = f"open({str(log)!r}, 'a').write('x'); {edit or 'pass'}; raise SystemExit({exit_code})"
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--input=src",
                "--stamp=deps*",
                "--",
                sys.executable,
                "-c",
                body,
            ],
            cwd=repo,
            env=_ENV | ({"CI": "true"} if ci else {}),
        )
        assert result.returncode == exit_code
        return len(log.read_text())

    return run


def test_a_pass_is_reused_through_add_and_commit(repo: Path, check: Check) -> None:
    (repo / "src" / "a.py").write_text("a = 2\n")
    (repo / "src" / "new.py").write_text("new = 1\n")
    assert check() == 1
    assert check() == 1
    _git(repo, "add", ".")
    assert check() == 1
    _git(repo, "commit", "-qm", "second")
    assert check() == 1


@pytest.mark.parametrize("change", ["edit", "add", "delete", "dependencies"])
def test_a_changed_input_runs_the_check(repo: Path, check: Check, change: str) -> None:
    assert check() == 1
    if change == "edit":
        (repo / "src" / "a.py").write_text("a = 2\n")
    elif change == "add":
        (repo / "src" / "b.py").write_text("b = 1\n")
    elif change == "delete":
        (repo / "src" / "a.py").unlink()
    else:
        (repo / "deps").mkdir()
    assert check() == 2


def test_a_file_outside_the_inputs_does_not_run_the_check(
    repo: Path, check: Check
) -> None:
    assert check() == 1
    (repo / "other.txt").write_text("changed\n")
    assert check() == 1


def test_a_failure_is_not_recorded(check: Check) -> None:
    assert check(exit_code=3) == 1
    assert check(exit_code=3) == 2


def test_an_edit_during_the_run_is_not_recorded(check: Check) -> None:
    edit = "open('src/a.py', 'a').write('b = 1\\n')"
    assert check(edit=edit) == 1
    assert check(edit=edit) == 2


def test_ci_always_runs_the_check(check: Check) -> None:
    assert check() == 1
    assert check(ci=True) == 2
