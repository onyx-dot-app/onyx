"""Codified built-in skill definitions.

``_REGISTRY`` is the single source of truth: one provider per built-in skill,
which every user gets while it is available.

A built-in needs no database row: its id (``BuiltInSkillDefinition.id``), name
and description come from this registry and its files, which the disk-backed
push path renders into the sandbox.

Everything else is derived from the registry, which validates at import that no
two providers share a ``skill_id``. Adding a built-in skill is a single
``_REGISTRY`` entry plus its on-disk ``builtin/<skill_id>/`` directory.
"""

from collections.abc import Callable, Collection, Iterable, Mapping
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import Final, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, computed_field
from sqlalchemy.orm import Session

from onyx.server.settings.store import load_hosted_pages_enabled, load_settings
from onyx.skills.metadata import (
    AGENTS_DIR,
    SKILLS_DIR,
    parse_agent_definition,
    parse_skill_document,
)
from onyx.skills.models import AgentDefinition, ChatSkill, SkillName, SkillUsage
from onyx.skills.naming import built_in_agent_address
from onyx.tools.constants import (
    AGENT_DEFINITION_TOOL_NAMES,
    SEARCH_PLUGINS_TOOL_NAME,
    SHOW_WIDGET_TOOL_NAME,
)

# On-disk root for built-in skill content (one ``<skill_id>/`` dir each). Pushed
# to sandboxes at session setup; not baked into the sandbox image.
BUILTIN_SKILLS_PATH: Final[Path] = Path(__file__).parent / "builtin"


@cache
def builtin_skill_files(source_dir: Path) -> Mapping[str, Path]:
    """Each file in a built-in skill folder, by its path in the folder. Hidden
    paths and Python caches are not files of the skill."""
    files: dict[str, Path] = {}
    for path in sorted(source_dir.rglob("*")):
        relative = path.relative_to(source_dir)
        if path.is_file() and not any(
            part == "__pycache__" or part.startswith(".") for part in relative.parts
        ):
            files[relative.as_posix()] = path
    return MappingProxyType(files)


def _always_available(_: Session) -> bool:
    return True


DEEP_RESEARCH_SKILL_ID: Final = "deep-research"
PLUGIN_MANAGEMENT_SKILL_ID: Final = "plugin-management"
HOSTED_PAGE_SKILL_ID: Final = "hosted-page"
# A built-in's id is derived from its skill id, so it is the same on every
# tenant and deploy. Never change the namespace: saved chats hold the ids.
_BUILT_IN_ID_NAMESPACE: Final = UUID("b7e46d04-7541-4c60-b638-49b09c59e70c")

# The marketplace that every built-in is in. Like a built-in, it has no row.
ONYX_MARKETPLACE_ID: Final = uuid5(_BUILT_IN_ID_NAMESPACE, "marketplace")
ONYX_MARKETPLACE_NAME: Final = "Onyx"


def _is_deep_research_enabled(_: Session) -> bool:
    # An unset setting means on, as the admin page shows it. A failed read
    # means off, so a store error does not turn deep research back on.
    try:
        settings = load_settings(raise_on_error=True)
    except Exception:
        return False
    return settings.deep_research_enabled is not False


def _is_hosted_pages_enabled(_: Session) -> bool:
    return load_hosted_pages_enabled()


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


@cache
def _plugin_agents(source_dir: Path) -> tuple[AgentDefinition, ...]:
    """The agent definitions in ``agents/<name>.md``, by name."""
    agents_dir = source_dir / AGENTS_DIR
    return tuple(
        parse_agent_definition(
            path.read_bytes(),
            name=path.stem,
            address=built_in_agent_address(source_dir.name, path.stem),
        )
        for path in (sorted(agents_dir.glob("*.md")) if agents_dir.is_dir() else ())
    )


class BuiltInSkillDefinition(BaseModel):
    """Runtime behavior for one built-in skill (the resolved view a provider
    produces). ``built_in_skill_id`` is the stable identifier and on-disk
    directory name under ``BUILTIN_SKILLS_PATH``, which fully determines
    ``source_dir``, so it is computed.

    ``extra="forbid"`` makes a stray ``source_dir=`` (e.g. an old test trying to
    inject one) fail loud rather than be silently dropped; redirect via
    ``BUILTIN_SKILLS_PATH`` instead.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    built_in_skill_id: SkillName
    is_available: Callable[[Session], bool] = _always_available
    unavailable_reason: str | None = None
    # False for a skill of instructions alone, which a chat gets with or
    # without the sandbox tools.
    needs_sandbox: bool = True
    # The tool that an agent needs to use it, for a skill about that tool;
    # None: every agent can use it (skills_for_tools).
    requires_tool: str | None = None

    @property
    def id(self) -> UUID:
        return uuid5(_BUILT_IN_ID_NAMESPACE, self.built_in_skill_id)

    @property
    def name(self) -> str:
        return self.built_in_skill_id

    @computed_field
    @property
    def source_dir(self) -> Path:
        return BUILTIN_SKILLS_PATH / self.built_in_skill_id

    @property
    def description(self) -> str:
        """Its first skill's: a one-skill built-in's own description."""
        return self.skills[0].description

    @property
    def skills(self) -> tuple[BuiltInPluginSkill, ...]:
        return _plugin_skills(self.source_dir)

    @property
    def is_plugin(self) -> bool:
        """Its skills are in ``skills/<folder>``, not one SKILL.md at its root."""
        return any(skill.path for skill in self.skills)

    @property
    def agents(self) -> tuple[AgentDefinition, ...]:
        return _plugin_agents(self.source_dir)


class BuiltInProvider(BaseModel):
    """Base registry entry with a validated canonical name and directory."""

    model_config = ConfigDict(frozen=True)

    kind: str
    skill_id: SkillName
    is_available: Callable[[Session], bool] = _always_available
    unavailable_reason: str | None = None
    needs_sandbox: bool = True
    requires_tool: str | None = None

    def to_definition(self) -> BuiltInSkillDefinition:
        # source_dir is derived by the definition from built_in_skill_id; the
        # declaration deliberately stays disk-layout-agnostic.
        return BuiltInSkillDefinition(
            built_in_skill_id=self.skill_id,
            is_available=self.is_available,
            unavailable_reason=self.unavailable_reason,
            needs_sandbox=self.needs_sandbox,
            requires_tool=self.requires_tool,
        )


class PlainBuiltInProvider(BuiltInProvider):
    """A built-in skill that every user gets while it is available."""

    kind: Literal["plain"] = "plain"


class BuiltInSkillRegistry:
    """Owns the providers and the definitions derived from them, failing at
    import if two providers collide on a ``skill_id``.

    The derived maps are exposed as the same plain dicts the module re-exports:
    consumers bind ``BUILT_IN_SKILLS`` at import and tests inject temp built-ins
    via ``monkeypatch.setitem``, so the maps are intentionally mutable in place
    rather than read-only proxies.
    """

    def __init__(self, providers: Iterable[PlainBuiltInProvider]) -> None:
        provider_list = tuple(providers)
        definitions: dict[str, BuiltInSkillDefinition] = {}

        for provider in provider_list:
            if provider.skill_id in definitions:
                raise ValueError(f"Duplicate built-in skill_id: {provider.skill_id!r}")
            definition = provider.to_definition()
            if not definition.skills:
                raise ValueError(
                    f"Built-in {provider.skill_id!r} has no SKILL.md at its root "
                    f"or in {SKILLS_DIR}/<name>/"
                )
            for agent in definition.agents:
                unknown = (
                    (agent.tools or frozenset()) | agent.disallowed_tools
                ) - AGENT_DEFINITION_TOOL_NAMES
                if unknown:
                    raise ValueError(
                        f"Agent {agent.address!r} names unknown tools: "
                        f"{', '.join(sorted(unknown))}"
                    )
            definitions[provider.skill_id] = definition

        self._definitions = definitions

    @property
    def definitions_by_skill_id(self) -> dict[str, BuiltInSkillDefinition]:
        return self._definitions


_REGISTRY: Final = BuiltInSkillRegistry(
    providers=(
        PlainBuiltInProvider(skill_id="pptx"),
        PlainBuiltInProvider(
            skill_id=DEEP_RESEARCH_SKILL_ID,
            is_available=_is_deep_research_enabled,
            unavailable_reason=(
                "Deep Research is turned off — an admin can turn it on at "
                "/admin/chat-preferences."
            ),
            needs_sandbox=False,
        ),
        PlainBuiltInProvider(
            skill_id=PLUGIN_MANAGEMENT_SKILL_ID,
            needs_sandbox=False,
            requires_tool=SEARCH_PLUGINS_TOOL_NAME,
        ),
        PlainBuiltInProvider(
            skill_id=HOSTED_PAGE_SKILL_ID,
            is_available=_is_hosted_pages_enabled,
            unavailable_reason=(
                "Hosted Pages is turned off. An admin can turn it on at "
                "/admin/chat-preferences."
            ),
            # The skill sends the agent to the visuals guide for the design
            # system, and that guide comes with show_widget.
            requires_tool=SHOW_WIDGET_TOOL_NAME,
        ),
    )
)

# Derived export. ``Final`` pins the binding; the dict stays mutable so tests
# can inject temp built-ins via ``monkeypatch.setitem``.
BUILT_IN_SKILLS: Final[dict[str, BuiltInSkillDefinition]] = (
    _REGISTRY.definitions_by_skill_id
)


@cache
def built_in_skills_usage() -> SkillUsage:
    """Size and file count of every built-in skill's packaged sources, read
    once on first use. The write limit counts all of them for every user."""
    paths = [
        path
        for definition in BUILT_IN_SKILLS.values()
        for path in builtin_skill_files(definition.source_dir).values()
    ]
    return SkillUsage(
        bytes=sum(path.stat().st_size for path in paths), files=len(paths)
    )


# Each must run in the chat VM without Onyx API access: every chat VM gets the
# same files. One with `needs_sandbox` False is also in a chat that has no VM.
CHAT_BUILT_IN_SKILL_IDS: Final[frozenset[str]] = frozenset(
    {"pptx", DEEP_RESEARCH_SKILL_ID, PLUGIN_MANAGEMENT_SKILL_ID, HOSTED_PAGE_SKILL_ID}
)


def built_in_agent_definitions(
    built_in_skill_ids: Iterable[str],
) -> tuple[AgentDefinition, ...]:
    """The agent definitions of these built-ins, in the order of their names."""
    return tuple(
        agent
        for built_in_skill_id in sorted(set(built_in_skill_ids))
        for agent in BUILT_IN_SKILLS[built_in_skill_id].agents
    )


def built_in_agent_definition(address: str) -> AgentDefinition | None:
    """The agent definition that the code ships at this address, or None."""
    return next(
        (
            agent
            for definition in BUILT_IN_SKILLS.values()
            for agent in definition.agents
            if agent.address == address
        ),
        None,
    )


def skills_for_tools(
    skills: Iterable[ChatSkill], tool_names: Collection[str]
) -> list[ChatSkill]:
    """The `skills` that an agent with the tools `tool_names` can use: a
    built-in that requires a tool comes only with that tool. With no tool
    names, the skills that every agent can use, as the pickers list."""
    return [
        skill
        for skill in skills
        if skill.built_in_skill_id is None
        or BUILT_IN_SKILLS[skill.built_in_skill_id].requires_tool in (None, *tool_names)
    ]
