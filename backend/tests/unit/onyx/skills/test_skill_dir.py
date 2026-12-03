"""Skill folder paths in the sandbox."""

import pytest

from onyx.db.skill import RuntimeSkillFolder
from onyx.server.features.sandbox.models import CHAT_SKILLS_PATH
from onyx.skills import skill_files
from onyx.skills.built_in import BUILTIN_SKILLS_PATH, iter_builtin_skill_files
from onyx.skills.rendering import resolve_skill_dir_placeholder

_SKILL_DIR = "/var/lib/onyx/skills/report"
_FRONTMATTER = "---\nname: report\ndescription: d\n---\n"
_REPORT = RuntimeSkillFolder(path="", name="report")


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
    files = {
        path: f"{_FRONTMATTER}${{CLAUDE_SKILL_DIR}}/café\n".encode(),
        "report/data.txt": b"data",
    }
    expected = f"{_FRONTMATTER}{_SKILL_DIR}/café\n".encode()
    monkeypatch.setattr(
        skill_files, "DEFAULT_PER_FILE_MAX_BYTES", len(expected) - excess, raising=False
    )

    assert skill_files._prepare_skill_files(
        files, _REPORT, CHAT_SKILLS_PATH
    ) is not bool(excess)
    if not excess:
        assert files[path] == expected


def test_skill_without_placeholder_keeps_files_over_the_file_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skill_md = ("---\nname: first\ndescription: d\n---\n" + "old " * 100).encode()
    files = {"first/SKILL.md": skill_md}
    monkeypatch.setattr(skill_files, "DEFAULT_PER_FILE_MAX_BYTES", 100, raising=True)

    assert skill_files._prepare_skill_files(
        files, RuntimeSkillFolder(path="", name="first"), CHAT_SKILLS_PATH
    )
    assert files == {"first/SKILL.md": skill_md}


def test_expansion_respects_receiver_file_limit_when_upload_limit_is_higher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = {"report/SKILL.md": f"{_FRONTMATTER}${{CLAUDE_SKILL_DIR}}/run.py".encode()}
    expected = f"{_FRONTMATTER}{_SKILL_DIR}/run.py".encode()
    monkeypatch.setattr(skill_files, "DEFAULT_PER_FILE_MAX_BYTES", 1000)
    monkeypatch.setattr(skill_files, "MAX_FILE_BYTES", len(expected) - 1, raising=False)

    assert not skill_files._prepare_skill_files(files, _REPORT, CHAT_SKILLS_PATH)


def test_built_in_skill_content_names_no_runtime_folder() -> None:
    # ${CLAUDE_SKILL_DIR} names the chat VM folder of each skill.
    offenders = [
        path.relative_to(BUILTIN_SKILLS_PATH).as_posix()
        for path in iter_builtin_skill_files(BUILTIN_SKILLS_PATH)
        if CHAT_SKILLS_PATH.encode() in path.read_bytes()
    ]
    assert not offenders, f"{CHAT_SKILLS_PATH} is hardcoded in {offenders}"
