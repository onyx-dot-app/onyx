"""The skill authoring tools. The chat agent lists and reads the skills that
the user may edit with `skill_files`, which has one shape for every tool
family, and creates and changes skill files with the file tools of its
family's shape: `skill_apply_patch` (the apply_patch shape of the OpenAI
family), or `skill_edit` and `skill_write` (Claude Code's Edit and Write).
opencode splits its file tools by model family in the same way and has no
tool of its own for skills. Every tool calls skills/authoring.py, which saves
through the skill editor's paths. The tools have no tool row."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Final
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolExecutionMode, ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.prompts.skill_authoring_prompts import (
    SKILL_APPLY_PATCH_DESCRIPTION,
    SKILL_CHANGE_INTERRUPTED,
    SKILL_EDIT_DESCRIPTION,
    SKILL_FILE_PATH_DESCRIPTION,
    SKILL_FILES_DESCRIPTION,
    SKILL_FILES_OFFSET_DESCRIPTION,
    SKILL_FILES_PATH_DESCRIPTION,
    SKILL_LIBRARY_RULES,
    SKILL_WRITE_DESCRIPTION,
)
from onyx.skills.authoring import (
    SkillAuthoringError,
    SkillDrafts,
    find_editable_skill,
    list_editable_skills,
    read_skill_text,
    skill_files,
    skill_url,
    split_skill_path,
)
from onyx.skills.bundle import SKILL_MD_NAME
from onyx.skills.models import SavedSkill
from onyx.tools.constants import (
    SKILL_APPLY_PATCH_TOOL_NAME,
    SKILL_EDIT_TOOL_NAME,
    SKILL_FILES_TOOL_NAME,
    SKILL_WRITE_TOOL_NAME,
)
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    DIRECT_CALL,
    CodeModeExposure,
    CodeModeResultKind,
    CodeModeResultSpec,
    ToolCallException,
    ToolCallStyle,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.sandbox.models import (
    ApplyPatchFileChange,
    ApplyPatchResult,
    ChangedSkill,
)
from onyx.tools.tool_implementations.sandbox.patch import (
    FILE_TOOL_MAX_INPUT_BYTES,
    AddFile,
    DeleteFile,
    PatchError,
    SeekBudget,
    edit_text,
    ensure_unique_targets,
    parse_patch,
    summarize,
    update_contents,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_incognito_record_mode

logger = setup_logger()

SKILL_FILE_READ_MAX_CHARS: Final = 32000
# One skill file change at a time: a later change reads what an earlier one
# saved, and two saves of one skill would make the second stale.
_SKILL_FILE_CHANGES = "skill_file_changes"
_TEXT_RESULT = CodeModeResultSpec(kind=CodeModeResultKind.TEXT, annotation="str")


def _tool_error(message: str) -> ToolCallException:
    return ToolCallException(message, message)


def _onyx_error_message(error: OnyxError, files_tool: str) -> str:
    """The model-facing text of a refused save."""
    if error.error_code is OnyxErrorCode.PLUGIN_VERSION_STALE:
        return (
            "Someone saved the skill while you changed it, so nothing was "
            f"saved. Read it again with {files_tool} and redo the change."
        )
    return f"The skill was not saved: {error.detail}"


@contextmanager
def _skill_errors(files_tool: str) -> Iterator[None]:
    """Errors that the model can act on become tool errors."""
    try:
        yield
    except (SkillAuthoringError, PatchError) as error:
        raise _tool_error(str(error)) from error
    except OnyxError as error:
        if error.status_code >= 500:
            raise
        raise _tool_error(_onyx_error_message(error, files_tool)) from error


class _SkillAuthoringTool(Tool):
    """What the skill authoring tools share: the user, read again in each
    call's own session, and the names of the family's file tools, which the
    descriptions name."""

    id = None
    NAME: str
    DESCRIPTION: str
    arguments: type[BaseModel]
    code_mode_exposure = CodeModeExposure.IMMEDIATE
    code_mode_result = _TEXT_RESULT

    def __init__(self, user_id: UUID, family: ToolFamily) -> None:
        self.user_id = user_id
        self.family = family

    @property
    def name(self) -> str:
        return self.NAME

    @property
    def description(self) -> str:
        return self.describe(DIRECT_CALL)

    def describe(self, call: ToolCallStyle) -> str:
        called_name = call.called_name
        file_tools = SKILL_AUTHORING_SHAPES[self.family]
        rules = SKILL_LIBRARY_RULES.format(files=called_name(SKILL_FILES_TOOL_NAME))
        return self.DESCRIPTION.format(
            files=called_name(SKILL_FILES_TOOL_NAME),
            edit=called_name(SKILL_EDIT_TOOL_NAME),
            change=" or ".join(called_name(tool.NAME) for tool in file_tools),
            rules=rules,
        )

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.arguments, strict=True
        )

    @contextmanager
    def _session(self) -> Iterator[tuple[Session, User]]:
        with get_session_with_current_tenant() as db_session:
            user = fetch_user_by_id(db_session, self.user_id)
            if user is None:
                raise _tool_error("Your account no longer exists.")
            yield db_session, user


class SkillFilesArguments(BaseModel):
    path: str = Field(default="", description=SKILL_FILES_PATH_DESCRIPTION)
    offset: int = Field(default=0, ge=0, description=SKILL_FILES_OFFSET_DESCRIPTION)


class SkillFilesTool(_SkillAuthoringTool):
    """Lists the skills that the user may edit, lists a skill's files, or
    reads one file."""

    rank = ToolRank.SKILL_FILES
    NAME = SKILL_FILES_TOOL_NAME
    DESCRIPTION = SKILL_FILES_DESCRIPTION
    arguments = SkillFilesArguments
    display_name = "Skill files"

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        request = parse_tool_arguments(SkillFilesArguments, invocation.arguments)
        with _skill_errors(self.name), self._session() as (db_session, user):
            if not request.path.strip(" /."):
                content = self._list_skills(user, db_session, request.offset)
                return ToolResult(content=content)
            folder, inner = split_skill_path(request.path)
            plugin = find_editable_skill(folder, user, db_session)
            if plugin is None:
                raise SkillAuthoringError(
                    f"No skill that you can edit is in folder '{folder}/'. Call "
                    f"{context.called_name(SKILL_FILES_TOOL_NAME)} with no path "
                    "to list the skills you can edit."
                )
            if not inner:
                files = skill_files(plugin, db_session)
                lines = [f"Files of skill {plugin.name} ({skill_url(plugin.id)}):"]
                lines += [
                    f"- {folder}/{file.path} ({file.size} bytes)" for file in files
                ]
                return ToolResult(content="\n".join(lines))
            text = read_skill_text(plugin, inner, db_session)
        start = min(request.offset, len(text))
        end = min(start + SKILL_FILE_READ_MAX_CHARS, len(text))
        content = text[start:end]
        if end < len(text):
            content += (
                f"\n\n[Characters {start}-{end} of {len(text)}. Use "
                f"offset={end} to continue reading.]"
            )
        return ToolResult(content=content)

    def _list_skills(self, user: User, db_session: Session, offset: int) -> str:
        page = list_editable_skills(user, db_session, offset=offset)
        if not page.skills:
            return (
                "You cannot edit any skills yet."
                if page.total == 0
                else "No skills at this offset."
            ) + f" Create one by writing <new-skill>/{SKILL_MD_NAME}."
        lines = ["Skills you can edit (folder, owner: description):"]
        for skill in page.skills:
            owner = (
                "yours" if skill.shared_by is None else f"shared by {skill.shared_by}"
            )
            lines.append(f"- {skill.folder}/ ({owner}): {skill.description}")
        end = offset + len(page.skills)
        if end < page.total:
            lines.append(f"{page.total - end} more skills: use offset={end}.")
        return "\n".join(lines)


class _SkillFileTool(_SkillAuthoringTool):
    """What the skill file tools share: one change at a time, and the save of
    the drafts that a call changed."""

    rank = ToolRank.SKILL_FILE_EDIT
    sequence_group = _SKILL_FILE_CHANGES

    def __init__(self, user_id: UUID, family: ToolFamily) -> None:
        super().__init__(user_id, family)
        self.interrupted_result = ToolResult(
            content=SKILL_CHANGE_INTERRUPTED.format(files=SKILL_FILES_TOOL_NAME),
            is_error=True,
        )

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    def _change(
        self,
        invocation: ToolInvocation,
        context: ToolContext,
        changes: Callable[[SkillDrafts], list[ApplyPatchFileChange]],
        summary: Callable[[list[ApplyPatchFileChange]], str],
    ) -> ToolResult:
        """Apply `changes` to the drafts of one call and save them."""
        if get_current_incognito_record_mode() is not None:
            raise _tool_error("Skills cannot be changed in an incognito chat.")
        with (
            _skill_errors(context.called_name(SKILL_FILES_TOOL_NAME)),
            self._session() as (
                db_session,
                user,
            ),
        ):
            drafts = SkillDrafts(user, db_session)
            files = changes(drafts)
            invocation.cancellation.check()
            saved = drafts.save()
        return ToolResult(
            content="\n".join([summary(files), *map(_saved_line, saved)]),
            details=ApplyPatchResult(
                files=files,
                skills=[
                    ChangedSkill(
                        id=str(skill.id),
                        name=skill.name,
                        created=skill.created,
                        changed=skill.version_id is not None,
                    )
                    for skill in saved
                ],
            ),
        )


def _saved_line(skill: SavedSkill) -> str:
    if skill.created:
        return (
            f"Created skill {skill.name} ({skill_url(skill.id)}). It is private to the "
            "user and on in their chats; the user can share it from its page."
        )
    if skill.version_id is None:
        return f"Skill {skill.name} is unchanged: its files are the same."
    return f"Saved a new version of skill {skill.name} ({skill_url(skill.id)})."


def _file_path(path: str) -> tuple[str, str]:
    """The folder and the file of a skill file path."""
    folder, inner = split_skill_path(path)
    if not inner:
        raise SkillAuthoringError(
            f"'{path}' names a skill folder, not a file, such as "
            f"{folder}/{SKILL_MD_NAME}."
        )
    return folder, inner


class SkillApplyPatchArguments(BaseModel):
    input: str = Field(description="The full patch text.")


class SkillApplyPatchTool(_SkillFileTool):
    NAME = SKILL_APPLY_PATCH_TOOL_NAME
    DESCRIPTION = SKILL_APPLY_PATCH_DESCRIPTION
    arguments = SkillApplyPatchArguments
    display_name = "Edit skills"

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        patch = parse_tool_arguments(SkillApplyPatchArguments, invocation.arguments)
        if len(patch.input.encode()) > FILE_TOOL_MAX_INPUT_BYTES:
            raise _tool_error(
                f"The patch is larger than {FILE_TOOL_MAX_INPUT_BYTES} bytes; "
                "split it into smaller patches."
            )
        try:
            hunks = parse_patch(patch.input)
            ensure_unique_targets(hunks, lambda path: "/".join(split_skill_path(path)))
        except (PatchError, SkillAuthoringError) as error:
            raise _tool_error(f"The patch is invalid: {error}") from error

        def changes(drafts: SkillDrafts) -> list[ApplyPatchFileChange]:
            budget = SeekBudget(invocation.cancellation.check)
            files: list[ApplyPatchFileChange] = []
            for hunk in hunks:
                folder, inner = _file_path(hunk.path)
                label = f"{folder}/{inner}"
                if isinstance(hunk, AddFile):
                    draft = drafts.draft(folder, create=True)
                    change = "update" if draft.exists(inner) else "add"
                    draft.write_text(inner, hunk.contents)
                    files.append(ApplyPatchFileChange(path=label, change=change))
                    continue
                draft = drafts.draft(folder, create=False)
                if isinstance(hunk, DeleteFile):
                    draft.delete(inner)
                    files.append(ApplyPatchFileChange(path=label, change="delete"))
                    continue
                original = draft.read_text(inner)
                if original is None:
                    raise SkillAuthoringError(
                        f"Failed to read file to update {label}: No such file"
                    )
                updated = update_contents(
                    label, original, hunk.chunks, budget, unique=True
                )
                move_label: str | None = None
                if hunk.move_path is not None:
                    move_folder, move_inner = _file_path(hunk.move_path)
                    if move_folder != folder:
                        raise SkillAuthoringError(
                            f"{label} can move only within its skill, not to "
                            f"{hunk.move_path}"
                        )
                    draft.delete(inner)
                    draft.write_text(move_inner, updated)
                    move_label = f"{folder}/{move_inner}"
                else:
                    draft.write_text(inner, updated)
                files.append(
                    ApplyPatchFileChange(
                        path=label, change="update", move_path=move_label
                    )
                )
            return files

        return self._change(invocation, context, changes, lambda _: summarize(hunks))


class SkillEditArguments(BaseModel):
    """The arguments of Claude Code's Edit tool."""

    file_path: str = Field(description=SKILL_FILE_PATH_DESCRIPTION)
    old_string: str = Field(description="The text to replace")
    new_string: str = Field(
        description="The text to replace it with (must be different from old_string)"
    )
    replace_all: bool = Field(
        default=False,
        description="Replace all occurrences of old_string (default false)",
    )


class SkillEditTool(_SkillFileTool):
    NAME = SKILL_EDIT_TOOL_NAME
    DESCRIPTION = SKILL_EDIT_DESCRIPTION
    arguments = SkillEditArguments
    display_name = "Edit skill"

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        arguments = parse_tool_arguments(SkillEditArguments, invocation.arguments)
        if (
            len(arguments.old_string.encode()) + len(arguments.new_string.encode())
            > FILE_TOOL_MAX_INPUT_BYTES
        ):
            raise _tool_error(
                f"The input is larger than {FILE_TOOL_MAX_INPUT_BYTES} bytes; "
                "make smaller changes."
            )

        def changes(drafts: SkillDrafts) -> list[ApplyPatchFileChange]:
            folder, inner = _file_path(arguments.file_path)
            draft = drafts.draft(folder, create=not arguments.old_string)
            original = draft.read_text(inner)
            draft.write_text(
                inner,
                edit_text(
                    original,
                    arguments.old_string,
                    arguments.new_string,
                    arguments.replace_all,
                ),
            )
            return [
                ApplyPatchFileChange(
                    path=f"{folder}/{inner}",
                    change="add" if original is None else "update",
                )
            ]

        def summary(files: list[ApplyPatchFileChange]) -> str:
            [file] = files
            if arguments.replace_all:
                return (
                    f"The file {file.path} has been updated. All occurrences "
                    "were successfully replaced."
                )
            return f"The file {file.path} has been updated successfully."

        return self._change(invocation, context, changes, summary)


class SkillWriteArguments(BaseModel):
    """The arguments of Claude Code's Write tool."""

    file_path: str = Field(description=SKILL_FILE_PATH_DESCRIPTION)
    content: str = Field(description="The content to write to the file")


class SkillWriteTool(_SkillFileTool):
    NAME = SKILL_WRITE_TOOL_NAME
    DESCRIPTION = SKILL_WRITE_DESCRIPTION
    arguments = SkillWriteArguments
    display_name = "Write skill file"

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        arguments = parse_tool_arguments(SkillWriteArguments, invocation.arguments)
        if len(arguments.content.encode()) > FILE_TOOL_MAX_INPUT_BYTES:
            raise _tool_error(
                f"The content is larger than {FILE_TOOL_MAX_INPUT_BYTES} bytes."
            )

        def changes(drafts: SkillDrafts) -> list[ApplyPatchFileChange]:
            folder, inner = _file_path(arguments.file_path)
            draft = drafts.draft(folder, create=True)
            existed = draft.exists(inner)
            draft.write_text(inner, arguments.content)
            return [
                ApplyPatchFileChange(
                    path=f"{folder}/{inner}", change="update" if existed else "add"
                )
            ]

        def summary(files: list[ApplyPatchFileChange]) -> str:
            [file] = files
            if file.change == "add":
                return f"File created successfully at: {file.path}"
            return f"The file {file.path} has been updated successfully."

        return self._change(invocation, context, changes, summary)


# The skill file tools of each tool family, in the shapes of its file tools.
SKILL_AUTHORING_SHAPES: Mapping[ToolFamily, tuple[type[_SkillFileTool], ...]] = {
    ToolFamily.OPENAI: (SkillApplyPatchTool,),
    ToolFamily.CLAUDE: (SkillEditTool, SkillWriteTool),
}
SKILL_AUTHORING_TOOL_NAMES = frozenset(
    {SKILL_FILES_TOOL_NAME}
    | {tool.NAME for tools in SKILL_AUTHORING_SHAPES.values() for tool in tools}
)


def skill_authoring_tools(user_id: UUID, family: ToolFamily) -> list[Tool]:
    """The skill authoring tools of a model of `family`."""
    return [
        SkillFilesTool(user_id, family),
        *(tool(user_id, family) for tool in SKILL_AUTHORING_SHAPES[family]),
    ]
