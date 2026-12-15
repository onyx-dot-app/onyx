"""Tools that list the user's skills and read their instructions. Each call
reads the user's current skills, as Codex reads the current files."""

from collections.abc import Callable, Mapping, Sequence
from typing import Final, NamedTuple

from pydantic import BaseModel, Field

from onyx.agents.tools import ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.db.skill import find_chat_skill, list_chat_skills
from onyx.integrations.plugin_needs import unavailable_need_names
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.prompts.skill_prompts import SKILLS_UNAVAILABLE_INTEGRATIONS_LINE
from onyx.skills.chat import (
    record_skill_use,
    render_skills_catalog,
    truncate_catalog_description,
)
from onyx.skills.content import read_chat_skills_md
from onyx.skills.models import SkillsCatalog, SkillsCatalogEntry
from onyx.tools.constants import (
    SKILL_TOOL_NAME,
    SKILLS_LIST_TOOL_NAME,
    SKILLS_READ_TOOL_NAME,
)
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeResultKind,
    CodeModeResultSpec,
    ToolArguments,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank

SKILLS_PER_PAGE: Final = 20
SKILL_READ_MAX_CHARS: Final = 32000


class SkillsListArguments(BaseModel):
    offset: int = Field(default=0, ge=0, description="Skills to skip.")


class SkillReadRequest(NamedTuple):
    """A call of the skill read operation: a skill's SKILL.md from a
    character."""

    name: str
    start_char: int


_START_CHAR_DESCRIPTION = "Character offset to continue a long SKILL.md."


class SkillsReadArguments(ToolArguments[SkillReadRequest]):
    name: str = Field(min_length=1, description="Skill name.")
    start_char: int = Field(default=0, ge=0, description=_START_CHAR_DESCRIPTION)

    def request(self) -> SkillReadRequest:
        return SkillReadRequest(name=self.name, start_char=self.start_char)


class SkillArguments(ToolArguments[SkillReadRequest]):
    skill: str = Field(min_length=1, description="The skill name.")
    start_char: int = Field(default=0, ge=0, description=_START_CHAR_DESCRIPTION)

    def request(self) -> SkillReadRequest:
        return SkillReadRequest(name=self.skill, start_char=self.start_char)


class SkillReadShape(NamedTuple):
    """How one tool family names and calls the skill read operation;
    skills_list has one name in every shape."""

    name: str
    arguments: type[ToolArguments[SkillReadRequest]]
    # The family whose chats list the skills: a built-in can be for one
    # family only (BuiltInSkillDefinition.tool_family).
    family: ToolFamily


SKILL_READ_SHAPES: Mapping[ToolFamily, SkillReadShape] = {
    ToolFamily.OPENAI: SkillReadShape(
        SKILLS_READ_TOOL_NAME, SkillsReadArguments, ToolFamily.OPENAI
    ),
    ToolFamily.CLAUDE: SkillReadShape(
        SKILL_TOOL_NAME, SkillArguments, ToolFamily.CLAUDE
    ),
}
SKILLS_READ_TOOL_NAMES = frozenset(shape.name for shape in SKILL_READ_SHAPES.values())


class _SkillTool(Tool):
    id = None
    code_mode_exposure = CodeModeExposure.IMMEDIATE
    code_mode_result = CodeModeResultSpec(
        kind=CodeModeResultKind.TEXT, annotation="str"
    )
    arguments: type[BaseModel]

    def __init__(
        self,
        user: User,
        read_shape: SkillReadShape,
        *,
        with_sandbox: bool,
        tool_family: ToolFamily | None = None,
    ) -> None:
        """`tool_family`: the family whose built-ins the turn lists, in a turn
        with that family's connector functions (BuiltInSkillDefinition.tool_family);
        None lists none of them."""
        self.user = user
        self.with_sandbox = with_sandbox
        self.read_shape = read_shape
        self.tool_family = tool_family

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.arguments
        )


class SkillsListTool(_SkillTool):
    rank = ToolRank.SKILLS_LIST
    name = SKILLS_LIST_TOOL_NAME
    display_name = "List skills"
    arguments = SkillsListArguments

    def __init__(
        self,
        user: User,
        read_shape: SkillReadShape,
        *,
        with_sandbox: bool,
        has_skills: bool,
    ) -> None:
        super().__init__(user, read_shape, with_sandbox=with_sandbox)
        # The user had a skill when the turn started. Code mode chats get the
        # tool also without one, and their prompt then needs no catalog.
        self.has_skills = has_skills

    @property
    def description(self) -> str:
        return self.describe(str)

    def describe(self, called_name: Callable[[str], str]) -> str:
        return (
            f"List the skills you can use, {SKILLS_PER_PAGE} at a time, with their "
            f"descriptions. Read one with {called_name(self.read_shape.name)}."
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = parse_tool_arguments(SkillsListArguments, invocation.arguments)
        with get_session_with_current_tenant() as db_session:
            skills = list_chat_skills(
                db_session,
                self.user,
                with_sandbox=self.with_sandbox,
                tool_family=self.tool_family,
            )
        if not skills:
            return ToolResult(content="The user has no skills yet.")
        page = skills[request.offset : request.offset + SKILLS_PER_PAGE]
        lines = [
            f"- {skill.name}: {truncate_catalog_description(skill.description)}"
            for skill in page
        ]
        end = request.offset + len(page)
        if end < len(skills):
            lines.append(f"{len(skills) - end} more skills: use offset={end}.")
        return ToolResult(
            content="\n".join(lines) if lines else "No skills at this offset.",
        )


class SkillsReadTool(_SkillTool):
    """Reads a skill's SKILL.md; the tool family's shape (SKILL_READ_SHAPES)
    names it and takes its arguments."""

    rank = ToolRank.SKILLS_READ
    display_name = "Read skill"
    description = (
        "Read the SKILL.md of a skill by name. Read the whole file before you "
        "use the skill."
    )

    def __init__(
        self,
        user: User,
        read_shape: SkillReadShape,
        *,
        with_sandbox: bool,
        tool_family: ToolFamily | None = None,
    ) -> None:
        super().__init__(
            user, read_shape, with_sandbox=with_sandbox, tool_family=tool_family
        )
        self.arguments = read_shape.arguments

    @property
    def name(self) -> str:
        return self.read_shape.name

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        request = parse_tool_arguments(
            self.read_shape.arguments, invocation.arguments
        ).request()
        with get_session_with_current_tenant() as db_session:
            skill = find_chat_skill(
                request.name,
                db_session,
                self.user,
                with_sandbox=self.with_sandbox,
                tool_family=self.tool_family,
            )
            if skill is None:
                raise ToolCallException(
                    message=f"Unknown skill: {request.name}",
                    llm_facing_message=(
                        f"No skill is named '{request.name}'. Call "
                        f"{context.called_name(SKILLS_LIST_TOOL_NAME)} for the "
                        "skills you can use."
                    ),
                )
            skill_md = read_chat_skills_md(
                [skill], self.user.id, db_session, with_sandbox=self.with_sandbox
            ).get((skill.version_id, skill.path))
        if skill_md is None:
            raise ToolCallException(
                message=f"Unreadable skill: {request.name}",
                llm_facing_message=(
                    f"The SKILL.md of skill '{request.name}' cannot be read now."
                ),
            )
        record_skill_use(self.user.id, skill)
        end = min(request.start_char + SKILL_READ_MAX_CHARS, len(skill_md))
        content = skill_md[request.start_char : end]
        if end < len(skill_md):
            content += (
                f"\n\n[Characters {request.start_char}-{end} of {len(skill_md)}. "
                f"Use start_char={end} to continue reading.]"
            )
        return ToolResult(content=content)


def skills_catalog(
    tools: Sequence[Tool],
    context_window_tokens: int,
    called_name: Callable[[str], str] = str,
) -> SkillsCatalog | None:
    """The catalog of the user's current skills, for the prompt of an agent
    that has `skills_list`, naming the skill tools by `called_name`. Each
    chat agent builds it once, when the agent is built; the chat context
    snapshot (chat/context_snapshot.py) keeps the prompt's catalog the same
    while a cached prompt can be reused."""
    list_tool = next((tool for tool in tools if isinstance(tool, SkillsListTool)), None)
    if list_tool is None or not list_tool.has_skills:
        return None
    with get_session_with_current_tenant() as db_session:
        skills = list_chat_skills(
            db_session,
            list_tool.user,
            with_sandbox=list_tool.with_sandbox,
            tool_family=list_tool.tool_family,
        )
        text = render_skills_catalog(
            skills,
            context_window_tokens,
            read_tool_name=list_tool.read_shape.name,
            called_name=called_name,
        )
        if text is None:
            return None
        unavailable = unavailable_need_names(
            list_tool.user, {skill.version_id for skill in skills}, db_session
        )
    if unavailable:
        text += "\n" + SKILLS_UNAVAILABLE_INTEGRATIONS_LINE.format(
            names=", ".join(unavailable)
        )
    return SkillsCatalog(
        text=text,
        skills=tuple(
            SkillsCatalogEntry(
                name=skill.name,
                description=truncate_catalog_description(
                    skill.short_description or skill.description
                ),
            )
            for skill in skills
        ),
        unavailable_integrations=tuple(unavailable),
    )
