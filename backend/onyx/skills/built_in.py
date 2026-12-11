"""Codified built-in skill definitions.

``BUILT_IN_SKILLS`` holds one definition per built-in skill whose ``skill`` row
a migration seeded. Its files are its ``builtin/<skill_id>/`` directory, which
the disk-backed push path renders into the sandbox. Adding a built-in skill is
one entry plus that directory.
"""

from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, computed_field

from onyx.skills.metadata import SKILLS_DIR, parse_skill_document
from onyx.skills.models import SkillName, SkillUsage

# On-disk root for built-in skill content (one ``<skill_id>/`` dir each). Pushed
# to sandboxes at session setup; not baked into the sandbox image.
BUILTIN_SKILLS_PATH: Final[Path] = Path(__file__).parent / "builtin"


def iter_builtin_skill_files(source_dir: Path) -> Iterator[Path]:
    """Yield source files, excluding hidden paths and Python caches."""
    for path in sorted(source_dir.rglob("*")):
        if not path.is_file():
            continue
        if any(
            part == "__pycache__" or part.startswith(".")
            for part in path.relative_to(source_dir).parts
        ):
            continue
        yield path


class BuiltInPluginSkill(BaseModel):
    """``path`` is "" for a one-skill built-in, else ``skills/<folder>``."""

    model_config = ConfigDict(frozen=True)

    path: str
    name: str
    description: str


@cache
def _plugin_skills(source_dir: Path) -> tuple[BuiltInPluginSkill, ...]:
    root = source_dir / "SKILL.md"
    if root.is_file():
        document = parse_skill_document(
            root.read_bytes(), directory_name=source_dir.name
        )
        return (
            BuiltInPluginSkill(
                path="", name=source_dir.name, description=document.metadata.description
            ),
        )
    skills: list[BuiltInPluginSkill] = []
    skills_dir = source_dir / SKILLS_DIR
    for folder in sorted(skills_dir.iterdir()) if skills_dir.is_dir() else ():
        skill_md = folder / "SKILL.md"
        if not skill_md.is_file():
            continue
        document = parse_skill_document(
            skill_md.read_bytes(), directory_name=folder.name
        )
        skills.append(
            BuiltInPluginSkill(
                path=f"{SKILLS_DIR}/{folder.name}",
                name=document.metadata.name,
                description=document.metadata.description,
            )
        )
    return tuple(skills)


class BuiltInSkillDefinition(BaseModel):
    """Runtime behavior for one built-in skill. ``built_in_skill_id`` is the stable identifier and on-disk
    directory name under ``BUILTIN_SKILLS_PATH``, which determines
    ``source_dir``.

    ``extra="forbid"`` makes a stray ``source_dir=`` (e.g. an old test trying to
    inject one) fail loud rather than be silently dropped; redirect via
    ``BUILTIN_SKILLS_PATH`` instead.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    built_in_skill_id: SkillName

    @computed_field
    @property
    def source_dir(self) -> Path:
        return BUILTIN_SKILLS_PATH / self.built_in_skill_id

    @property
    def skills(self) -> tuple[BuiltInPluginSkill, ...]:
        return _plugin_skills(self.source_dir)


# ``Final`` pins the binding; the dict stays mutable so tests can inject temp
# built-ins via ``monkeypatch.setitem``.
BUILT_IN_SKILLS: Final[dict[str, BuiltInSkillDefinition]] = {
    skill_id: BuiltInSkillDefinition(built_in_skill_id=skill_id)
    for skill_id in ("pptx",)
}
for _definition in BUILT_IN_SKILLS.values():
    if not _definition.skills:
        raise ValueError(
            f"Built-in {_definition.built_in_skill_id!r} has no SKILL.md at its "
            f"root or in {SKILLS_DIR}/<name>/"
        )


@cache
def built_in_skills_usage() -> SkillUsage:
    """Size and file count of every built-in skill's packaged sources, read
    once on first use. The write limit counts all of them for every user."""
    paths = [
        path
        for definition in BUILT_IN_SKILLS.values()
        for path in iter_builtin_skill_files(definition.source_dir)
    ]
    return SkillUsage(
        bytes=sum(path.stat().st_size for path in paths), files=len(paths)
    )


RETIRED_BUILT_IN_SKILL_IDS: Final[frozenset[str]] = frozenset({"craft-documentation"})


# Each must run in the chat VM without Onyx API access: every chat VM gets
# the same files.
CHAT_BUILT_IN_SKILL_IDS: Final[frozenset[str]] = frozenset({"pptx"})
