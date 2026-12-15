"""Helpers for reading skill source content."""

from collections.abc import Collection, Iterable
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.db.plugin import (
    SkillKey,
    StoredVersionContent,
    get_skills_bundle_paths,
    get_stored_version_content,
    get_visible_versions_skill_md,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.prompts.skill_prompts import SKILL_FILES_LINE
from onyx.server.features.sandbox.models import chat_skill_folder
from onyx.skills.built_in import (
    BUILT_IN_SKILLS,
    BuiltInSkillDefinition,
    builtin_skill_files,
)
from onyx.skills.bundle import (
    SHOWN_FILE_MAX_BYTES,
    SKILL_MD_NAME,
    compute_bundle_manifest,
    custom_bundle_contents_from_stored,
    inspect_custom_bundle,
    read_stored_bundle,
    shown_file_text,
    strip_skill_md_frontmatter,
)
from onyx.skills.metadata import with_skill_md_name
from onyx.skills.models import ChatSkill, CustomSkillBundleContents, PluginFileEntry
from onyx.skills.rendering import resolve_skill_dir_placeholder
from onyx.skills.validation import read_stored_bundle_bytes
from onyx.tools.constants import LOAD_SKILL_TOOL_NAME
from onyx.utils.logger import setup_logger

logger = setup_logger()


def read_builtin_skill_instructions(
    definition: BuiltInSkillDefinition, path: str = ""
) -> str:
    source_path = definition.source_dir / path / SKILL_MD_NAME
    if not source_path.is_file():
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR,
            f"Built-in skill '{definition.built_in_skill_id}' has no SKILL.md source.",
        )
    try:
        return strip_skill_md_frontmatter(source_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR,
            f"Failed to read built-in skill '{definition.built_in_skill_id}'.",
        ) from exc


def read_builtin_skill_file(
    definition: BuiltInSkillDefinition, path: str
) -> str | None:
    """The text of one file of a built-in, by its path in the built-in's
    folder. None for a binary or very large file."""
    source = builtin_skill_files(definition.source_dir).get(path)
    if source is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, f"No file '{path}' in the skill.")
    if source.stat().st_size > SHOWN_FILE_MAX_BYTES:
        return None
    return shown_file_text(source.read_bytes())


def read_skill_bundle_blob(
    bundle_file_id: str | None,
    skill_name: str,
    file_store: FileStore | None = None,
) -> bytes:
    if bundle_file_id is None:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR,
            f"Custom skill '{skill_name}' has no bundle.",
        )
    store = file_store or get_default_file_store()
    try:
        bundle_bytes = read_stored_bundle_bytes(bundle_file_id, store)
    except OnyxError:
        raise
    except Exception as exc:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR,
            f"Failed to read bundle for skill '{skill_name}'.",
        ) from exc
    return bundle_bytes


def read_version_bundle(version_id: UUID, stored: StoredVersionContent) -> bytes:
    """Reads the file store only, so the caller can close its database session
    first."""
    return read_skill_bundle_blob(stored.bundle_file_id, stored.name or str(version_id))


def read_version_manifest(
    version_id: UUID, db_session: Session
) -> list[PluginFileEntry]:
    """Opens the bundle only for a version copied from a legacy skill row,
    which stores no manifest."""
    stored = get_stored_version_content(version_id, db_session)
    if stored.file_manifest is not None:
        return stored.file_manifest
    return compute_bundle_manifest(read_version_bundle(version_id, stored))


def read_version_contents(
    version_id: UUID,
    db_session: Session,
    path: str = "",
) -> CustomSkillBundleContents:
    """The SKILL.md instructions and file list of the skill in folder ``path``
    of one plugin version, with paths relative to the folder. Reads the
    database, and opens the bundle only for a version that stores no file list
    or SKILL.md text yet (one copied from a legacy skill row, which has only a
    root skill)."""
    stored = get_stored_version_content(version_id, db_session, path)
    if stored.file_manifest is not None and stored.skill_md is not None:
        prefix = f"{path}/" if path else ""
        return custom_bundle_contents_from_stored(
            stored.skill_md,
            (
                entry.model_copy(update={"path": entry.path.removeprefix(prefix)})
                for entry in stored.file_manifest
                if entry.path.startswith(prefix)
            ),
        )
    if path:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, f"No skill at '{path}'.")
    return inspect_custom_bundle(read_version_bundle(version_id, stored))


def read_versions_skill_md(
    skills: Collection[SkillKey],
    user_id: UUID,
    db_session: Session,
) -> dict[SkillKey, str]:
    if not skills:
        return {}
    skill_md: dict[SkillKey, str] = {}
    for key, stored in get_visible_versions_skill_md(
        skills, user_id, db_session
    ).items():
        if stored.skill_md is not None:
            skill_md[key] = stored.skill_md
            continue
        version_id, path = key
        if path:
            continue
        try:
            skill_md[key], _ = read_stored_bundle(
                read_skill_bundle_blob(stored.bundle_file_id, str(version_id))
            )
        except OnyxError:
            logger.warning(
                "Could not read the bundle of skill version %s",
                version_id,
                exc_info=True,
            )
    return skill_md


def _has_other_files(paths: Iterable[str]) -> bool:
    """Whether a skill folder's paths, relative to it, name a file that only
    load_skill brings into the sandbox."""
    return any(path != SKILL_MD_NAME for path in paths)


def _files_line(skill: ChatSkill) -> str:
    return SKILL_FILES_LINE.format(
        folder=chat_skill_folder(skill.folder), load_tool=LOAD_SKILL_TOOL_NAME
    )


def read_chat_skills_md(
    skills: Collection[ChatSkill],
    user_id: UUID,
    db_session: Session,
    *,
    with_sandbox: bool,
) -> dict[SkillKey, str]:
    """``with_sandbox`` (a chat with the sandbox tools): a custom skill's text
    names its VM folder, and a skill with files besides SKILL.md starts with
    the line that says to load them."""
    custom_keys = {
        (skill.version_id, skill.path)
        for skill in skills
        if skill.built_in_skill_id is None
    }
    skill_md = read_versions_skill_md(custom_keys, user_id, db_session)
    bundle_paths = (
        get_skills_bundle_paths(custom_keys, db_session) if with_sandbox else {}
    )
    for skill in skills:
        definition = BUILT_IN_SKILLS.get(skill.built_in_skill_id or "")
        if definition is None:
            key = (skill.version_id, skill.path)
            if key not in skill_md:
                continue
            text = with_skill_md_name(skill_md[key], skill.name)
            if with_sandbox:
                folder = chat_skill_folder(skill.folder)
                text = resolve_skill_dir_placeholder(text, folder)
                paths = bundle_paths.get(key)
                prefix = f"{skill.path}/" if skill.path else ""
                # A version with no file list may have files: keep the line.
                if paths is None or _has_other_files(
                    path.removeprefix(prefix)
                    for path in paths
                    if path.startswith(prefix)
                ):
                    text = _files_line(skill) + text
            skill_md[key] = text
            continue
        try:
            instructions = read_builtin_skill_instructions(definition, skill.path)
        except OnyxError:
            logger.warning("Could not read built-in skill %s", skill.name)
            continue
        if with_sandbox:
            instructions = resolve_skill_dir_placeholder(
                instructions, chat_skill_folder(skill.folder)
            )
        if _has_other_files(builtin_skill_files(definition.source_dir / skill.path)):
            instructions = _files_line(skill) + instructions
        skill_md[(skill.version_id, skill.path)] = instructions
    return skill_md
