"""Chat authoring of custom skills. The skill authoring tools
(tools/tool_implementations/skills/authoring_tools.py) read and change the
files of the skills that the user may edit, and create skills, through the
save paths of the skill editor (server/features/skill/api.py).

The tools see one tree of skill folders: `<folder>/SKILL.md` and the other
files of each skill. A folder is the skill's name, or its id when two skills
that the user may edit have that name. Only standalone custom skills (one
SKILL.md at the bundle root) that are not synced from GitHub are editable
here; plugins and built-ins are not. Each save adds one version to each
changed skill, and a new skill starts private in the user's "My uploads",
turned on for the user.
"""

import zipfile
import zlib
from typing import Final
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.models import Plugin, User
from onyx.db.plugin import get_stored_version_content
from onyx.db.skill import (
    create_custom_skill__no_commit,
    enable_new_skill__no_commit,
    fetch_chat_editable_skill,
    fetch_chat_editable_skills_named,
    list_chat_editable_skills,
    lock_skills_for_save,
    replace_skill_bundle,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.skills.bundle import (
    SKILL_MD_NAME,
    STORED_ZIP_MAX_BYTES,
    bundle_path,
    compute_bundle_manifest,
    is_ignored_bundle_path,
    open_bundle_zip,
    write_custom_bundle_files,
)
from onyx.skills.content import read_skill_bundle_blob
from onyx.skills.ingest import (
    IngestedBundle,
    delete_bundle_blob,
    ingest_skill_bundle,
)
from onyx.skills.metadata import parse_skill_md_frontmatter, with_skill_md_name
from onyx.skills.models import (
    EditableSkill,
    EditableSkillPage,
    SavedSkill,
    SkillFile,
)
from onyx.skills.naming import name_error

EDITABLE_SKILLS_PER_PAGE: Final = 50
# The current bundles that one tool call holds while it changes several
# skills. One skill of any size always fits.
STAGED_BUNDLES_MAX_BYTES: Final = STORED_ZIP_MAX_BYTES


class SkillAuthoringError(Exception):
    """A change the model can fix; the message is model-facing."""


def skill_url(skill_id: UUID) -> str:
    return f"{WEB_DOMAIN}/app/customize/skills/{skill_id}"


def list_editable_skills(
    user: User, db_session: Session, *, offset: int = 0
) -> EditableSkillPage:
    """One page of the skills that the user may edit: the user's own first,
    then by name."""
    rows, total = list_chat_editable_skills(
        user, db_session, offset=offset, limit=EDITABLE_SKILLS_PER_PAGE
    )
    return EditableSkillPage(
        skills=[
            EditableSkill(
                id=row.id,
                name=row.name,
                folder=row.name
                if row.same_name_count == 1 and _as_uuid(row.name) is None
                else str(row.id),
                description=row.description,
                version_id=row.version_id,
                shared_by=None
                if row.author_user_id == user.id
                else (row.author_email or "your organization"),
            )
            for row in rows
        ],
        total=total,
    )


def _as_uuid(text: str) -> UUID | None:
    try:
        return UUID(text)
    except ValueError:
        return None


def find_editable_skill(folder: str, user: User, db_session: Session) -> Plugin | None:
    """The skill that `folder` names: the editable skill with that id, else
    the one editable skill of that name. A skill's name can look like an id,
    so the id comes first, and the list gives such a skill its id as its
    folder. Raises SkillAuthoringError when several editable skills have the
    name."""
    skill_id = _as_uuid(folder)
    if skill_id is not None:
        plugin = fetch_chat_editable_skill(skill_id, user, db_session)
        if plugin is not None:
            return plugin
    named = fetch_chat_editable_skills_named(folder, user, db_session)
    if len(named) > 1:
        raise SkillAuthoringError(
            f"{len(named)} skills that you can edit are named '{folder}'. Use "
            "the skill's id as its folder: "
            + ", ".join(f"{plugin.id}/" for plugin in named)
        )
    return named[0] if named else None


def split_skill_path(path: str) -> tuple[str, str]:
    """The skill folder and the file path in the skill of a tool path
    `<folder>/<file>`. The file path is empty when the path names only a
    folder."""
    trimmed = path.strip().removeprefix("./").strip("/")
    folder, _, inner = trimmed.partition("/")
    if not folder:
        raise SkillAuthoringError(
            "The path is empty. Name a skill folder, such as my-skill/SKILL.md."
        )
    if inner:
        try:
            inner = bundle_path(inner)
        except OnyxError as error:
            raise SkillAuthoringError(f"Invalid path '{path}': {error.detail}")
    return folder, inner


def skill_files(plugin: Plugin, db_session: Session) -> list[SkillFile]:
    """The files of the skill's current version, SKILL.md first."""
    stored = get_stored_version_content(plugin.current_version_id, db_session)
    if stored.file_manifest is not None:
        files = [
            SkillFile(path=entry.path, size=entry.size)
            for entry in stored.file_manifest
            if not is_ignored_bundle_path(entry.path)
        ]
    else:
        files = [
            SkillFile(path=path, size=size)
            for path, size in _bundle_sizes(_read_bundle(plugin, db_session)).items()
        ]
    return sorted(files, key=lambda file: (file.path != SKILL_MD_NAME, file.path))


def _read_bundle(plugin: Plugin, db_session: Session) -> bytes:
    stored = get_stored_version_content(plugin.current_version_id, db_session)
    return read_skill_bundle_blob(stored.bundle_file_id, plugin.name)


def _bundle_sizes(bundle: bytes) -> dict[str, int]:
    """The size of each file of a bundle, by path."""
    with open_bundle_zip(bundle) as bundle_zip:
        return {
            path: info.file_size
            for info in bundle_zip.infolist()
            if not info.is_dir()
            and not is_ignored_bundle_path(path := bundle_path(info.filename))
        }


def _read_bundle_file(bundle: bytes, path: str) -> bytes | None:
    """One file of a bundle; None when the bundle has no such file."""
    with open_bundle_zip(bundle) as bundle_zip:
        info = next(
            (
                info
                for info in bundle_zip.infolist()
                if not info.is_dir() and bundle_path(info.filename) == path
            ),
            None,
        )
        if info is None:
            return None
        try:
            return bundle_zip.read(info)
        except (zipfile.BadZipFile, zlib.error) as exc:
            raise OnyxError(
                OnyxErrorCode.INTERNAL_ERROR, f"Stored file '{path}' is unreadable."
            ) from exc


def _text(path: str, data: bytes) -> str:
    if b"\x00" in data:
        raise SkillAuthoringError(f"{path} is a binary file; it cannot be read as text")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise SkillAuthoringError(
            f"{path} is not UTF-8 text; it cannot be read as text"
        ) from error


class SkillDraft:
    """The files of one skill while a tool call changes them. Nothing is saved
    until `SkillDrafts.save`. A draft of a new skill has no plugin."""

    def __init__(self, folder: str, plugin: Plugin | None, db_session: Session):
        self.folder = folder
        self.plugin = plugin
        self.base_version_id = plugin.current_version_id if plugin else None
        self.base_bundle: bytes | None = (
            _read_bundle(plugin, db_session) if plugin is not None else None
        )
        self._files: frozenset[str] = (
            frozenset(_bundle_sizes(self.base_bundle))
            if self.base_bundle is not None
            else frozenset()
        )
        self._writes: dict[str, bytes] = {}
        self._deletes: set[str] = set()

    def _label(self, path: str) -> str:
        return f"{self.folder}/{path}"

    def exists(self, path: str) -> bool:
        return path in self._writes or (
            path in self._files and path not in self._deletes
        )

    def read_text(self, path: str) -> str | None:
        """The file's text; None when the skill has no such file."""
        if path in self._writes:
            return _text(self._label(path), self._writes[path])
        if path in self._deletes or path not in self._files:
            return None
        data = _read_bundle_file(self.base_bundle or b"", path)
        if data is None:
            return None
        return _text(self._label(path), data)

    def write_text(self, path: str, text: str) -> None:
        self._deletes.discard(path)
        self._writes[path] = text.encode("utf-8")

    def delete(self, path: str) -> None:
        if path == SKILL_MD_NAME:
            raise SkillAuthoringError(
                f"{self._label(path)} cannot be deleted: a skill needs its "
                "SKILL.md. Delete the whole skill from Customize > Skills."
            )
        if not self.exists(path):
            raise SkillAuthoringError(f"{self._label(path)} does not exist")
        self._writes.pop(path, None)
        if path in self._files:
            self._deletes.add(path)

    @property
    def changed(self) -> bool:
        return bool(self._writes or self._deletes)

    def bundle(self, skill_name: str) -> bytes:
        """The new bundle. SKILL.md takes `skill_name` when its frontmatter
        has no name."""
        writes = dict(self._writes)
        if SKILL_MD_NAME in writes:
            writes[SKILL_MD_NAME] = self._named_skill_md(
                writes[SKILL_MD_NAME], skill_name
            )
        elif self.plugin is None:
            raise SkillAuthoringError(
                f"A new skill needs {self._label(SKILL_MD_NAME)}, with "
                "frontmatter that holds its name and description."
            )
        return write_custom_bundle_files(self.base_bundle, writes, self._deletes)

    def _named_skill_md(self, raw: bytes, skill_name: str) -> bytes:
        try:
            frontmatter, _ = parse_skill_md_frontmatter(raw)
        except OnyxError as error:
            raise SkillAuthoringError(
                f"{self._label(SKILL_MD_NAME)}: {error.detail}"
            ) from error
        if "name" in frontmatter:
            return raw
        return with_skill_md_name(raw.decode("utf-8"), skill_name).encode("utf-8")


class SkillDrafts:
    """The skills that one tool call reads and changes. A folder can name a
    skill by its name or by its id, so each skill has one draft, whichever
    folder named it first."""

    def __init__(self, user: User, db_session: Session):
        self.user = user
        self.db_session = db_session
        self._drafts: list[SkillDraft] = []
        self._by_folder: dict[str, SkillDraft] = {}
        self._by_skill: dict[UUID, SkillDraft] = {}
        self._staged_bytes = 0

    def draft(self, folder: str, *, create: bool) -> SkillDraft:
        """The draft of the skill in `folder`. With `create`, a folder that
        names no skill that the user can edit starts a new skill."""
        if folder in self._by_folder:
            return self._by_folder[folder]
        plugin = find_editable_skill(folder, self.user, self.db_session)
        if plugin is None:
            if not create:
                raise SkillAuthoringError(
                    f"You cannot edit a skill in folder '{folder}/': no skill "
                    "that you can edit has that name or id. List the skills "
                    "you can edit, or create one by writing "
                    f"{folder}/{SKILL_MD_NAME}."
                )
            error = name_error(folder, f"skill name '{folder}'")
            if error is not None:
                raise SkillAuthoringError(error)
            draft = SkillDraft(folder, None, self.db_session)
            self._drafts.append(draft)
        elif plugin.id in self._by_skill:
            draft = self._by_skill[plugin.id]
        else:
            draft = SkillDraft(folder, plugin, self.db_session)
            self._staged_bytes += len(draft.base_bundle or b"")
            if self._by_skill and self._staged_bytes > STAGED_BUNDLES_MAX_BYTES:
                raise SkillAuthoringError(
                    "These skills are too large to change in one call (more "
                    f"than {STAGED_BUNDLES_MAX_BYTES // (1024 * 1024)} MiB "
                    "together). Change fewer skills in each call."
                )
            self._drafts.append(draft)
            self._by_skill[plugin.id] = draft
        self._by_folder[folder] = draft
        return draft

    def save(self) -> list[SavedSkill]:
        """Save every changed draft in one transaction: create each new skill
        and add one version to each changed skill. Nothing is saved when one
        fails. The bundles are stored before any lock is taken; then the
        changed skills are locked in id order, so two saves that change the
        same skills cannot deadlock."""
        file_store = get_default_file_store()
        stored_blobs: list[str] = []
        unused_blobs: list[str] = []
        saved: list[SavedSkill] = []
        changed = [draft for draft in self._drafts if draft.changed]
        try:
            ingested = [self._ingest(draft, stored_blobs) for draft in changed]
            existing = [draft.plugin.id for draft in changed if draft.plugin]
            if existing:
                lock_skills_for_save(existing, self.user, self.db_session)
            for draft, bundle in zip(changed, ingested, strict=True):
                saved.append(self._write(draft, bundle, stored_blobs, unused_blobs))
            self.db_session.commit()
        except Exception:
            self.db_session.rollback()
            for blob in stored_blobs + unused_blobs:
                delete_bundle_blob(file_store, blob)
            raise
        for blob in unused_blobs:
            delete_bundle_blob(file_store, blob)
        return saved

    def _ingest(self, draft: SkillDraft, stored_blobs: list[str]) -> IngestedBundle:
        """Build the draft's bundle and store its blob."""
        file_store = get_default_file_store()
        plugin = draft.plugin
        if plugin is None:
            ingested = ingest_skill_bundle(
                draft.bundle(draft.folder), f"{draft.folder}.zip", file_store
            )
            stored_blobs.append(ingested.bundle_file_id)
            if ingested.canonical_name != draft.folder:
                raise SkillAuthoringError(
                    f"The name '{ingested.canonical_name}' in "
                    f"{draft.folder}/{SKILL_MD_NAME} must be the folder name "
                    f"'{draft.folder}'."
                )
            return ingested
        stored_name = get_stored_version_content(
            plugin.current_version_id, self.db_session
        ).name
        ingested = ingest_skill_bundle(
            draft.bundle(stored_name or plugin.name),
            f"{plugin.name}.zip",
            file_store,
            expected_name=stored_name or plugin.name,
            public_name=plugin.name,
            # write_custom_bundle_files applied the limits that fit the change.
            upload_limits=False,
        )
        stored_blobs.append(ingested.bundle_file_id)
        return ingested

    def _write(
        self,
        draft: SkillDraft,
        ingested: IngestedBundle,
        stored_blobs: list[str],
        unused_blobs: list[str],
    ) -> SavedSkill:
        """Create the draft's skill, or add a version to it."""
        plugin = draft.plugin
        if plugin is None:
            created = create_custom_skill__no_commit(
                ingested, self.user, self.db_session
            )
            enable_new_skill__no_commit(created.id, self.user.id, self.db_session)
            return SavedSkill(
                id=created.id,
                name=created.name,
                folder=draft.folder,
                created=True,
                version_id=created.current_version_id,
            )
        previous = draft.base_bundle
        version = replace_skill_bundle(
            skill=plugin,
            ingested=ingested,
            base_version_id=draft.base_version_id,
            user=self.user,
            skip_if_unchanged=True,
            previous_manifest=(
                None if previous is None else lambda: compute_bundle_manifest(previous)
            ),
            db_session=self.db_session,
        )
        if version is None:
            stored_blobs.remove(ingested.bundle_file_id)
            unused_blobs.append(ingested.bundle_file_id)
        return SavedSkill(
            id=plugin.id,
            name=plugin.name,
            folder=draft.folder,
            created=False,
            version_id=None if version is None else version.id,
        )


def read_skill_text(plugin: Plugin, path: str, db_session: Session) -> str:
    """The text of one file of the skill's current version."""
    if path == SKILL_MD_NAME:
        skill_md = get_stored_version_content(
            plugin.current_version_id, db_session
        ).skill_md
        if skill_md is not None:
            return skill_md
    data = _read_bundle_file(_read_bundle(plugin, db_session), path)
    if data is None or is_ignored_bundle_path(path):
        raise SkillAuthoringError(f"Skill '{plugin.name}' has no file {path}")
    return _text(path, data)
