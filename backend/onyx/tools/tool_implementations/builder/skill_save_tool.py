"""skill_save: save a new skill or plugin for the user, after the user
approves its files on the approval card. The checks are the upload routes'."""

import io
import zipfile

from fastapi import UploadFile
from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.db.plugin import get_user_uploads_id, plugin_name_taken
from onyx.server.features.skill.api import (
    create_custom_skill,
    preview_plugin_upload,
    save_plugin_upload,
)
from onyx.skills.bundle import PLUGIN_MANIFEST_PATHS, SKILL_MD_NAME, open_bundle_zip
from onyx.skills.ingest import check_skill_bundle
from onyx.skills.plugin_bundle import MCP_JSON_PATH, read_plugin_bundle
from onyx.tools.constants import BUILDER_LOOKUP_TOOL_NAME, SKILL_SAVE_TOOL_NAME
from onyx.tools.tool_implementations.builder.base import SAVE_OUTCOMES, SaveTool
from onyx.tools.tool_implementations.builder.errors import BuilderError, refusal
from onyx.tools.tool_implementations.builder.lookup_tool import mcp_integration_urls
from onyx.tools.tool_implementations.builder.models import (
    MAX_SKILL_BYTES,
    MAX_SKILL_FILES,
    SkillSaveArgs,
)

DESCRIPTION = f"""Save a new skill or plugin for the user. {SAVE_OUTCOMES}

Rules:
- files maps each path, relative to the bundle root, to its full UTF-8 text. \
At most {MAX_SKILL_FILES} files and {MAX_SKILL_BYTES // (1024 * 1024)} MiB.
- A skill has SKILL.md at the root. It starts with YAML frontmatter that has \
name (lowercase letters, numbers and single hyphens) and description (when to \
use the skill).
- A plugin has plugin.json (or .claude-plugin/plugin.json) with a name, skills \
in skills/<name>/SKILL.md, and optional MCP servers in {MCP_JSON_PATH}.
- No wrapper folder, no .template files, no commands/, agents/, hooks/ or other \
parts that Onyx does not run.
- An MCP server URL must be a server_url from \
{BUILDER_LOOKUP_TOOL_NAME}(kind="integrations").
- The name must not be taken. A saved item is private; the user can share it \
from its page.

Skill example:
{{"files": {{"SKILL.md": "---\\nname: weekly-report\\ndescription: Write the \
weekly status report. Use when the user asks for a weekly report.\\n---\\n\\n\
# Weekly report\\n\\n1. ..."}}}}

Plugin example:
{{"files": {{"plugin.json": "{{\\"name\\": \\"zendesk-triage\\"}}", \
"skills/triage/SKILL.md": "---\\nname: triage\\ndescription: ...\\n---\\n...", \
"{MCP_JSON_PATH}": "{{\\"mcpServers\\": {{\\"zendesk\\": {{\\"type\\": \\"http\\", \
\\"url\\": \\"<server_url>\\"}}}}}}"}}}}"""


def _zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path, text in files.items():
            bundle.writestr(path, text.encode())
    return buffer.getvalue()


def _upload(files: dict[str, str]) -> UploadFile:
    return UploadFile(io.BytesIO(_zip(files)), filename="bundle.zip")


def _is_plugin(files: dict[str, str]) -> bool:
    return any(path in files for path in PLUGIN_MANIFEST_PATHS)


def _dropped(files: dict[str, str], saved_bundle: bytes) -> list[BuilderError]:
    """The files that a save would move or drop: a wrapper folder or a junk
    file such as .DS_Store. The card must show what is saved."""
    with open_bundle_zip(saved_bundle) as bundle:
        saved = {info.filename for info in bundle.infolist() if not info.is_dir()}
    return [
        BuilderError(
            file=path,
            message="A save would move or drop this file. Put the files at the "
            "bundle root and leave out system files.",
        )
        for path in sorted(files.keys() - saved)
    ]


class SkillSaveTool(SaveTool[SkillSaveArgs]):
    arguments = SkillSaveArgs

    @property
    def name(self) -> str:
        return SKILL_SAVE_TOOL_NAME

    @property
    def display_name(self) -> str:
        return "Save skill"

    @property
    def description(self) -> str:
        return DESCRIPTION

    def _check_plugin(
        self, db_session: Session, files: dict[str, str]
    ) -> list[BuilderError]:
        plugin = read_plugin_bundle(_zip(files))
        errors = _dropped(files, plugin.content)
        errors += [
            BuilderError(
                message=f"Onyx does not run the plugin part '{part.value}'. Remove it."
            )
            for part in plugin.manifest.unused_parts
        ]
        errors += [
            BuilderError(message=warning)
            for warning in [
                *plugin.warnings,
                *(warning for skill in plugin.skills for warning in skill.warnings),
            ]
        ]
        preview = preview_plugin_upload(plugin, True, None, None, self.user, db_session)
        allowed = mcp_integration_urls(self.user, db_session)
        errors += [
            BuilderError(
                file=MCP_JSON_PATH,
                message=f"The MCP server '{need.name}' does not use a server_url of "
                f"the user's integrations. Call {BUILDER_LOOKUP_TOOL_NAME}(kind="
                '"integrations") for valid URLs.',
            )
            for need in preview.needs
            if need.integration_id not in allowed
        ]
        if preview.target.name_taken:
            errors.append(
                BuilderError(
                    field="name",
                    message=f"The user already has a plugin named "
                    f"'{plugin.manifest.name}'. Pick another name.",
                )
            )
        return errors

    def _check_skill(
        self, db_session: Session, files: dict[str, str]
    ) -> list[BuilderError]:
        checked = check_skill_bundle(_zip(files), None)
        errors = _dropped(files, checked.bundle.content)
        name = checked.document.metadata.name
        uploads_id = get_user_uploads_id(self.user.id, db_session)
        if uploads_id is not None and plugin_name_taken(uploads_id, name, db_session):
            errors.append(
                BuilderError(
                    file=SKILL_MD_NAME,
                    field="name",
                    message=f"The user already has a skill named '{name}'. Pick "
                    "another name.",
                )
            )
        return errors

    def card(self, db_session: Session, args: SkillSaveArgs) -> dict[str, JsonValue]:
        files = args.files
        size = sum(
            len(path.encode()) + len(text.encode()) for path, text in files.items()
        )
        if len(files) > MAX_SKILL_FILES or size > MAX_SKILL_BYTES:
            raise refusal(
                BuilderError(
                    message=f"Use at most {MAX_SKILL_FILES} files and "
                    f"{MAX_SKILL_BYTES // (1024 * 1024)} MiB of text."
                )
            )
        errors = (
            self._check_plugin(db_session, files)
            if _is_plugin(files)
            else self._check_skill(db_session, files)
        )
        if errors:
            raise refusal(errors)
        # Only the files: a summary row could be faked by a file of its name.
        return dict(files)

    def save(self, db_session: Session, args: SkillSaveArgs) -> dict[str, JsonValue]:
        if _is_plugin(args.files):
            upload = save_plugin_upload(
                bundle=_upload(args.files),
                save_as_new=True,
                auto_enable=True,
                plugin_id=None,
                name=None,
                user=self.user,
                db_session=db_session,
            )
            skill, enabled = upload.plugin, upload.enabled
        else:
            skill = create_custom_skill(
                bundle=_upload(args.files),
                auto_enable=True,
                user=self.user,
                db_session=db_session,
            )
            enabled = skill.enabled
        return {"id": str(skill.id), "name": skill.name, "enabled": enabled}
