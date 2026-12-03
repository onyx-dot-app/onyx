"""save_skill: save a skill or plugin that the agent wrote, for the user. The
approval card shows every file, and the tool saves only the files that the
user approved. The checks and the save are the upload routes'.

With the sandbox, the agent writes the files with its own file tools (Claude
Code's write and edit, Codex's apply_patch) and saves the folder, as the
skill-creator skills of Claude Code and Codex do. Without it, the agent sends
the whole SKILL.md, as claude.ai's skill proposals do."""

import hashlib
import io
import json
import zipfile
from functools import cached_property
from typing import Final
from uuid import UUID

from fastapi import UploadFile
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolExecutionMode, ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationKind
from onyx.db.models import User
from onyx.db.plugin import (
    find_upload_target,
    get_user_uploads_id,
    next_version_number,
    plugin_name_taken,
)
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import SKILL_SAVE_ACTION_KEY
from onyx.integrations.service import list_member_integrations
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.microvm.models import FileType
from onyx.server.features.sandbox.harness_base import (
    HarnessSandboxError,
    session_relative_path,
)
from onyx.server.features.skill.api import (
    create_custom_skill,
    inspect_custom_skill_bundle_upload,
    inspect_plugin_upload,
    replace_current_user_skill_bundle,
    save_plugin_upload,
)
from onyx.skills.bundle import (
    PLUGIN_MANIFEST_PATHS,
    SKILL_MD_NAME,
    is_dropped_bundle_path,
)
from onyx.skills.naming import name_error
from onyx.skills.plugin_bundle import MCP_JSON_PATH
from onyx.tools.constants import SAVE_SKILL_TOOL_NAME
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.utils.logger import setup_logger
from onyx.utils.url import mcp_server_url_problem

logger = setup_logger()

MAX_FILES: Final = 100
MAX_BYTES: Final = 10 * 1024 * 1024
# The card's first row; each file's row starts with "./", so no file has it.
SAVES_ROW: Final = "Saves"

_SKILL_FORMAT = """A skill is a SKILL.md file that starts with YAML frontmatter:

---
name: weekly-report
description: Write the weekly status report from the team's tickets. Use when \
the user asks for a weekly report or a status update.
---

# Weekly report
...

- name: lowercase letters, digits and single hyphens, at most 64 characters.
- description: what the skill does and when to use it, at most 1024 \
characters, no < or >. An agent picks the skill from its description alone, \
so name the requests that it handles.
- The body is the instructions that an agent follows. Write them for an \
agent that has not seen this chat."""

_OUTCOMES = """The user sees every file on an approval card. Nothing is saved \
until the user approves it. The result is {"outcome": "saved", ...}. If a \
check fails, the result is {"outcome": "invalid", "errors": [...]} at once: \
fix what each error says and call again. If the user rejects the card, ask \
what to change."""

FOLDER_DESCRIPTION = f"""Save a skill or a plugin for the user. Write its \
files in a folder of the working directory with your file tools first, then \
call this tool with the folder.

{_SKILL_FORMAT}

A skill folder has SKILL.md at its root. Keep SKILL.md short: put long \
reference material in references/, scripts in scripts/ and templates in \
assets/, and say in SKILL.md when to read or run each one.

A plugin folder has plugin.json (or .claude-plugin/plugin.json or \
.codex-plugin/plugin.json) with {{"name": "<plugin-name>"}}, each skill in \
skills/<skill-name>/SKILL.md, and optional MCP servers in {MCP_JSON_PATH}: \
{{"mcpServers": {{"<name>": {{"type": "http", "url": "<url>"}}}}}}. An MCP \
server URL must be one of the user's integration URLs at the end of this \
description. Onyx does \
not run commands/, agents/, hooks/ or other plugin parts: leave them out.

If the user made a skill or plugin with the same name before, the save adds a \
new version of it. To change one, load it, copy its files to a folder in the \
working directory, change only what the user asked, and save that folder.

{_OUTCOMES}"""

SKILL_MD_DESCRIPTION = f"""Save a skill for the user from its complete \
SKILL.md.

{_SKILL_FORMAT}

This chat has no working directory, so a skill is one SKILL.md file and you \
cannot save a plugin.

If the user made a skill with the same name before, the save adds a new \
version of it. To change one, read its SKILL.md first and change only what the \
user asked.

{_OUTCOMES}"""


class SaveSkillFolderArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        min_length=1,
        description="The folder with SKILL.md or the plugin manifest at its "
        "root, relative to the working directory or absolute inside it.",
    )


class SaveSkillMdArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill_md: str = Field(
        min_length=1,
        description="The complete SKILL.md exactly as it should be saved: "
        "the frontmatter, then the full instructions.",
    )


class _Target(BaseModel):
    """Where the save goes: a new skill or plugin, or a new version of the
    one with `plugin_id`."""

    plugin: bool
    name: str
    plugin_id: UUID | None
    version: int


class _Error(BaseModel):
    file: str | None = None
    message: str


def _refusal(*errors: _Error) -> ToolCallException:
    text = json.dumps(
        {
            "outcome": "invalid",
            "errors": [error.model_dump(exclude_none=True) for error in errors],
        },
        ensure_ascii=False,
    )
    return ToolCallException(text, text)


def _refuse(message: str, file: str | None = None) -> ToolCallException:
    return _refusal(_Error(file=file, message=message))


def _read_folder(turn: SandboxTurn, path: str) -> dict[str, bytes]:
    """The files in the folder and its subfolders, by their path in it,
    without the files that an upload drops."""
    ref = turn.start_call()
    try:
        root = session_relative_path(ref.session_id, path)
    except HarnessSandboxError as error:
        raise _refuse(str(error)) from error
    if not root:
        raise _refuse("Give the folder of the skill, not the working directory.")
    session = turn.sandbox.session_files(ref)
    files: dict[str, bytes] = {}
    size = 0
    folders = [root]
    while folders:
        listing = session.list_files(
            folders.pop(), max_entries=MAX_FILES + 1, include_hidden=True
        )
        for entry in listing.entries:
            relative = entry.path.removeprefix(f"{root}/")
            if is_dropped_bundle_path(relative):
                continue
            if entry.type is FileType.DIRECTORY:
                folders.append(entry.path)
                continue
            if entry.type is not FileType.REGULAR:
                raise _refuse("Save only regular files, not links.", relative)
            size += entry.size
            if listing.truncated or len(files) >= MAX_FILES or size > MAX_BYTES:
                raise _refuse(
                    f"Save at most {MAX_FILES} files and "
                    f"{MAX_BYTES // (1024 * 1024)} MiB."
                )
            files[relative] = turn.sandbox.read_file(
                ref, entry.path, max_bytes=MAX_BYTES
            )
    if not files:
        raise _refuse(f"{path} has no files. Write the skill there first.")
    return dict(sorted(files.items()))


def _shown(data: bytes) -> str:
    """A file as the card shows it: its text, or what identifies its bytes."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = "\0"
    if "\0" not in text:
        return text
    return f"Binary file, {len(data)} bytes, SHA-256 {hashlib.sha256(data).hexdigest()}"


def _upload(files: dict[str, bytes], name: str) -> UploadFile:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for path, data in files.items():
            bundle.writestr(path, data)
    buffer.seek(0)
    return UploadFile(buffer, filename=name)


class SaveSkillTool(Tool):
    rank = ToolRank.SKILLS_SAVE
    id = None
    name = SAVE_SKILL_TOOL_NAME
    display_name = "Save skill"
    code_mode_exposure = CodeModeExposure.DIRECT
    approval = ToolApprovalScope(integration_id=None, action_id=SKILL_SAVE_ACTION_KEY)
    interrupted_result = ToolResult(
        content="The save stopped before it finished, so it may not have saved. "
        "Ask the user to check their skills before you save again.",
        is_error=True,
    )

    def __init__(self, user: User, turn: SandboxTurn | None) -> None:
        self.user = user
        # The chat's sandbox: the agent saves a folder. Without it, a SKILL.md.
        self._turn = turn

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    @cached_property
    def description(self) -> str:
        if self._turn is None:
            return SKILL_MD_DESCRIPTION
        with get_session_with_current_tenant() as db_session:
            servers = self._integration_servers(db_session)
        return f"{FOLDER_DESCRIPTION}\n\n" + (
            "The server URLs of the user's integrations:\n" + "\n".join(servers)
            if servers
            else "The user has no integration with a server URL that a plugin can use."
        )

    @property
    def arguments(self) -> type[BaseModel]:
        return SaveSkillMdArguments if self._turn is None else SaveSkillFolderArguments

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.arguments
        )

    def _files(self, arguments: dict[str, JsonValue]) -> dict[str, bytes]:
        if self._turn is None:
            skill_md = parse_tool_arguments(SaveSkillMdArguments, arguments).skill_md
            return {SKILL_MD_NAME: skill_md.encode()}
        path = parse_tool_arguments(SaveSkillFolderArguments, arguments).path
        try:
            return _read_folder(self._turn, path)
        except HarnessSandboxError as error:
            raise _refuse(f"Could not read {path}: {error}") from error

    def _integration_servers(self, db_session: Session) -> list[str]:
        """A line for each MCP integration of the user whose server URL a
        plugin can use: one that holds no credential."""
        return sorted(
            f"- {integration.name}: {integration.server_url}"
            for integration in list_member_integrations(self.user, db_session)
            if integration.kind is IntegrationKind.MCP
            and integration.server_url is not None
            and mcp_server_url_problem(integration.server_url) is None
        )

    def _plugin_target(self, db_session: Session, files: dict[str, bytes]) -> _Target:
        preview = inspect_plugin_upload(
            bundle=_upload(files, "plugin.zip"),
            save_as_new=False,
            plugin_id=None,
            name=None,
            user=self.user,
            db_session=db_session,
        )
        errors = [
            _Error(
                message=f"Onyx does not run the plugin part {part.value}. Remove it."
            )
            for part in preview.manifest.unused_parts
        ]
        errors += [_Error(message=warning) for warning in preview.warnings]
        errors += [
            _Error(file=skill.path, message=warning)
            for skill in preview.skills
            for warning in skill.warnings
        ]
        unmatched = [need.name for need in preview.needs if need.integration_id is None]
        if unmatched:
            servers = self._integration_servers(db_session)
            errors.append(
                _Error(
                    file=MCP_JSON_PATH,
                    message=f"The MCP servers {unmatched} must use the server URL of "
                    "one of the user's integrations. "
                    + (
                        "The user's integrations:\n" + "\n".join(servers)
                        if servers
                        else "The user has none: leave the MCP servers out, or "
                        "ask the user to add the integration first."
                    ),
                )
            )
        target = preview.target
        if target.name_taken:
            errors.append(
                _Error(
                    message=f"The user has another skill or plugin named "
                    f"{target.plugin_name}. Pick another name."
                )
            )
        if preview.unchanged:
            errors.append(
                _Error(
                    message=f"The files equal version {target.version_number} of "
                    f"{target.plugin_name}, so there is nothing to save."
                )
            )
        if errors:
            raise _refusal(*errors)
        return _Target(
            plugin=True,
            name=target.plugin_name,
            plugin_id=target.plugin_id,
            version=target.version_number,
        )

    def _skill_target(self, db_session: Session, files: dict[str, bytes]) -> _Target:
        if SKILL_MD_NAME not in files:
            raise _refuse(
                f"Put {SKILL_MD_NAME} at the root of a skill folder, or plugin.json "
                "at the root of a plugin folder."
            )
        name = inspect_custom_skill_bundle_upload(
            upload=_upload(files, "skill.zip"), user=self.user
        ).name
        if (error := name_error(name, f"skill name '{name}'")) is not None:
            raise _refuse(error, SKILL_MD_NAME)
        existing = find_upload_target(name, self.user, db_session, skill=True)
        if existing is not None:
            return _Target(
                plugin=False,
                name=name,
                plugin_id=existing.id,
                version=next_version_number(existing.id, db_session),
            )
        uploads_id = get_user_uploads_id(self.user.id, db_session)
        if uploads_id is not None and plugin_name_taken(uploads_id, name, db_session):
            raise _refuse(
                f"The user has a plugin named {name}. Pick another name.",
                SKILL_MD_NAME,
            )
        return _Target(plugin=False, name=name, plugin_id=None, version=1)

    def _check(
        self, db_session: Session, files: dict[str, bytes]
    ) -> tuple[_Target, dict[str, JsonValue]]:
        """Check the files as the save will, and return where they save and
        the card. Raises a refusal."""
        try:
            target = (
                self._plugin_target(db_session, files)
                if any(path in files for path in PLUGIN_MANIFEST_PATHS)
                else self._skill_target(db_session, files)
            )
        except OnyxError as error:
            raise _refuse(error.detail) from error
        kind = "plugin" if target.plugin else "skill"
        card: dict[str, JsonValue] = {
            SAVES_ROW: f"A new {kind} named {target.name}"
            if target.plugin_id is None
            else f"Version {target.version} of the {kind} {target.name}"
        }
        card |= {f"./{path}": _shown(data) for path, data in files.items()}
        return target, card

    def _save(
        self, db_session: Session, target: _Target, files: dict[str, bytes]
    ) -> dict[str, JsonValue]:
        if target.plugin:
            upload = save_plugin_upload(
                bundle=_upload(files, "plugin.zip"),
                save_as_new=target.plugin_id is None,
                auto_enable=True,
                plugin_id=target.plugin_id,
                name=None,
                user=self.user,
                db_session=db_session,
            )
            skill, enabled = upload.plugin, upload.enabled
            version = upload.target.version_number
        else:
            skill = (
                create_custom_skill(
                    bundle=_upload(files, "skill.zip"),
                    auto_enable=True,
                    user=self.user,
                    db_session=db_session,
                )
                if target.plugin_id is None
                else replace_current_user_skill_bundle(
                    plugin_id=target.plugin_id,
                    bundle=_upload(files, "skill.zip"),
                    base_version_id=None,
                    user=self.user,
                    db_session=db_session,
                )
            )
            enabled, version = skill.enabled, target.version
        return {
            "kind": "plugin" if target.plugin else "skill",
            "name": skill.name,
            "version": version,
            "enabled": enabled,
        }

    def approval_details(
        self, arguments: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        # A call that fails its checks gets no card: _run reports the errors.
        try:
            files = self._files(arguments)
            with get_session_with_current_tenant() as db_session:
                target, card = self._check(db_session, files)
        except ToolCallException:
            return None
        except Exception:
            logger.exception("save_skill_card_failed")
            return None
        return ToolApprovalDetails(
            display_name="Save plugin" if target.plugin else "Save skill",
            payload=card,
        )

    def _run(
        self,
        invocation: ToolInvocation,
        context: ToolContext,  # noqa: ARG002
    ) -> ToolResult:
        files = self._files(invocation.arguments)
        with get_session_with_current_tenant() as db_session:
            target, card = self._check(db_session, files)
            if invocation.approved is None:
                raise _refuse("The user did not see this save. Call again.")
            # The user approved these files and this target, not others.
            if invocation.approved.display_arguments != card:
                raise _refuse(
                    "The files or the saved skills changed after the user "
                    "approved the card. Call again to show the user the new card."
                )
            try:
                saved = self._save(db_session, target, files)
            except OnyxError as error:
                raise _refuse(error.detail) from error
        return ToolResult(
            content=json.dumps({"outcome": "saved", **saved}, ensure_ascii=False)
        )
