from __future__ import annotations

import io
import zipfile
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.db.skill import RuntimeSkill, RuntimeSkillFolder, RuntimeSkillVersion
from onyx.file_store.file_store import FileStore
from onyx.server.features.sandbox.models import CHAT_SKILLS_PATH
from onyx.skills import skill_files


def _bundle(name: str, *, wrapper: str | None = None) -> bytes:
    output = io.BytesIO()
    prefix = f"{wrapper}/" if wrapper is not None else ""
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as bundle_zip:
        bundle_zip.writestr(
            f"{prefix}SKILL.md",
            (
                f"---\nname: {name}\ndescription: Description\n"
                "license: Apache-2.0\nx-custom: retained\n---\n\nBody\n"
            ),
        )
        bundle_zip.writestr(f"{prefix}scripts/run.py", b"print('hello')\n")
    return output.getvalue()


def _skill(
    *,
    name: str = "canonical-name",
    is_valid: bool | None = None,
) -> RuntimeSkill:
    """A custom skill with the version the user runs."""
    return RuntimeSkill(
        id=uuid4(),
        name=name,
        folders=(RuntimeSkillFolder(path="", name=name),),
        version=RuntimeSkillVersion(
            id=uuid4(), bundle_file_id="bundle-id", is_valid=is_valid
        ),
    )


def test_assemble_skips_invalid_and_unvalidated_skills_without_reading_bundles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_store = MagicMock(spec=FileStore)
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)

    files = skill_files._assemble_skills(
        [_skill(is_valid=False), _skill(name="unvalidated")], CHAT_SKILLS_PATH
    ).files

    assert files == {}
    file_store.read_file.assert_not_called()


def test_assemble_normalizes_wrapped_known_valid_skill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_store = MagicMock(spec=FileStore)
    file_store.read_file.return_value = io.BytesIO(
        _bundle("canonical-name", wrapper="canonical-name")
    )
    skill = _skill(is_valid=True)

    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)

    files = skill_files._assemble_skills([skill], CHAT_SKILLS_PATH).files

    assert files["canonical-name/SKILL.md"].startswith(b"---\n")
    assert files["canonical-name/scripts/run.py"] == b"print('hello')\n"
    assert "canonical-name/canonical-name/SKILL.md" not in files


def test_assemble_resolves_skill_dir_in_markdown_files_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        bundle_zip.writestr(
            "SKILL.md",
            "---\nname: canonical-name\ndescription: d\n---\n"
            "Run ${CLAUDE_SKILL_DIR}/scripts/x.py\n",
        )
        bundle_zip.writestr("docs/guide.md", "Run ${CLAUDE_SKILL_DIR}/scripts/x.py\n")
        bundle_zip.writestr("scripts/x.py", "print('${CLAUDE_SKILL_DIR}')\n")
    file_store = MagicMock(spec=FileStore)
    file_store.read_file.return_value = io.BytesIO(output.getvalue())
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)

    files = skill_files._assemble_skills(
        [_skill(is_valid=True)], CHAT_SKILLS_PATH
    ).files

    assert files["canonical-name/SKILL.md"].endswith(
        b"Run /var/lib/onyx/skills/canonical-name/scripts/x.py\n"
    )
    assert files["canonical-name/docs/guide.md"] == (
        b"Run /var/lib/onyx/skills/canonical-name/scripts/x.py\n"
    )
    assert files["canonical-name/scripts/x.py"] == b"print('${CLAUDE_SKILL_DIR}')\n"


def test_assemble_keeps_a_non_utf8_markdown_file_and_its_skill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    latin1 = "Caf\u00e9 ${CLAUDE_SKILL_DIR}/x\n".encode("latin-1")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        bundle_zip.writestr(
            "SKILL.md",
            "---\nname: canonical-name\ndescription: d\n---\n${CLAUDE_SKILL_DIR}\n",
        )
        bundle_zip.writestr("notes.md", latin1)
    file_store = MagicMock(spec=FileStore)
    file_store.read_file.return_value = io.BytesIO(output.getvalue())
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)

    files = skill_files._assemble_skills(
        [_skill(is_valid=True)], CHAT_SKILLS_PATH
    ).files

    assert files["canonical-name/notes.md"] == latin1
    assert files["canonical-name/SKILL.md"].endswith(
        b"/var/lib/onyx/skills/canonical-name\n"
    )


def test_assemble_names_a_namespaced_skill_and_its_folder() -> None:
    files = dict(skill_files._chat_built_in_skill_files("pptx", "", "onyx:pptx")[0])

    editing = files["onyx--pptx/editing.md"].decode()
    assert f"python {CHAT_SKILLS_PATH}/onyx--pptx/scripts/thumbnail.py" in editing
    assert "${CLAUDE_SKILL_DIR}" not in editing
    assert b"name: onyx:pptx" in files["onyx--pptx/SKILL.md"]


def test_assemble_skips_oversized_expansion_and_keeps_other_skills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        bundle_zip.writestr(
            "SKILL.md",
            "---\nname: canonical-name\ndescription: d\n---\n"
            + "${CLAUDE_SKILL_DIR}/scripts/x.py\n" * 30,
        )
        bundle_zip.writestr("scripts/x.py", "print('hello')\n")
    stored = output.getvalue()
    file_store = MagicMock(spec=FileStore)
    file_store.read_file.side_effect = [
        io.BytesIO(stored),
        io.BytesIO(_bundle("healthy")),
    ]
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)
    monkeypatch.setattr(skill_files, "DEFAULT_PER_FILE_MAX_BYTES", 1_100, raising=False)
    oversized = _skill(is_valid=True)
    healthy = _skill(name="healthy", is_valid=True)

    files = skill_files._assemble_skills([oversized, healthy], CHAT_SKILLS_PATH).files

    assert set(files) == {"healthy/SKILL.md", "healthy/scripts/run.py"}
    assert files["healthy/scripts/run.py"] == b"print('hello')\n"
    file_store.save_file.assert_not_called()
    assert output.getvalue() == stored


def test_assemble_skips_skill_that_would_pass_the_sandbox_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_store = MagicMock(spec=FileStore)
    file_store.read_file.side_effect = [
        io.BytesIO(_bundle("first")),
        io.BytesIO(_bundle("second")),
    ]
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)
    first = _bundle("first")
    with zipfile.ZipFile(io.BytesIO(first)) as bundle_zip:
        first_size = sum(info.file_size for info in bundle_zip.infolist())
    monkeypatch.setattr(skill_files, "SKILL_RUNTIME_MAX_BYTES", first_size + 1)

    files = skill_files._assemble_skills(
        [_skill(name="first", is_valid=True), _skill(name="second", is_valid=True)],
        CHAT_SKILLS_PATH,
    ).files

    assert set(files) == {"first/SKILL.md", "first/scripts/run.py"}


def test_skill_dropped_by_resolution_does_not_crowd_out_later_skills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        bundle_zip.writestr(
            "SKILL.md",
            "---\nname: a-expands\ndescription: d\n---\n"
            + "${CLAUDE_SKILL_DIR}/x\n" * 30,
        )
    expanding = output.getvalue()
    healthy = _bundle("b-healthy")
    file_store = MagicMock(spec=FileStore)
    file_store.read_file.side_effect = [io.BytesIO(expanding), io.BytesIO(healthy)]
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)
    with zipfile.ZipFile(io.BytesIO(expanding)) as bundle_zip:
        expanding_size = bundle_zip.getinfo("SKILL.md").file_size
    with zipfile.ZipFile(io.BytesIO(healthy)) as bundle_zip:
        healthy_size = sum(info.file_size for info in bundle_zip.infolist())
    monkeypatch.setattr(skill_files, "DEFAULT_PER_FILE_MAX_BYTES", expanding_size + 1)
    monkeypatch.setattr(
        skill_files, "SKILL_RUNTIME_MAX_BYTES", expanding_size + healthy_size - 1
    )

    files = skill_files._assemble_skills(
        [
            _skill(name="a-expands", is_valid=True),
            _skill(name="b-healthy", is_valid=True),
        ],
        CHAT_SKILLS_PATH,
    ).files

    assert set(files) == {"b-healthy/SKILL.md", "b-healthy/scripts/run.py"}


@pytest.mark.parametrize("fits", [True, False])
def test_resolved_instructions_count_against_the_sandbox_total(
    monkeypatch: pytest.MonkeyPatch, fits: bool
) -> None:
    """The total counts SKILL.md after ``${CLAUDE_SKILL_DIR}`` resolution, so
    the copy never passes the transport cap; a later skill that fits loads."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        bundle_zip.writestr(
            "SKILL.md", "---\nname: grows\ndescription: d\n---\n${CLAUDE_SKILL_DIR}\n"
        )
    growing = output.getvalue()
    small = io.BytesIO()
    with zipfile.ZipFile(small, "w") as bundle_zip:
        bundle_zip.writestr("SKILL.md", "---\nname: small\ndescription: d\n---\n")
    file_store = MagicMock(spec=FileStore)
    file_store.read_file.side_effect = [
        io.BytesIO(growing),
        io.BytesIO(small.getvalue()),
    ]
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)
    with zipfile.ZipFile(io.BytesIO(growing)) as bundle_zip:
        raw = bundle_zip.getinfo("SKILL.md").file_size
    resolved = raw + len("/var/lib/onyx/skills/grows") - len("${CLAUDE_SKILL_DIR}")
    monkeypatch.setattr(
        skill_files, "SKILL_RUNTIME_MAX_BYTES", resolved if fits else raw
    )

    assembled = skill_files._assemble_skills(
        [_skill(name="grows", is_valid=True), _skill(name="small", is_valid=True)],
        CHAT_SKILLS_PATH,
    )

    if fits:
        assert set(assembled.files) == {"grows/SKILL.md"}
        assert assembled.omissions[0].name == "small"
    else:
        assert set(assembled.files) == {"small/SKILL.md"}
        assert [omission.name for omission in assembled.omissions] == ["grows"]
        assert assembled.omissions[0].bytes == resolved
