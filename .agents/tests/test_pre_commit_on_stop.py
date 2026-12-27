"""Exercise turn hooks with real Git repositories and a controlled prek."""

import fcntl
import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

_HOOK = Path(__file__).resolve().parents[2] / ".agents/hooks/pre_commit_on_stop.py"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(repo: Path, name: str, content: str = "new\n") -> None:
    (repo / name).write_text(content)
    _git(repo, "add", name)
    _git(repo, "commit", "-qm", f"Update {name}")


def _run(
    repo: Path,
    event: str,
    stop_hook_active: bool = False,
    session: str = "test",
    **fields: Any,
) -> subprocess.CompletedProcess[str]:
    payload: dict[str, Any] = {
        "cwd": str(repo),
        "session_id": session,
        "hook_event_name": event,
        **fields,
    }
    if stop_hook_active:
        payload["stop_hook_active"] = True
    return subprocess.run(
        [sys.executable, str(_HOOK)],
        cwd=repo,
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=30,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, value in {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }.items():
        monkeypatch.setenv(name, value)
    for name in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-qb", "main")
    _commit(repo, "base.txt")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable = bin_dir / "prek"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "with Path(os.environ['CHECKED_FILES']).open('a') as log:\n"
        "    log.write(json.dumps({'cwd': os.getcwd(), 'files': sys.argv[3:]}) + '\\n')\n"
        "if os.environ.get('REWRITE'):\n"
        "    Path(sys.argv[3]).write_text('formatted\\n')\n"
        "sys.exit(int(os.environ.get('CHECK_EXIT', '0')))\n"
    )
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CHECKED_FILES", str(tmp_path / "checked.json"))
    return repo


def _prek_runs(repo: Path) -> list[dict[str, Any]]:
    path = repo.parent / "checked.json"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _checked(repo: Path) -> set[str]:
    return {path for run in _prek_runs(repo) for path in run["files"]}


def _checked_checkouts(repo: Path) -> set[Path]:
    return {Path(run["cwd"]).resolve() for run in _prek_runs(repo)}


def _tool_edit(
    repo: Path,
    session: str,
    name: str,
    tool: str = "Edit",
    cwd: Path | None = None,
    write: bool = True,
    succeeds: bool = True,
) -> None:
    """Edit `repo / name` as an edit tool does: PreToolUse, the edit, PostToolUse.

    `cwd` is the checkout the session started in; by default, `repo`. A tool that
    fails or is denied gets no PostToolUse. `tool="delete"` deletes the file with
    a patch.
    """
    action = "Delete" if tool == "delete" else "Update"
    tool_input = {
        "Edit": {"file_path": str(repo / name)},
        "NotebookEdit": {"notebook_path": str(repo / name)},
    }.get(
        tool,
        {
            "command": f"*** Begin Patch\n*** {action} File: {repo / name}\n*** End Patch"
        },
    )
    for event in ("PreToolUse", "PostToolUse") if succeeds else ("PreToolUse",):
        result = _run(cwd or repo, event, session=session, tool_input=tool_input)
        assert result.returncode == 0, result.stderr
        if event == "PreToolUse" and write and succeeds:
            if tool == "delete":
                (repo / name).unlink()
            else:
                (repo / name).write_text(f"edited by {session}\n")


def _start(repo: Path, session: str = "test") -> None:
    """Start a turn whose edit tools write in `repo`.

    The stop checks only checkouts that the turn's edit tools changed. The tool
    edit here names a file that no step creates, so the checked files are the
    ones the test changes.
    """
    assert _run(repo, "UserPromptSubmit", session=session).returncode == 0
    _tool_edit(repo, session, "never-written.txt", write=False)


def _stop(repo: Path) -> None:
    result = _run(repo, "Stop")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("operation", ["checkout", "merge", "rebase"])
def test_branch_updates_exclude_imported_files(repo: Path, operation: str) -> None:
    _git(repo, "checkout", "-qb", "upstream")
    _commit(repo, "upstream.txt")
    _git(repo, "checkout", "-q", "main")
    if operation == "rebase":
        _commit(repo, "old-local.txt")
    _start(repo)
    _git(repo, operation, "upstream")
    _commit(repo, "local.txt")
    _stop(repo)
    assert _checked(repo) == {"local.txt"}


def test_pull_excludes_upstream_lockfile(repo: Path, tmp_path: Path) -> None:
    remote = tmp_path / "remote"
    _git(tmp_path, "clone", "-q", str(repo), str(remote))
    _commit(remote, "bun.lock")
    _start(repo)
    _git(repo, "pull", "--ff-only", str(remote), "main")
    _stop(repo)
    assert _checked(repo) == set()


def test_commit_before_rebase_is_still_checked(repo: Path) -> None:
    _git(repo, "checkout", "-qb", "upstream")
    _commit(repo, "upstream.txt")
    _git(repo, "checkout", "-q", "main")
    _start(repo)
    _commit(repo, "local.txt")
    _git(repo, "rebase", "upstream")
    _stop(repo)
    assert _checked(repo) == {"local.txt"}


def test_amend_checks_only_new_changes(repo: Path) -> None:
    _commit(repo, "old.txt")
    _start(repo)
    (repo / "new.txt").write_text("new")
    _git(repo, "add", "new.txt")
    _git(repo, "commit", "--amend", "--no-edit")
    _stop(repo)
    assert _checked(repo) == {"new.txt"}


def test_dirty_baseline_and_untracked_edits(repo: Path) -> None:
    (repo / "scratch.txt").write_text("keep")
    (repo / "base.txt").write_text("old edit")
    _start(repo)
    (repo / "base.txt").write_text("new edit")
    (repo / "new.txt").write_text("new")
    _stop(repo)
    assert _checked(repo) == {"base.txt", "new.txt"}


def test_expired_reflog_does_not_check_imported_files(repo: Path) -> None:
    _start(repo)
    _git(repo, "reflog", "expire", "--expire=all", "--all")
    (repo / "new.txt").write_text("new")
    _stop(repo)
    assert _checked(repo) == {"new.txt"}


def _add_brief(repo: Path) -> None:
    script = repo / ".agents/feature-map/stale_docs.py"
    script.parent.mkdir(parents=True)
    script.write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "base = args[args.index('--base') + 1] if '--base' in args else ''\n"
        "Path(os.environ['CHECKED_FILES']).with_name('base.txt').write_text(base)\n"
        "print('Brief for', *args[args.index('--') + 1 :])\n"
    )
    _git(repo, "add", ".agents")
    _git(repo, "commit", "-qm", "Add brief")


def test_brief_blocks_the_stop_once(repo: Path) -> None:
    _add_brief(repo)
    _start(repo)
    (repo / "base.txt").write_text("edit")
    result = _run(repo, "Stop")
    assert result.returncode == 0
    # The turn's files only; the brief script finds the branch's documents itself.
    assert json.loads(result.stdout) == {
        "decision": "block",
        "reason": "Brief for base.txt",
    }
    assert result.stderr == ""

    second = _run(repo, "Stop", stop_hook_active=True)
    assert (second.returncode, second.stdout, second.stderr) == (0, "", "")


def test_stop_after_a_brief_checks_the_edits_once(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_brief(repo)
    _start(repo)
    (repo / "base.txt").write_text("edit")
    assert json.loads(_run(repo, "Stop").stdout)["decision"] == "block"

    (repo / "doc.md").write_text("edit")
    monkeypatch.setenv("CHECK_EXIT", "1")
    second = _run(repo, "Stop", stop_hook_active=True)
    assert second.returncode == 2
    assert "prek failed" in second.stderr
    assert "Brief for" not in second.stderr
    assert _checked(repo) == {"base.txt", "doc.md"}

    third = _run(repo, "Stop", stop_hook_active=True)
    assert (third.returncode, third.stdout, third.stderr) == (0, "", "")


def test_continued_stop_without_a_brief_does_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(repo)
    (repo / "base.txt").write_text("edit")
    monkeypatch.setenv("CHECK_EXIT", "1")
    assert _run(repo, "Stop").returncode == 2
    (repo.parent / "checked.json").unlink()
    result = _run(repo, "Stop", stop_hook_active=True)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert _checked(repo) == set()


def test_brief_follows_a_pre_commit_failure(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_brief(repo)
    _start(repo)
    (repo / "base.txt").write_text("edit")
    monkeypatch.setenv("CHECK_EXIT", "1")
    result = _run(repo, "Stop")
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.index("prek failed") < result.stderr.index("Brief for")

    (repo / "doc.md").write_text("edit")
    monkeypatch.setenv("CHECK_EXIT", "0")
    (repo.parent / "checked.json").unlink()
    second = _run(repo, "Stop", stop_hook_active=True)
    assert second.returncode == 0
    assert _checked(repo) == {"base.txt", "doc.md"}


@pytest.mark.parametrize("failure", ["CHECK_EXIT", "REWRITE"])
def test_failures_and_rewrites_still_block(
    repo: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    _start(repo)
    (repo / "base.txt").write_text("edit")
    monkeypatch.setenv(failure, "1")
    result = _run(repo, "Stop")
    assert result.returncode == 2
    assert "prek failed" in result.stderr


@pytest.mark.parametrize("operation", ["cherry-pick", "revert"])
def test_explicit_commit_operations_are_checked(repo: Path, operation: str) -> None:
    _git(repo, "checkout", "-qb", "topic")
    _commit(repo, "base.txt", "topic edit\n")
    commit = _git(repo, "rev-parse", "HEAD")
    if operation == "cherry-pick":
        _git(repo, "checkout", "-q", "main")
    _start(repo)
    _git(repo, operation, "--no-edit", commit)
    _stop(repo)
    assert _checked(repo) == {"base.txt"}


_CONFLICT_COMMANDS = {
    "cherry-pick": ["cherry-pick", "upstream"],
    "merge": ["merge", "upstream"],
    "rebase": ["rebase", "upstream"],
    "rebase-with-commit": ["rebase", "upstream"],
}


def _conflict(repo: Path, operation: str) -> None:
    result = subprocess.run(
        ["git", *_CONFLICT_COMMANDS[operation]],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0, result.stdout


def _resolve(repo: Path, operation: str) -> None:
    (repo / "base.txt").write_text("resolved\n")
    _git(repo, "add", "base.txt")
    if operation in ("merge", "rebase-with-commit"):
        _git(repo, "commit", "-q", "--no-edit")
    if operation != "merge":
        command = "cherry-pick" if operation == "cherry-pick" else "rebase"
        _git(repo, "-c", "core.editor=true", command, "--continue")


def _diverge(repo: Path) -> None:
    _git(repo, "checkout", "-qb", "upstream")
    _commit(repo, "upstream.txt")
    _commit(repo, "base.txt", "upstream edit\n")
    _git(repo, "checkout", "-q", "main")


@pytest.mark.parametrize("operation", list(_CONFLICT_COMMANDS))
def test_conflict_resolutions_are_checked(repo: Path, operation: str) -> None:
    _diverge(repo)
    (repo / "local.txt").write_text("local\n")
    _git(repo, "add", "local.txt")
    _commit(repo, "base.txt", "local edit\n")
    _start(repo)
    _conflict(repo, operation)
    _resolve(repo, operation)
    _stop(repo)
    replayed = {"local.txt"} if operation.startswith("rebase") else set()
    assert _checked(repo) == {"base.txt"} | replayed


def test_clean_autosquash_checks_nothing(repo: Path) -> None:
    _commit(repo, "local.txt")
    _commit(repo, "other.txt")
    (repo / "local.txt").write_text("fixed\n")
    _git(repo, "commit", "-qam", "fixup! Update local.txt")
    _start(repo)
    _git(
        repo,
        "-c",
        "sequence.editor=true",
        "rebase",
        "-qi",
        "--autosquash",
        "HEAD~3",
    )
    _stop(repo)
    assert _checked(repo) == set()


def test_unrelated_history_merge_checks_only_resolutions(repo: Path) -> None:
    _git(repo, "checkout", "-q", "--orphan", "unrelated")
    _git(repo, "rm", "-rfq", ".")
    _commit(repo, "imported.txt")
    _git(repo, "checkout", "-q", "main")
    _start(repo)
    _git(repo, "merge", "-q", "--no-commit", "--allow-unrelated-histories", "unrelated")
    _git(repo, "commit", "-q", "--no-edit")
    _stop(repo)
    assert _checked(repo) == set()


def test_octopus_merge_checks_edits_from_the_turn(repo: Path) -> None:
    for branch in ("one", "two"):
        _git(repo, "checkout", "-qb", branch, "main")
        _commit(repo, f"{branch}.txt")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "main.txt")
    _start(repo)
    _git(repo, "merge", "-q", "--no-commit", "one", "two")
    _commit(repo, "base.txt", "edit\n")
    _stop(repo)
    assert _checked(repo) == {"base.txt"}


def test_clean_octopus_merge_checks_nothing(repo: Path) -> None:
    _commit(repo, "base.txt", "".join(f"{line}\n" for line in range(20)))
    for branch, line in (("one", 1), ("two", 18)):
        _git(repo, "checkout", "-qb", branch, "main")
        lines = (repo / "base.txt").read_text().splitlines()
        lines[line] = branch
        _commit(repo, "base.txt", "\n".join(lines) + "\n")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "main.txt")
    _start(repo)
    _git(repo, "merge", "-q", "--no-commit", "one", "two")
    _git(repo, "commit", "-q", "--no-edit")
    _stop(repo)
    assert _checked(repo) == set()


def test_rebase_merges_checks_nothing_when_clean(repo: Path) -> None:
    _diverge(repo)
    _git(repo, "checkout", "-qb", "topic", "main")
    _commit(repo, "topic.txt")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "local.txt")
    _git(repo, "merge", "-q", "--no-ff", "--no-edit", "topic")
    _start(repo)
    _git(repo, "rebase", "-q", "--rebase-merges", "upstream")
    _stop(repo)
    assert _checked(repo) == set()


def test_linked_worktree_uses_its_own_reflog(repo: Path) -> None:
    linked = repo.parent / "linked"
    _git(repo, "worktree", "add", "-b", "linked", str(linked))
    _start(linked)
    _commit(repo, "other-worktree.txt")
    _commit(linked, "local.txt")
    _stop(linked)
    assert _checked(linked) == {"local.txt"}


def test_brief_measures_changes_from_the_turn_start(repo: Path) -> None:
    _add_brief(repo)
    start = _git(repo, "rev-parse", "HEAD")
    _start(repo)
    _commit(repo, "base.txt", "committed\n")
    (repo / "base.txt").write_text("edited again\n")
    result = _run(repo, "Stop")
    assert json.loads(result.stdout)["reason"] == "Brief for base.txt"
    assert (repo.parent / "base.txt").read_text() == start


_COMPONENT = """# App

> Runs the app.

## Architecture

The app has two steps.

## Contracts and traps

1. `a-key` **Step A runs first.** `app.py:step_a` starts the run.
2. `b-key` **Step B runs last.** `app.py:step_b` ends the run.
"""
_APP = "def step_a():\n    return 1\n\n\ndef step_b():\n    return 2\n"


def test_brief_skips_edits_made_before_the_turn(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # stale_docs keeps its per-session record in the temporary directory.
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    map_dir = repo / ".agents/feature-map"
    (map_dir / "components").mkdir(parents=True)
    for name in ("stale_docs.py", "check_feature_map.py"):
        (map_dir / name).write_text(
            (_HOOK.parents[1] / "feature-map" / name).read_text()
        )
    (map_dir / "components/app.md").write_text(_COMPONENT)
    (map_dir / "PATHS.md").write_text(
        "# Paths\n\n| Path | Component(s) |\n|---|---|\n| `app.py` | app |\n"
    )
    _commit(repo, "app.py", _APP)
    _git(repo, "add", ".agents")
    _git(repo, "commit", "-qm", "Add map")

    (repo / "app.py").write_text(_APP.replace("return 1", "return 10"))
    _start(repo)
    (repo / "app.py").write_text(
        (repo / "app.py").read_text().replace("return 2", "return 20")
    )
    result = _run(repo, "Stop")
    reason = json.loads(result.stdout)["reason"]
    assert "`b-key`" in reason
    assert "`a-key`" not in reason


def test_turn_start_records_files_with_unusual_names(repo: Path) -> None:
    odd = 'quote"d\nname.txt'
    (repo / odd).write_text("dirty before the turn")
    _start(repo)
    git_dir = subprocess.run(
        ["git", "rev-parse", "--absolute-git-dir"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    snapshot = json.loads((Path(git_dir) / "agent-turns" / "test.json").read_text())
    blob = snapshot["blobs"][odd]
    content = subprocess.run(
        ["git", "cat-file", "blob", blob],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert content == "dirty before the turn"


@pytest.mark.parametrize("tool", ["Edit", "NotebookEdit", "apply_patch"])
def test_other_sessions_tool_edits_are_skipped(repo: Path, tool: str) -> None:
    _start(repo, "other")
    _start(repo)
    _tool_edit(repo, "other", "theirs.txt", tool)
    _tool_edit(repo, "test", "mine.txt", tool)
    (repo / "shell.txt").write_text("written by a shell command")
    _stop(repo)
    assert _checked(repo) == {"mine.txt", "shell.txt"}


def test_file_both_sessions_edit_is_checked(repo: Path) -> None:
    _start(repo, "other")
    _start(repo)
    _tool_edit(repo, "other", "shared.txt")
    _tool_edit(repo, "test", "shared.txt")
    _stop(repo)
    assert _checked(repo) == {"shared.txt"}


def test_other_sessions_edits_before_the_turn_do_not_skip(repo: Path) -> None:
    _start(repo, "other")
    _tool_edit(repo, "other", "file.txt")
    _start(repo)
    (repo / "file.txt").write_text("edited by a shell command in this turn")
    _stop(repo)
    assert _checked(repo) == {"file.txt"}


def test_other_sessions_new_turn_keeps_its_edits(repo: Path) -> None:
    _start(repo, "other")
    _start(repo)
    _tool_edit(repo, "other", "theirs.txt")
    _start(repo, "other")
    _stop(repo)
    assert _checked(repo) == set()


def test_a_new_turn_drops_edits_older_than_a_day(repo: Path) -> None:
    _start(repo, "other")
    edits = repo / ".git" / "agent-turns" / "other.edits"
    edits.write_text(f"1.0\told.txt\n{time.time()}\tnew.txt\n")
    assert _run(repo, "UserPromptSubmit", session="other").returncode == 0
    assert [line.split("\t")[1] for line in edits.read_text().splitlines()] == [
        "new.txt"
    ]


def test_turn_without_tool_edits_checks_nothing(repo: Path) -> None:
    assert _run(repo, "UserPromptSubmit").returncode == 0
    (repo / "base.txt").write_text("another session edited this")
    _stop(repo)
    assert _prek_runs(repo) == []


@pytest.mark.parametrize("tool", ["Edit", "apply_patch"])
def test_worktree_edits_are_checked_in_the_worktree(repo: Path, tool: str) -> None:
    worktree = repo.parent / "worktree"
    _git(repo, "worktree", "add", "-qb", "work", str(worktree))
    (worktree / "dirty.txt").write_text("dirty before the turn")
    assert _run(repo, "UserPromptSubmit").returncode == 0
    (repo / "base.txt").write_text("another session edited the main checkout")
    _tool_edit(worktree, "test", "tool.txt", tool, cwd=repo)
    (worktree / "shell.txt").write_text("written by a shell command")
    _commit(worktree, "committed.txt")
    _stop(repo)
    assert _checked_checkouts(repo) == {worktree.resolve()}
    assert _checked(repo) == {"tool.txt", "shell.txt", "committed.txt"}


def test_each_edited_checkout_is_checked(repo: Path) -> None:
    worktree = repo.parent / "worktree"
    _git(repo, "worktree", "add", "-qb", "work", str(worktree))
    _start(repo)
    _tool_edit(repo, "test", "main.txt")
    _tool_edit(worktree, "test", "work.txt", cwd=repo)
    _stop(repo)
    assert _checked_checkouts(repo) == {repo.resolve(), worktree.resolve()}
    assert _checked(repo) == {"main.txt", "work.txt"}


def test_failures_name_the_checkout_when_several_are_checked(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = repo.parent / "worktree"
    _git(repo, "worktree", "add", "-qb", "work", str(worktree))
    _start(repo)
    _tool_edit(repo, "test", "main.txt")
    _tool_edit(worktree, "test", "work.txt", cwd=repo)
    monkeypatch.setenv("CHECK_EXIT", "1")
    result = _run(repo, "Stop")
    assert result.returncode == 2
    assert f"In {worktree.resolve()}:" in result.stderr
    assert f"In {repo.resolve()}:" in result.stderr


def test_edits_in_another_repository_are_ignored(repo: Path, tmp_path: Path) -> None:
    other = tmp_path / "other-repo"
    other.mkdir()
    _git(other, "init", "-qb", "main")
    _commit(other, "base.txt")
    _start(repo)
    _tool_edit(other, "test", "elsewhere.txt", cwd=repo)
    _stop(repo)
    assert _checked_checkouts(repo) == set()
    assert not (other / ".git" / "agent-turns").exists()


def test_a_previous_turns_worktree_is_not_checked(repo: Path) -> None:
    worktree = repo.parent / "worktree"
    _git(repo, "worktree", "add", "-qb", "work", str(worktree))
    assert _run(repo, "UserPromptSubmit").returncode == 0
    _tool_edit(worktree, "test", "old.txt", cwd=repo)
    _start(repo)
    (worktree / "later.txt").write_text("another session's file")
    _stop(repo)
    assert _checked_checkouts(repo) == set()


def _worktree(repo: Path, name: str = "worktree") -> Path:
    worktree = repo.parent / name
    _git(repo, "worktree", "add", "-qb", name, str(worktree))
    return worktree


@pytest.mark.parametrize("damage", ["directory", "git file"])
def test_a_broken_worktree_does_not_stop_the_checks(repo: Path, damage: str) -> None:
    broken = _worktree(repo)
    if damage == "directory":
        shutil.rmtree(broken)
    else:
        (broken / ".git").unlink()
    _start(repo)
    _tool_edit(repo, "test", "main.txt")
    _stop(repo)
    assert _checked(repo) == {"main.txt"}


def test_a_later_first_edit_does_not_record_the_worktree_again(repo: Path) -> None:
    worktree = _worktree(repo)
    assert _run(repo, "UserPromptSubmit").returncode == 0
    _tool_edit(worktree, "test", "first.txt", cwd=repo)
    _tool_edit(worktree, "test", "second.txt", cwd=repo)
    _stop(repo)
    assert _checked(repo) == {"first.txt", "second.txt"}


def test_worktree_record_waits_for_the_lock(repo: Path) -> None:
    worktree = _worktree(repo)
    assert _run(repo, "UserPromptSubmit").returncode == 0
    turns = Path(_git(worktree, "rev-parse", "--absolute-git-dir")) / "agent-turns"
    turns.mkdir()
    payload = {
        "cwd": str(repo),
        "session_id": "test",
        "hook_event_name": "PreToolUse",
        "tool_input": {"file_path": str(worktree / "file.txt")},
    }
    with (turns / "test.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        hook = subprocess.Popen(
            [sys.executable, str(_HOOK)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert hook.stdin is not None
        hook.stdin.write(json.dumps(payload))
        hook.stdin.close()
        with pytest.raises(subprocess.TimeoutExpired):
            hook.wait(timeout=1)
        assert not (turns / "test.json").exists()
    assert hook.wait(timeout=30) == 0
    assert (turns / "test.json").exists()


def test_a_deletion_only_turn_gets_the_brief(repo: Path) -> None:
    _add_brief(repo)
    assert _run(repo, "UserPromptSubmit").returncode == 0
    _tool_edit(repo, "test", "base.txt", "delete")
    result = _run(repo, "Stop")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["reason"] == "Brief for base.txt"


def test_the_recheck_covers_every_checkout_of_the_turn(repo: Path) -> None:
    # Only the main checkout has a brief, so only its check asks for the recheck.
    worktree = _worktree(repo)
    _add_brief(repo)
    _start(repo)
    _tool_edit(repo, "test", "base.txt")
    first = _run(repo, "Stop")
    assert json.loads(first.stdout)["decision"] == "block"
    _tool_edit(worktree, "test", "follow-up.txt", cwd=repo)
    (repo.parent / "checked.json").unlink()
    second = _run(repo, "Stop", stop_hook_active=True)
    assert second.returncode == 0, second.stderr
    assert worktree.resolve() in _checked_checkouts(repo)
    assert "follow-up.txt" in _checked(repo)


def test_a_failed_tool_edit_does_not_claim_the_file(repo: Path) -> None:
    _start(repo, "other")
    _start(repo)
    _tool_edit(repo, "other", "file.txt", succeeds=False)
    (repo / "file.txt").write_text("edited by a shell command in this turn")
    _stop(repo)
    assert _checked(repo) == {"file.txt"}


def test_an_error_in_one_checkout_keeps_the_others_failures(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = _worktree(repo)
    _start(repo)
    _tool_edit(repo, "test", "main.txt")
    _tool_edit(worktree, "test", "unreadable.txt", cwd=repo)
    (worktree / "unreadable.txt").chmod(0)
    monkeypatch.setenv("CHECK_EXIT", "1")
    try:
        result = _run(repo, "Stop")
    finally:
        (worktree / "unreadable.txt").chmod(0o644)
    assert result.returncode == 2
    assert f"In {repo.resolve()}:\nprek failed" in result.stderr
    assert f"In {worktree.resolve()}:\nThe stop hook could not check" in result.stderr


def test_checkouts_past_the_time_budget_are_reported(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    worktree = _worktree(repo)
    _start(repo)
    _tool_edit(repo, "test", "main.txt")
    _tool_edit(worktree, "test", "work.txt", cwd=repo)
    monkeypatch.syspath_prepend(str(_HOOK.parent))
    hook = importlib.import_module("pre_commit_on_stop")
    monkeypatch.setattr(hook, "_STOP_BUDGET_SECONDS", 0)
    stop = {"cwd": str(repo), "session_id": "test", "hook_event_name": "Stop"}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(stop)))
    assert hook.main() == 2
    stderr = capsys.readouterr().err
    for checkout in (repo, worktree):
        assert f"In {checkout.resolve()}:\nThe stop hook ran out of time" in stderr


def test_the_turn_follows_the_session_into_a_worktree(repo: Path) -> None:
    worktree = _worktree(repo)
    assert _run(repo, "UserPromptSubmit").returncode == 0
    # The session's working directory is the worktree from here on.
    _tool_edit(worktree, "test", "tool.txt")
    (worktree / "shell.txt").write_text("written by a shell command")
    _stop(worktree)
    assert _checked_checkouts(repo) == {worktree.resolve()}
    assert _checked(repo) == {"tool.txt", "shell.txt"}


def test_worktree_changes_before_the_first_tool_edit_are_checked(repo: Path) -> None:
    worktree = _worktree(repo)
    (worktree / "old-dirty.txt").write_text("dirty before the turn")
    an_hour_ago = time.time() - 3600
    os.utime(worktree / "old-dirty.txt", (an_hour_ago, an_hour_ago))
    assert _run(repo, "UserPromptSubmit").returncode == 0
    (worktree / "early.txt").write_text("written by a shell command")
    _commit(worktree, "early-commit.txt")
    _tool_edit(worktree, "test", "tool.txt", cwd=repo)
    _stop(repo)
    assert _checked(repo) == {"early.txt", "early-commit.txt", "tool.txt"}


def test_a_worktree_path_with_a_newline_is_found(repo: Path) -> None:
    worktree = repo.parent / "new\nline"
    _git(repo, "worktree", "add", "-qb", "newline", str(worktree))
    _start(repo)
    _tool_edit(worktree, "test", "tool.txt", cwd=repo)
    _stop(repo)
    assert _checked_checkouts(repo) == {worktree.resolve()}


def test_an_error_alone_blocks_the_stop(repo: Path) -> None:
    worktree = _worktree(repo)
    assert _run(repo, "UserPromptSubmit").returncode == 0
    _tool_edit(worktree, "test", "unreadable.txt", cwd=repo)
    (worktree / "unreadable.txt").chmod(0)
    try:
        result = _run(repo, "Stop")
    finally:
        (worktree / "unreadable.txt").chmod(0o644)
    assert result.returncode == 2
    assert "The stop hook could not check this checkout" in result.stderr


def test_a_worktree_path_ending_in_a_space_is_found(repo: Path) -> None:
    worktree = repo.parent / "trailing "
    _git(repo, "worktree", "add", "-qb", "trailing", str(worktree))
    _start(repo)
    _tool_edit(worktree, "test", "tool.txt", cwd=repo)
    _stop(repo)
    assert _checked_checkouts(repo) == {worktree.resolve()}


def test_a_worktree_without_a_turn_record_is_reported(repo: Path) -> None:
    worktree = _worktree(repo)
    unreadable = worktree / "unreadable.txt"
    unreadable.write_text("dirty before the turn")
    an_hour_ago = time.time() - 3600
    os.utime(unreadable, (an_hour_ago, an_hour_ago))
    unreadable.chmod(0)
    try:
        assert _run(repo, "UserPromptSubmit").returncode == 0
        _tool_edit(worktree, "test", "tool.txt", cwd=repo)
        result = _run(repo, "Stop")
    finally:
        unreadable.chmod(0o644)
    assert result.returncode == 2
    assert f"could not record the start of this turn in {worktree.resolve()}" in (
        result.stderr
    )


def test_a_worktree_added_during_the_turn_keeps_its_base(repo: Path) -> None:
    assert _run(repo, "UserPromptSubmit").returncode == 0
    worktree = _worktree(repo)
    checked_out = _git(worktree, "rev-parse", "HEAD")
    _commit(worktree, "shell-commit.txt")
    _tool_edit(worktree, "test", "tool.txt", cwd=repo)
    git_dir = Path(_git(worktree, "rev-parse", "--absolute-git-dir"))
    record = json.loads((git_dir / "agent-turns" / "test.json").read_text())
    assert record["head"] == checked_out
    _stop(repo)
    assert _checked(repo) == {"shell-commit.txt", "tool.txt"}


def test_pruning_replaces_the_log_without_a_partial_file(repo: Path) -> None:
    _start(repo, "other")
    turns = repo / ".git" / "agent-turns"
    (turns / "other.edits").write_text(f"1.0\told.txt\n{time.time()}\tnew.txt\n")
    assert _run(repo, "UserPromptSubmit", session="other").returncode == 0
    assert sorted(path.name for path in turns.glob("other.edits*")) == ["other.edits"]
