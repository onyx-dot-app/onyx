"""The files of a skill that a chat sandbox loads."""

import hashlib
from collections.abc import Iterable
from functools import cache
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.db.skill import (
    RuntimeSkill,
    RuntimeSkillFolder,
    SkillValidityUpdate,
    list_runtime_skills_for_user,
    persist_skill_validity,
)
from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.server.features.build.sandbox.image.sandbox_daemon.extract import (
    MAX_FILE_BYTES,
)
from onyx.server.features.build.sandbox.models import CHAT_SKILLS_PATH, FileSet
from onyx.skills.built_in import (
    BUILT_IN_SKILLS,
    BuiltInSkillDefinition,
    iter_builtin_skill_files,
)
from onyx.skills.bundle import (
    DEFAULT_PER_FILE_MAX_BYTES,
    PLUGIN_BUNDLE_LAYOUT,
    SKILL_BUNDLE_LAYOUT,
    SKILL_MD_NAME,
    TEMPLATE_SUFFIX,
    open_bundle_zip,
)
from onyx.skills.limits import (
    SKILL_RUNTIME_MAX_BYTES,
    SKILL_RUNTIME_MAX_FILES,
)
from onyx.skills.metadata import with_skill_md_name
from onyx.skills.models import (
    ChatSkill,
    ChatSkillFiles,
    SkillOmission,
    SkillUsage,
)
from onyx.skills.rendering import (
    CLAUDE_SKILL_DIR_PLACEHOLDER,
    resolve_skill_dir_placeholder,
)
from onyx.skills.validation import (
    load_stored_custom_skill_bundle,
    validate_stored_custom_skill,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()


class AssembledSkills(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: FileSet
    omissions: tuple[SkillOmission, ...]
    # Plugins whose version lazy validation found invalid.
    found_invalid: frozenset[UUID] = frozenset()


def _add_static_builtin(
    files: FileSet,
    folders: Iterable[RuntimeSkillFolder],
    definition: BuiltInSkillDefinition,
) -> None:
    source_dir = definition.source_dir
    for path in iter_builtin_skill_files(source_dir):
        # Template sources are rendered separately; never ship them raw.
        if path.suffix == TEMPLATE_SUFFIX:
            continue
        sandbox_path = _sandbox_path(path.relative_to(source_dir).as_posix(), folders)
        if sandbox_path is not None:
            files[sandbox_path] = path.read_bytes()


def _larger(first: SkillUsage | None, second: SkillUsage) -> SkillUsage:
    if first is None:
        return second
    return SkillUsage(
        bytes=max(first.bytes, second.bytes), files=max(first.files, second.files)
    )


def _usage_of(files: FileSet) -> SkillUsage:
    return SkillUsage(
        bytes=sum(len(content) for content in files.values()), files=len(files)
    )


def _resolve_skill_dir(files: FileSet, name: str, skills_root: str) -> bool:
    """Point ``${CLAUDE_SKILL_DIR}`` in the root ``SKILL.md`` of one skill's
    files at the skill's sandbox folder. Only the sent copy changes, not the
    stored bundle. False when the resolved file passes the per-file limit."""
    path = f"{name}/{SKILL_MD_NAME}"
    content = files.get(path)
    if content is None or CLAUDE_SKILL_DIR_PLACEHOLDER.encode() not in content:
        return True
    resolved = resolve_skill_dir_placeholder(
        content.decode("utf-8"), f"{skills_root}/{name}"
    ).encode("utf-8")
    if len(resolved) > min(DEFAULT_PER_FILE_MAX_BYTES, MAX_FILE_BYTES):
        logger.warning(
            "Skipping skill %s: resolved instructions exceed the file size limit",
            name,
        )
        return False
    files[path] = resolved
    return True


def _load_custom_bundle(
    runtime_skill: RuntimeSkill,
    file_store: FileStore,
    validity_updates: list[SkillValidityUpdate],
) -> bytes | None:
    """The bundle of the plugin version the user runs, or None when it is
    invalid, fails lazy validation or cannot be read."""
    version = runtime_skill.version
    if version is None or version.is_valid is False:
        return None
    layout = (
        PLUGIN_BUNDLE_LAYOUT if runtime_skill.plugin_skills else SKILL_BUNDLE_LAYOUT
    )
    if version.is_valid is None and not runtime_skill.plugin_skills:
        validation = validate_stored_custom_skill(
            runtime_skill.name, version.bundle_file_id, file_store
        )
        if validation.is_valid is not None:
            validity_updates.append(
                SkillValidityUpdate(
                    skill_id=runtime_skill.id,
                    bundle_file_id=version.bundle_file_id,
                    is_valid=validation.is_valid,
                )
            )
        if validation.normalized_bundle is None:
            logger.warning(
                "Skipping unvalidated skill %s: %s", runtime_skill.id, validation.detail
            )
        return validation.normalized_bundle
    if version.bundle_file_id is None:
        return None
    try:
        return load_stored_custom_skill_bundle(
            version.bundle_file_id, file_store, layout
        ).content
    except Exception as exc:
        logger.warning("Skipping unreadable valid skill %s: %s", runtime_skill.id, exc)
        return None


def _sandbox_path(path: str, folders: Iterable[RuntimeSkillFolder]) -> str | None:
    for folder in folders:
        if not folder.path:
            return f"{folder.name}/{path}"
        if path.startswith(f"{folder.path}/"):
            return f"{folder.name}/{path.removeprefix(f'{folder.path}/')}"
    return None


def _assemble_skills(
    skills: Iterable[RuntimeSkill],
    skills_root: str,
) -> AssembledSkills:
    """Hydrate the skills, in the keep order, as a flat ``{path: bytes}`` map.

    Built-ins are skipped. A custom skill sends the bundle of the plugin
    version the user runs, in a folder named by its plugin name, which also
    replaces the SKILL.md frontmatter name.
    A plugin version sends each skill folder, in a folder named by that
    skill's frontmatter, and no other file of its bundle.
    The version must already be valid or pass lazy validation before its
    FileStore bundle is unpacked. Invalid, indeterminate, and unknown built-in
    rows are skipped.

    The run-time limit applies to one running total: a skill that does not
    fit is left out, and later ones still load if they fit. A custom skill
    counts its recorded size, or the files sent when they are larger (with
    ``${CLAUDE_SKILL_DIR}`` resolved), so the total also keeps the push within
    the transport cap. The recorded size decides before the bundle is read.
    """
    files: FileSet = {}
    omissions: list[SkillOmission] = []
    used = SkillUsage()
    seen_names: set[str] = set()
    validity_updates: list[SkillValidityUpdate] = []
    file_store = get_default_file_store()

    def left_out(runtime_skill: RuntimeSkill, usage: SkillUsage) -> bool:
        total = used + usage
        reason: Literal["bytes", "files"]
        if total.bytes > SKILL_RUNTIME_MAX_BYTES:
            reason = "bytes"
        elif total.files > SKILL_RUNTIME_MAX_FILES:
            reason = "files"
        else:
            return False
        logger.info(
            "Skill %s did not fit the run-time skill limit (%s)",
            runtime_skill.id,
            reason,
        )
        omissions.append(
            SkillOmission(
                plugin_id=runtime_skill.id,
                name=runtime_skill.name,
                bytes=usage.bytes,
                files=usage.files,
                reason=reason,
            )
        )
        return True

    for runtime_skill in skills:
        folders = runtime_skill.plugin_skills or (
            RuntimeSkillFolder(path="", name=runtime_skill.name),
        )
        names = {folder.name for folder in folders}
        if not names.isdisjoint(seen_names):
            logger.warning(
                "Skipping skill %s: another skill has one of the names %s",
                runtime_skill.id,
                sorted(names),
            )
            continue
        skill_files: FileSet = {}
        size = SkillUsage()
        if runtime_skill.built_in_skill_id is not None:
            # Built-ins load through _chat_built_in_skill_files.
            continue
        if runtime_skill.usage is not None and left_out(
            runtime_skill, runtime_skill.usage
        ):
            continue
        bundle_bytes = _load_custom_bundle(runtime_skill, file_store, validity_updates)
        if bundle_bytes is None:
            continue
        try:
            with open_bundle_zip(bundle_bytes) as zf:
                infos = [
                    (info, sandbox_path)
                    for info in zf.infolist()
                    if not info.is_dir()
                    and (sandbox_path := _sandbox_path(info.filename, folders))
                    is not None
                ]
                # The zip directory bounds memory before the files are read.
                size = _larger(
                    runtime_skill.usage,
                    SkillUsage(
                        bytes=sum(info.file_size for info, _ in infos),
                        files=len(infos),
                    ),
                )
                if left_out(runtime_skill, size):
                    continue
                skill_files = {
                    sandbox_path: zf.read(info) for info, sandbox_path in infos
                }
            if not runtime_skill.plugin_skills:
                skill_md_path = f"{runtime_skill.name}/{SKILL_MD_NAME}"
                skill_files[skill_md_path] = with_skill_md_name(
                    skill_files[skill_md_path].decode("utf-8"), runtime_skill.name
                ).encode("utf-8")
        except Exception:
            logger.warning(
                "Failed to unpack bundle for skill %s, skipping",
                runtime_skill.id,
                exc_info=True,
            )
            continue
        if not all(
            _resolve_skill_dir(skill_files, name, skills_root) for name in names
        ):
            continue
        size = _larger(size, _usage_of(skill_files))
        if left_out(runtime_skill, size):
            continue
        files.update(skill_files)
        seen_names |= names
        used += size

    try:
        persist_skill_validity(validity_updates)
    except Exception:
        logger.exception("Failed to persist skill validity classifications")
    return AssembledSkills(
        files=files,
        omissions=tuple(omissions),
        found_invalid=frozenset(
            update.skill_id for update in validity_updates if update.is_valid is False
        ),
    )


def build_chat_skill_files(
    skill: ChatSkill, user: User, db_session: Session
) -> ChatSkillFiles | None:
    """The skill's files at the version the user runs, each under
    `<name>/`, with the key of that version, or None when they cannot be
    read. A built-in's key is the hash of its files, which change only with
    a deploy; a custom skill's is its version and folder."""
    if skill.built_in_skill_id is not None:
        files, digest = _chat_built_in_skill_files(
            skill.built_in_skill_id, skill.path, skill.name
        )
        return ChatSkillFiles(version=digest, files=dict(files))
    runtime_skill = next(
        (
            runtime_skill
            for runtime_skill in list_runtime_skills_for_user(
                db_session=db_session, user=user
            )
            if runtime_skill.version is not None
            and runtime_skill.version.id == skill.version_id
        ),
        None,
    )
    if runtime_skill is None:
        return None
    if runtime_skill.plugin_skills:
        runtime_skill = runtime_skill.model_copy(
            update={
                "plugin_skills": tuple(
                    folder
                    for folder in runtime_skill.plugin_skills
                    if folder.path == skill.path
                )
            }
        )
        if not runtime_skill.plugin_skills:
            return None
    files = _assemble_skills([runtime_skill], CHAT_SKILLS_PATH).files
    if not files:
        return None
    return ChatSkillFiles(version=f"{skill.version_id}:{skill.path}", files=files)


@cache
def _chat_built_in_skill_files(
    built_in_skill_id: str, path: str, name: str
) -> tuple[tuple[tuple[str, bytes], ...], str]:
    files: FileSet = {}
    _add_static_builtin(
        files,
        (RuntimeSkillFolder(path=path, name=name),),
        BUILT_IN_SKILLS[built_in_skill_id],
    )
    digest = hashlib.sha256()
    for file_path, data in sorted(files.items()):
        digest.update(f"{file_path}\0{len(data)}\0".encode())
        digest.update(data)
    return tuple(sorted(files.items())), digest.hexdigest()
