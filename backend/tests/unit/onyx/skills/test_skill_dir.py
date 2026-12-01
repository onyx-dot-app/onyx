"""Skill folder paths in the sandbox."""

import pytest

from onyx.server.features.sandbox.models import CHAT_SKILLS_PATH
from onyx.skills import skill_files
from onyx.skills.rendering import resolve_skill_dir_placeholder

_SKILL_DIR = "/var/lib/onyx/skills/report"


def test_resolve_replaces_every_placeholder() -> None:
    skill_md = "Run ${CLAUDE_SKILL_DIR}/scripts/x.py on ${CLAUDE_SKILL_DIR}/data.\n"

    assert resolve_skill_dir_placeholder(skill_md, _SKILL_DIR) == (
        f"Run {_SKILL_DIR}/scripts/x.py on {_SKILL_DIR}/data.\n"
    )


@pytest.mark.parametrize("excess", [0, 1])
def test_expansion_limit_skips_the_whole_skill_only_above_the_limit(
    monkeypatch: pytest.MonkeyPatch, excess: int
) -> None:
    path = "report/SKILL.md"
    files = {path: "${CLAUDE_SKILL_DIR}/café\n".encode(), "report/data.txt": b"data"}
    expected = f"{_SKILL_DIR}/café\n".encode()
    monkeypatch.setattr(
        skill_files, "DEFAULT_PER_FILE_MAX_BYTES", len(expected) - excess, raising=False
    )

    assert skill_files._resolve_skill_dir(
        files, "report", CHAT_SKILLS_PATH
    ) is not bool(excess)
    if not excess:
        assert files[path] == expected


def test_skill_without_placeholder_keeps_files_over_the_file_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = {"first/SKILL.md": b"old instructions" * 100}
    monkeypatch.setattr(skill_files, "DEFAULT_PER_FILE_MAX_BYTES", 100, raising=True)

    assert skill_files._resolve_skill_dir(files, "first", CHAT_SKILLS_PATH)
    assert files == {"first/SKILL.md": b"old instructions" * 100}


def test_expansion_respects_receiver_file_limit_when_upload_limit_is_higher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = {"report/SKILL.md": b"${CLAUDE_SKILL_DIR}/run.py"}
    expected = f"{_SKILL_DIR}/run.py".encode()
    monkeypatch.setattr(skill_files, "DEFAULT_PER_FILE_MAX_BYTES", 1000)
    monkeypatch.setattr(skill_files, "MAX_FILE_BYTES", len(expected) - 1, raising=False)

    assert not skill_files._resolve_skill_dir(files, "report", CHAT_SKILLS_PATH)
