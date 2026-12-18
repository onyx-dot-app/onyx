"""The files of a skill that a chat sandbox loads."""

import hashlib
from collections.abc import Iterable
from functools import cache
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from onyx.db.models import User
from onyx.db.plugin import is_skill_version
from onyx.db.skill import (
    RuntimeSkill,
    RuntimeSkillFolder,
    list_runtime_skills_for_user,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.server.features.sandbox.image.sandbox_daemon.extract import (
    MAX_FILE_BYTES,
)
from onyx.server.features.sandbox.models import CHAT_SKILLS_PATH, FileSet
from onyx.skills.built_in import (
    BUILT_IN_SKILLS,
    BuiltInSkillDefinition,
    builtin_skill_files,
)
from onyx.skills.bundle import (
    DEFAULT_PER_FILE_MAX_BYTES,
    PLUGIN_BUNDLE_LAYOUT,
    SKILL_BUNDLE_LAYOUT,
    SKILL_MD_NAME,
    open_bundle_zip,
)
from onyx.skills.limits import (
    SKILL_DOWNLOAD_MAX_BYTES,
    SKILL_DOWNLOAD_MAX_FILES,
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
from onyx.skills.naming import skill_folder
from onyx.skills.rendering import (
    CLAUDE_SKILL_DIR_PLACEHOLDER,
    resolve_skill_dir_placeholder,
)
from onyx.skills.validation import load_stored_custom_skill_bundle
from onyx.utils.logger import setup_logger

logger = setup_logger()


class AssembledSkills(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: FileSet
    omissions: tuple[SkillOmission, ...]


def _add_static_builtin(
    files: FileSet,
    folders: Iterable[RuntimeSkillFolder],
    definition: BuiltInSkillDefinition,
) -> None:
    for name, path in builtin_skill_files(definition.source_dir).items():
        sandbox_path = _sandbox_path(name, folders)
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


def _prepare_skill_files(
    files: FileSet, folder: RuntimeSkillFolder, skills_root: str
) -> bool:
    """Set the frontmatter ``name`` of one skill's root ``SKILL.md`` to the
    skill's name, and point ``${CLAUDE_SKILL_DIR}`` in each Markdown file of
    the skill at its sandbox folder. Only the sent copy changes, not the
    stored bundle. A supporting file that is not UTF-8 stays as it is. False
    when a changed file passes the per-file limit."""
    sandbox_folder = skill_folder(folder.name)
    skill_md_path = f"{sandbox_folder}/{SKILL_MD_NAME}"
    placeholder = CLAUDE_SKILL_DIR_PLACEHOLDER.encode()
    for path, content in list(files.items()):
        if path == skill_md_path:
            text = with_skill_md_name(content.decode("utf-8"), folder.name)
        elif (
            path.startswith(f"{sandbox_folder}/")
            and path.endswith(".md")
            and placeholder in content
        ):
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError:
                continue
        else:
            continue
        prepared = resolve_skill_dir_placeholder(
            text, f"{skills_root}/{sandbox_folder}"
        ).encode("utf-8")
        if prepared == content:
            continue
        if len(prepared) > min(DEFAULT_PER_FILE_MAX_BYTES, MAX_FILE_BYTES):
            logger.warning(
                "Skipping skill %s: %s exceeds the file size limit", folder.name, path
            )
            return False
        files[path] = prepared
    return True


def _load_custom_bundle(
    runtime_skill: RuntimeSkill, file_store: FileStore
) -> bytes | None:
    """The bundle of the plugin version the user runs, or None when it is
    invalid, unvalidated or cannot be read.
    ``list_runtime_skills_for_user`` validates each unclassified standalone
    version first, so one still unvalidated here is one whose bundle Onyx
    could not classify."""
    version = runtime_skill.version
    if version is None or version.is_valid is False:
        return None
    standalone = is_skill_version(folder.path for folder in runtime_skill.folders)
    if version.is_valid is None and standalone:
        logger.warning("Skipping unvalidated skill %s", runtime_skill.id)
        return None
    if version.bundle_file_id is None:
        return None
    try:
        return load_stored_custom_skill_bundle(
            version.bundle_file_id,
            file_store,
            SKILL_BUNDLE_LAYOUT if standalone else PLUGIN_BUNDLE_LAYOUT,
        ).content
    except Exception as exc:
        logger.warning("Skipping unreadable valid skill %s: %s", runtime_skill.id, exc)
        return None


def _sandbox_path(path: str, folders: Iterable[RuntimeSkillFolder]) -> str | None:
    for folder in folders:
        if not folder.path:
            return f"{skill_folder(folder.name)}/{path}"
        if path.startswith(f"{folder.path}/"):
            return f"{skill_folder(folder.name)}/{path.removeprefix(f'{folder.path}/')}"
    return None


def _assemble_skills(
    skills: Iterable[RuntimeSkill],
    skills_root: str,
) -> AssembledSkills:
    """Hydrate the skills, in the keep order, as a flat ``{path: bytes}`` map.

    Built-ins are skipped. A custom skill sends the bundle of the plugin
    version the user runs. Each skill goes in the folder of its name
    (``onyx.skills.naming``), which also replaces its SKILL.md frontmatter
    name; a plugin version sends no other file of its bundle.
    A standalone version must already be valid before its FileStore bundle is
    unpacked. Invalid and unvalidated rows are skipped.

    The run-time limit applies to one running total: a skill that does not
    fit is left out, and later ones still load if they fit. A custom skill
    counts its recorded size, or the files sent when they are larger (with
    ``${CLAUDE_SKILL_DIR}`` resolved), so the total also keeps the push within
    the transport cap. The recorded size decides before the bundle is read.
    """
    files: FileSet = {}
    omissions: list[SkillOmission] = []
    used = SkillUsage()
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
        folders = runtime_skill.folders
        skill_files: FileSet = {}
        size = SkillUsage()
        if runtime_skill.built_in_skill_id is not None:
            continue
        if runtime_skill.usage is not None and left_out(
            runtime_skill, runtime_skill.usage
        ):
            continue
        bundle_bytes = _load_custom_bundle(runtime_skill, file_store)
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
            prepared = all(
                _prepare_skill_files(skill_files, folder, skills_root)
                for folder in folders
            )
        except Exception:
            logger.warning(
                "Failed to unpack bundle for skill %s, skipping",
                runtime_skill.id,
                exc_info=True,
            )
            continue
        if not prepared:
            continue
        size = _larger(size, _usage_of(skill_files))
        if left_out(runtime_skill, size):
            continue
        files.update(skill_files)
        used += size

    return AssembledSkills(files=files, omissions=tuple(omissions))


def build_chat_skill_files(
    skill: ChatSkill, user: User, db_session: Session
) -> ChatSkillFiles | None:
    """The skill's files at the version the user runs, each under
    `<folder>/`, with the key of that version, or None when they cannot be
    read. A built-in's key is the hash of its files, which change only with
    a deploy; a custom skill's is its version and path. A custom skill's
    folder comes from the run-time naming that its files are built with, not
    from ``skill``, which may predate a naming change."""
    if skill.built_in_skill_id is not None:
        files, digest = _chat_built_in_skill_files(
            skill.built_in_skill_id, skill.path, skill.name
        )
        return ChatSkillFiles(folder=skill.folder, version=digest, files=dict(files))
    runtime_skill = _runtime_skill(skill, user, db_session)
    if runtime_skill is None:
        return None
    files = _assemble_skills([runtime_skill], CHAT_SKILLS_PATH).files
    if not files:
        return None
    return ChatSkillFiles(
        folder=skill_folder(runtime_skill.folders[0].name),
        version=f"{skill.version_id}:{skill.path}",
        files=files,
    )


def read_custom_skill_files(
    skill: ChatSkill, user: User, db_session: Session, path: str | None = None
) -> dict[str, bytes] | None:
    """A custom skill's files at the version the user runs, as stored, by
    their path in the skill, or only the file at `path`. None when they
    cannot be read. Raises PAYLOAD_TOO_LARGE for a skill over the download
    limits."""
    runtime_skill = _runtime_skill(skill, user, db_session)
    if runtime_skill is None:
        return None
    bundle = _load_custom_bundle(runtime_skill, get_default_file_store())
    if bundle is None:
        return None
    prefix = f"{skill.path}/" if skill.path else ""
    with open_bundle_zip(bundle) as zf:
        infos = [
            info
            for info in zf.infolist()
            if not info.is_dir() and info.filename.startswith(prefix)
        ]
        if (
            len(infos) > SKILL_DOWNLOAD_MAX_FILES
            or sum(info.file_size for info in infos) > SKILL_DOWNLOAD_MAX_BYTES
        ):
            raise OnyxError(
                OnyxErrorCode.PAYLOAD_TOO_LARGE,
                f"Skill '{skill.name}' is too large to download.",
            )
        return {
            info.filename.removeprefix(prefix): zf.read(info)
            for info in infos
            if path is None or info.filename == f"{prefix}{path}"
        }


def _runtime_skill(
    skill: ChatSkill, user: User, db_session: Session
) -> RuntimeSkill | None:
    """The custom skill's runtime row with only its own folder, or None when
    the user no longer runs that version."""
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
    folders = tuple(
        folder for folder in runtime_skill.folders if folder.path == skill.path
    )
    if not folders:
        return None
    return runtime_skill.model_copy(update={"folders": folders})


@cache
def _chat_built_in_skill_files(
    built_in_skill_id: str, path: str, name: str
) -> tuple[tuple[tuple[str, bytes], ...], str]:
    files: FileSet = {}
    folder = RuntimeSkillFolder(path=path, name=name)
    _add_static_builtin(files, (folder,), BUILT_IN_SKILLS[built_in_skill_id])
    _prepare_skill_files(files, folder, CHAT_SKILLS_PATH)
    digest = hashlib.sha256()
    for file_path, data in sorted(files.items()):
        digest.update(f"{file_path}\0{len(data)}\0".encode())
        digest.update(data)
    return tuple(sorted(files.items())), digest.hexdigest()
