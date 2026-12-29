"""The parts of chat skill authoring that need no database: the bundle that
a draft saves, tool paths, and the tool definitions of each family."""

import io
import zipfile
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.error_handling.exceptions import OnyxError
from onyx.llm.model_capabilities import ToolFamily
from onyx.skills.authoring import SkillAuthoringError, SkillDraft, split_skill_path
from onyx.skills.bundle import (
    build_single_file_bundle,
    build_skill_md,
    write_custom_bundle_files,
)
from onyx.skills.metadata import parse_skill_md_frontmatter
from onyx.tools.models import ToolCallStyle
from onyx.tools.tool_implementations.skills.authoring_tools import (
    skill_authoring_tools,
)

_CODE_MODE_DESCRIPTION_LIMIT = 2000


def _skill_md(name: str = "standup") -> bytes:
    return build_skill_md(
        name=name,
        description="Write a standup update.",
        instructions_markdown="Keep each update to three bullets.",
    ).encode()


def _files(bundle: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(bundle)) as bundle_zip:
        return {
            info.filename: bundle_zip.read(info)
            for info in bundle_zip.infolist()
            if not info.is_dir()
        }


def test_write_custom_bundle_files_adds_replaces_and_removes_files() -> None:
    base = write_custom_bundle_files(
        build_single_file_bundle("SKILL.md", _skill_md()),
        {"references/old.md": b"old", "scripts/run.py": b"print(1)\n"},
    )

    bundle = write_custom_bundle_files(
        base,
        {"scripts/run.py": b"print(2)\n", "references/new.md": b"new"},
        deletes={"references/old.md"},
    )

    assert _files(bundle) == {
        "SKILL.md": _skill_md(),
        "scripts/run.py": b"print(2)\n",
        "references/new.md": b"new",
    }


def test_write_custom_bundle_files_builds_a_new_bundle() -> None:
    assert _files(write_custom_bundle_files(None, {"SKILL.md": _skill_md()})) == {
        "SKILL.md": _skill_md()
    }


@pytest.mark.parametrize(
    "writes,deletes",
    [
        ({}, {"SKILL.md"}),
        ({"../escape.md": b"x"}, set()),
        ({"/abs.md": b"x"}, set()),
        ({"scripts/__pycache__/run.cpython-312.pyc": b"x"}, set()),
        ({".DS_Store": b"x"}, set()),
    ],
)
def test_write_custom_bundle_files_refuses_paths_a_skill_cannot_hold(
    writes: dict[str, bytes], deletes: set[str]
) -> None:
    base = build_single_file_bundle("SKILL.md", _skill_md())
    with pytest.raises(OnyxError):
        write_custom_bundle_files(base, writes, deletes)


@pytest.mark.parametrize(
    "path,expected",
    [
        ("standup/SKILL.md", ("standup", "SKILL.md")),
        ("  ./standup/references/guide.md ", ("standup", "references/guide.md")),
        ("/standup/", ("standup", "")),
        ("standup", ("standup", "")),
    ],
)
def test_split_skill_path(path: str, expected: tuple[str, str]) -> None:
    assert split_skill_path(path) == expected


@pytest.mark.parametrize("path", ["", " / ", "standup/../../etc/passwd"])
def test_split_skill_path_refuses_paths_outside_a_skill(path: str) -> None:
    with pytest.raises(SkillAuthoringError):
        split_skill_path(path)


def _new_draft(folder: str = "standup") -> SkillDraft:
    # A draft of a new skill reads nothing from the database.
    return SkillDraft(folder, None, Session())


def test_a_new_skill_gets_its_folder_name_when_skill_md_has_none() -> None:
    draft = _new_draft()
    draft.write_text("SKILL.md", "---\ndescription: Standups.\n---\n\nBe brief.\n")
    draft.write_text("references/example.md", "Example")

    files = _files(draft.bundle("standup"))

    frontmatter, _ = parse_skill_md_frontmatter(files["SKILL.md"])
    assert frontmatter["name"] == "standup"
    assert frontmatter["description"] == "Standups."
    assert files["references/example.md"] == b"Example"


def test_a_new_skill_needs_skill_md() -> None:
    draft = _new_draft()
    draft.write_text("references/example.md", "Example")

    with pytest.raises(SkillAuthoringError, match="needs standup/SKILL.md"):
        draft.bundle("standup")


def test_a_draft_refuses_to_delete_skill_md_or_a_missing_file() -> None:
    draft = _new_draft()
    draft.write_text("SKILL.md", _skill_md().decode())

    with pytest.raises(SkillAuthoringError, match="cannot be deleted"):
        draft.delete("SKILL.md")
    with pytest.raises(SkillAuthoringError, match="does not exist"):
        draft.delete("references/missing.md")


def test_a_draft_reads_what_it_wrote_and_forgets_what_it_deleted() -> None:
    draft = _new_draft()
    assert not draft.changed
    draft.write_text("notes.md", "first")
    assert draft.read_text("notes.md") == "first"
    draft.delete("notes.md")
    assert draft.read_text("notes.md") is None
    assert not draft.exists("notes.md")


@pytest.mark.parametrize(
    "family,names",
    [
        (ToolFamily.OPENAI, ["skill_files", "skill_apply_patch"]),
        (ToolFamily.CLAUDE, ["skill_files", "skill_edit", "skill_write"]),
    ],
)
def test_each_family_gets_the_file_tools_of_its_shape(
    family: ToolFamily, names: list[str]
) -> None:
    tools = skill_authoring_tools(uuid4(), family)

    assert [tool.name for tool in tools] == names
    for tool in tools:
        definition = tool.tool_definition()
        assert definition.strict
        schema = definition.parameters
        assert schema["additionalProperties"] is False
        required = schema["required"]
        properties = schema["properties"]
        assert isinstance(required, list) and isinstance(properties, dict)
        assert set(required) == set(properties)
        # Code mode keeps at most 2,000 characters of a description.
        assert len(definition.description) <= _CODE_MODE_DESCRIPTION_LIMIT
    # The read tool names the family's file tools, and they name it.
    files_tool, *file_tools = tools
    for file_tool in file_tools:
        assert file_tool.name in files_tool.description
        assert "skill_files" in file_tool.description
    assert ("skill_edit" in files_tool.description) == (family is ToolFamily.CLAUDE)


def test_descriptions_use_the_called_names() -> None:
    files_tool, *file_tools = skill_authoring_tools(uuid4(), ToolFamily.CLAUDE)

    called = ToolCallStyle(called_name=lambda name: f"tools.{name}", in_program=True)

    assert "with tools.skill_edit or tools.skill_write." in (
        files_tool.describe(called) or ""
    )
    for tool in file_tools:
        described = tool.describe(called) or ""
        assert "tools.skill_files" in described
        assert "`skill_files`" not in described
