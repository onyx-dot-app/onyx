"""The Library: each user's My Library drive of folders (LibraryFolder) and
files (ChatArtifact), its trash, and who may open what.

Ownership: a drive's root has `owner_user_id`, and its id is
`library_root_id(owner)`, so every folder and placed file names its owner in
`root_id`. A file that old code inserted has no folder yet; its `user_id`
owns it until `adopt_unplaced_files` places it.

Locks, in this order: the drive root, folders, files, versions. Structural
changes (move, trash, restore, purge collection) lock the root FOR UPDATE.
A new file or folder locks its folder FOR UPDATE and checks that it is not
trashed. No lock is held across a file store call, except in
`delete_chat_artifact`, which handles one file at a time.

This module must not import db/chat.py; chat.py calls the shared helpers
here."""

import hashlib
import posixpath
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import (
    ColumnElement,
    Row,
    and_,
    any_,
    case,
    delete,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased
from sqlalchemy.sql.dml import Update
from sqlalchemy.sql.selectable import LateralFromClause, Select

from onyx.configs.constants import FileOrigin
from onyx.db.access import user_can_read_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import ChatArtifactIndexStatus, LibraryItemKind
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatSession,
    FileRecord,
    LibraryCheckout,
    LibraryFolder,
    User,
)
from onyx.file_store.constants import ARTIFACT_TEXT_FILE_PREFIX
from onyx.file_store.file_store import (
    FILE_SIZE_MISSING_SENTINEL,
    get_default_file_store,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

LIBRARY_ROOT_NAME = "My Library"
# Folders below the root, so a path stays short enough to show and move.
LIBRARY_FOLDER_MAX_DEPTH = 20
LIBRARY_NAME_MAX_CHARS = 255
# Trashed items older than this are purged by the daily beat.
LIBRARY_TRASH_DAYS = 30
# Files placed by one adopt run, so a tick stays short.
ADOPT_BATCH_SIZE = 500

# A change to a file's newest version, name or searchability: the indexing
# beat writes its document again.
INDEX_PENDING = {"index_status": ChatArtifactIndexStatus.PENDING, "index_attempts": 0}
_INDEX_REMOVED = {"index_status": ChatArtifactIndexStatus.REMOVED, "index_attempts": 0}


class LibraryError(Exception):
    """A Library operation that cannot run; its message is for the user."""


class LibraryNotFound(LibraryError):
    """The item does not exist or the user does not own it."""


class LibraryNameTaken(LibraryError):
    """A live sibling already has the name, ignoring case."""


class LibraryInvalidOperation(LibraryError):
    """The operation does not apply to the item, for example a move into its
    own subtree or a change to a trashed item."""


class LibraryItemRef(BaseModel):
    """One file or folder that a trash, restore or purge acts on."""

    model_config = ConfigDict(frozen=True)

    kind: LibraryItemKind
    id: UUID


# --- Roots and ownership -------------------------------------------------


def library_root_id(user_id: UUID) -> UUID:
    """The id of the user's My Library root. The migration
    (ac494296dcae_add_library) makes it the same way, in SQL."""
    return UUID(
        hashlib.md5(
            f"library_root:{user_id}".encode(), usedforsecurity=False
        ).hexdigest()
    )


def get_or_create_library_root(db_session: Session, user_id: UUID) -> LibraryFolder:
    """The user's My Library root, which this makes on first use. Flushes,
    does not commit."""
    root_id = library_root_id(user_id)
    db_session.execute(
        postgresql.insert(LibraryFolder)
        .values(
            id=root_id,
            root_id=root_id,
            parent_id=None,
            ancestor_ids=[],
            owner_user_id=user_id,
            name=LIBRARY_ROOT_NAME,
            created_by_user_id=user_id,
        )
        .on_conflict_do_nothing(index_elements=[LibraryFolder.id])
    )
    return db_session.get_one(LibraryFolder, root_id)


def get_library_root(db_session: Session, user_id: UUID) -> LibraryFolder:
    """The user's My Library root for a read: the row, or, before the first
    write makes it, an unsaved root with the same id, so reads never write."""
    root_id = library_root_id(user_id)
    root = db_session.get(LibraryFolder, root_id)
    if root is not None:
        return root
    now = datetime.now(timezone.utc)
    return LibraryFolder(
        id=root_id,
        root_id=root_id,
        parent_id=None,
        ancestor_ids=[],
        owner_user_id=user_id,
        name=LIBRARY_ROOT_NAME,
        searchable=True,
        created_at=now,
        updated_at=now,
    )


def _lock_root(db_session: Session, user_id: UUID) -> LibraryFolder:
    """Make the user's root when needed, then lock it FOR UPDATE: the first
    lock of every structural change."""
    root = get_or_create_library_root(db_session, user_id)
    db_session.execute(
        select(LibraryFolder.id).where(LibraryFolder.id == root.id).with_for_update()
    )
    db_session.refresh(root)
    return root


def owns_library_item(user_id: UUID, item: ChatArtifact | LibraryFolder) -> bool:
    """Whether the user owns the file or folder: it is in their drive, or it
    is an unplaced file they created."""
    if item.root_id is not None:
        return item.root_id == library_root_id(user_id)
    return isinstance(item, ChatArtifact) and item.user_id == user_id


def can_read_version(
    db_session: Session,
    user: User,
    file: ChatArtifact,
    version: ChatArtifactVersion,
) -> bool:
    """Whether the user may open the version: they own the file, or the file
    is not trashed and the version was written by a chat that they can read
    (a shared chat's readers keep the versions it wrote)."""
    if owns_library_item(user.id, file):
        return True
    return (
        file.trashed_at is None
        and version.chat_session_id is not None
        and user_can_read_chat_session(db_session, version.chat_session_id, user.id)
    )


def get_library_file(db_session: Session, file_id: UUID) -> ChatArtifact | None:
    """The file, whoever owns it; the caller checks access."""
    return db_session.get(ChatArtifact, file_id)


def get_library_version(
    db_session: Session, file_id: UUID, version: int
) -> ChatArtifactVersion | None:
    return db_session.get(ChatArtifactVersion, (file_id, version))


def get_owned_library_folder(
    db_session: Session, user_id: UUID, folder_id: UUID
) -> LibraryFolder:
    if folder_id == library_root_id(user_id):
        return get_library_root(db_session, user_id)
    folder = db_session.get(LibraryFolder, folder_id)
    if folder is None or not owns_library_item(user_id, folder):
        raise LibraryNotFound("Folder not found")
    return folder


def get_owned_library_file(
    db_session: Session, user_id: UUID, file_id: UUID
) -> ChatArtifact:
    """A placed file of the user's drive."""
    file = db_session.get(ChatArtifact, file_id)
    if file is None or file.root_id is None or not owns_library_item(user_id, file):
        raise LibraryNotFound("File not found")
    return file


# --- Names -----------------------------------------------------------------


def _split_name(name: str, kind: LibraryItemKind) -> tuple[str, str]:
    """The stem and the extension that a " (n)" suffix goes between."""
    if kind == LibraryItemKind.FOLDER:
        return name, ""
    stem, extension = posixpath.splitext(name)
    return (stem, extension) if stem else (name, "")


def check_library_name(name: str) -> str:
    """The name, stripped, or LibraryInvalidOperation when no file or folder
    may have it."""
    name = name.strip()
    if not name or name in (".", ".."):
        raise LibraryInvalidOperation("A name cannot be empty")
    if len(name) > LIBRARY_NAME_MAX_CHARS:
        raise LibraryInvalidOperation(
            f"A name can have at most {LIBRARY_NAME_MAX_CHARS} characters"
        )
    if "/" in name or "\x00" in name:
        raise LibraryInvalidOperation("A name cannot contain '/'")
    return name


def _require_kept_extension(current: str | None, name: str) -> None:
    """A renamed file keeps its type: `name` has the extension of `current`
    (the text after the last dot, in any case), after a non-empty stem."""
    if current is None:
        return
    _, dot, extension = current.rpartition(".")
    stem, new_dot, new_extension = name.rpartition(".")
    if (dot, extension.lower()) != (new_dot, new_extension.lower()):
        raise LibraryInvalidOperation(
            f"The file's content is {current}, so its name "
            + (
                f"must end in '.{extension.lower()}'"
                if dot
                else "must have no extension"
            )
        )
    if new_dot and not stem:
        raise LibraryInvalidOperation(f"'{name}' has no name before its extension")


def _live_sibling_names(
    db_session: Session,
    folder_id: UUID,
    kind: LibraryItemKind,
    *,
    exclude_id: UUID | None = None,
) -> set[str]:
    if kind == LibraryItemKind.FILE:
        names = select(func.lower(ChatArtifact.name)).where(
            ChatArtifact.folder_id == folder_id,
            ChatArtifact.trashed_at.is_(None),
            ChatArtifact.id != exclude_id if exclude_id else true(),
        )
    else:
        names = select(func.lower(LibraryFolder.name)).where(
            LibraryFolder.parent_id == folder_id,
            LibraryFolder.trashed_at.is_(None),
            LibraryFolder.id != exclude_id if exclude_id else true(),
        )
    return {name for name in db_session.scalars(names) if name is not None}


def free_library_name(
    db_session: Session,
    folder_id: UUID,
    name: str,
    kind: LibraryItemKind,
    *,
    exclude_id: UUID | None = None,
) -> str:
    """`name`, or the first "stem (n).ext" from n = 2 that no live sibling of
    the same kind has, ignoring case. The caller holds the folder's lock, so
    the name stays free until it commits."""
    return _free_name(
        _live_sibling_names(db_session, folder_id, kind, exclude_id=exclude_id),
        name,
        kind,
    )


def _free_name(taken: set[str], name: str, kind: LibraryItemKind) -> str:
    """`name`, or the first "stem (n).ext" from n = 2 that is not in `taken`
    (lowercase names)."""
    if name.lower() not in taken:
        return name
    stem, extension = _split_name(name, kind)
    suffix = 2
    while True:
        candidate = f"{stem} ({suffix}){extension}"
        if candidate.lower() not in taken:
            return candidate
        suffix += 1


def _require_free_name(
    db_session: Session,
    folder_id: UUID,
    name: str,
    kind: LibraryItemKind,
    *,
    exclude_id: UUID | None = None,
) -> None:
    if name.lower() in _live_sibling_names(
        db_session, folder_id, kind, exclude_id=exclude_id
    ):
        raise LibraryNameTaken(f"'{name}' already exists in this folder")


def require_free_file_name(db_session: Session, file_id: UUID, name: str) -> str:
    """`name`, checked (`check_library_name`, `_require_kept_extension`),
    when no other live file of the file's folder has it; else
    LibraryNameTaken. A rename that races this one still hits the unique
    index, which `rename_library_file__no_commit` and `save_chat_artifact`
    turn into LibraryNameTaken too."""
    name = check_library_name(name)
    file = db_session.execute(
        select(ChatArtifact.folder_id, ChatArtifact.name).where(
            ChatArtifact.id == file_id
        )
    ).one_or_none()
    if file is None:
        return name
    _require_kept_extension(file.name, name)
    if file.folder_id is not None:
        _require_free_name(
            db_session, file.folder_id, name, LibraryItemKind.FILE, exclude_id=file_id
        )
    return name


# --- Placement of new files -------------------------------------------------


class LibraryPlacement(BaseModel):
    """Where a new file goes: its folder, the folder's root, and a name that
    is free there while the folder lock lasts."""

    folder_id: UUID
    root_id: UUID
    name: str


def lock_folder_for_new_file(
    db_session: Session, owner_user_id: UUID, folder_id: UUID | None, name: str
) -> LibraryPlacement:
    """Lock the folder that a new file of `owner_user_id` goes in (`folder_id`,
    by default the owner's root) and pick a free name for it there. Raises
    LibraryNotFound for a folder of another drive, and
    LibraryInvalidOperation for a trashed folder."""
    if folder_id is None:
        folder_id = get_or_create_library_root(db_session, owner_user_id).id
    folder = db_session.execute(
        select(LibraryFolder).where(LibraryFolder.id == folder_id).with_for_update()
    ).scalar_one_or_none()
    if folder is None or not owns_library_item(owner_user_id, folder):
        raise LibraryNotFound("Folder not found")
    db_session.refresh(folder)
    if folder.trashed_at is not None:
        raise LibraryInvalidOperation(f"The folder '{folder.name}' is in the Trash")
    return LibraryPlacement(
        folder_id=folder.id,
        root_id=folder.root_id,
        name=free_library_name(db_session, folder.id, name, LibraryItemKind.FILE),
    )


# --- Versions and their files ----------------------------------------------


def newest_available_version(
    version: int | None = None,
    *,
    file_id: str | None = None,
    written_by_chat: UUID | None = None,
    alias: str = "newest",
) -> LateralFromClause:
    """The newest version of the ChatArtifact row in the enclosing query
    whose object is not missing and whose record is a published file, or
    the version `version` or `file_id` when it is one, only of the versions
    that the chat `written_by_chat` wrote when set, with its file record,
    as a LATERAL subquery named `alias` (one row, or none). Its `name` is
    the file's effective name: its own name, else (an unplaced row of old
    code) the version's file name."""
    return (
        select(
            ChatArtifactVersion.version,
            ChatArtifactVersion.file_id,
            ChatArtifactVersion.title,
            ChatArtifactVersion.thumbnail_file_id,
            ChatArtifactVersion.chat_session_id.label("version_chat_session_id"),
            func.coalesce(
                ChatArtifact.name, FileRecord.display_name, ChatArtifactVersion.file_id
            ).label("name"),
            FileRecord.file_type,
            FileRecord.file_size,
        )
        .join(FileRecord, FileRecord.file_id == ChatArtifactVersion.file_id)
        .where(
            ChatArtifactVersion.artifact_id == ChatArtifact.id,
            FileRecord.file_origin == FileOrigin.CHAT_ARTIFACT,
            FileRecord.file_size.is_distinct_from(FILE_SIZE_MISSING_SENTINEL),
            true() if version is None else ChatArtifactVersion.version == version,
            true() if file_id is None else ChatArtifactVersion.file_id == file_id,
            true()
            if written_by_chat is None
            else ChatArtifactVersion.chat_session_id == written_by_chat,
        )
        .order_by(ChatArtifactVersion.version.desc())
        .limit(1)
        .lateral(alias)
    )


def get_library_version_of_file(
    db_session: Session, file_id: str
) -> tuple[ChatArtifact, ChatArtifactVersion] | None:
    """The Library file and version whose file or thumbnail is the stored
    file `file_id`, or None."""
    row = db_session.execute(
        select(ChatArtifact, ChatArtifactVersion)
        .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
        .where(
            or_(
                ChatArtifactVersion.file_id == file_id,
                ChatArtifactVersion.thumbnail_file_id == file_id,
            )
        )
    ).first()
    return None if row is None else (row[0], row[1])


def lock_chat_artifact_version_files(
    db_session: Session, *conditions: ColumnElement[bool]
) -> list[tuple[str, str | None, str | None]]:
    """(file_id, thumbnail_file_id, preview_file_id) of the artifact versions
    that match `conditions` (on ChatArtifactVersion and ChatArtifact), in
    version order. The version rows stay locked until the transaction ends.
    A delete reads a version's files with this in the transaction that
    removes the version, so a concurrent link_chat_file_preview waits, then
    finds no version and deletes its own copy."""
    return list(
        db_session.execute(
            select(
                ChatArtifactVersion.file_id,
                ChatArtifactVersion.thumbnail_file_id,
                ChatArtifactVersion.preview_file_id,
            )
            .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
            .where(*conditions)
            .order_by(ChatArtifactVersion.artifact_id, ChatArtifactVersion.version)
            .with_for_update(of=ChatArtifactVersion)
        ).tuples()
    )


def delete_chat_artifact_files(file_ids: Sequence[str]) -> None:
    """Delete the published files `file_ids` (ChatArtifactVersion.file_id),
    each with its version's thumbnail and preview PDF and its cached text,
    the file last: its delete cascades to its version, which links the
    others. The file's delete runs in the transaction that locked its version
    and found no linked file left (lock_chat_artifact_version_files), so a
    preview that an open links meanwhile is deleted too, or never linked. A
    failed delete keeps the file and version, so a later purge retries them
    all. Raises the first failure after it tries every file.

    This is the cleanup of one version. The search index holds one document
    for each file, not each version, so the callers that remove file rows
    delete them from the index after their commit
    (indexing/chat_artifact_index.py:delete_chat_artifacts_from_index)."""
    file_store = get_default_file_store()
    failures: list[Exception] = []
    for file_id in file_ids:
        try:
            tried: set[str] = set()
            while True:
                with get_session_with_current_tenant() as db_session:
                    linked = [
                        linked_file_id
                        for _, *linked_file_ids in lock_chat_artifact_version_files(
                            db_session, ChatArtifactVersion.file_id == file_id
                        )
                        for linked_file_id in linked_file_ids
                        if linked_file_id is not None
                    ]
                    kept = tried.intersection(linked)
                    if kept:
                        raise RuntimeError(
                            f"The file store kept the linked files {sorted(kept)}"
                        )
                    if not linked:
                        file_store.delete_file(
                            file_id=f"{ARTIFACT_TEXT_FILE_PREFIX}{file_id}",
                            error_on_missing=False,
                        )
                        file_store.delete_file(
                            file_id=file_id,
                            error_on_missing=False,
                            db_session=db_session,
                        )
                        break
                # Their deletes clear the version's links, so they run after
                # the lock ends.
                for linked_file_id in linked:
                    tried.add(linked_file_id)
                    file_store.delete_file(
                        file_id=linked_file_id, error_on_missing=False
                    )
        except Exception as e:
            logger.warning(
                "Could not delete published file %s or its thumbnail or preview",
                file_id,
                exc_info=True,
            )
            failures.append(e)
    if failures:
        raise failures[0]


def delete_versionless_artifacts(
    db_session: Session, *where: ColumnElement[bool]
) -> list[UUID]:
    """Delete the files matching `where` that have no version, and return
    their ids. The lock waits for a concurrent publish of a file to commit,
    and the delete's new snapshot then sees its version."""
    versionless = ~(
        select(ChatArtifactVersion.artifact_id)
        .where(ChatArtifactVersion.artifact_id == ChatArtifact.id)
        .exists()
    )
    db_session.execute(
        select(ChatArtifact.id)
        .where(*where, versionless)
        .order_by(ChatArtifact.id)
        .with_for_update()
    )
    return list(
        db_session.scalars(
            delete(ChatArtifact).where(*where, versionless).returning(ChatArtifact.id)
        )
    )


def delete_chat_artifact(artifact_id: UUID, *, only_if_trashed: bool = False) -> int:
    """Hard-delete the file `artifact_id`: each version's thumbnail, preview
    and file, oldest first (delete_chat_artifact_files), then the row, and
    return the number of versions deleted (0 when the file is gone, or, with
    `only_if_trashed`, no longer trashed, so a concurrent restore wins). It
    holds the row lock throughout, so a concurrent publish of the file waits.
    Raises the first failed file delete and stops there, so the newest
    version stays with the file and a later publish never reuses a deleted
    version's number. The caller checks the user's access and deletes the
    file from the search index after this returns.

    This whole-file purge is the only delete of a version: no other code
    deletes one, so a version number always names one text
    (db/chat.py:save_chat_artifact)."""
    with get_session_with_current_tenant() as db_session:
        if (
            db_session.scalar(
                select(ChatArtifact.id)
                .where(
                    ChatArtifact.id == artifact_id,
                    ChatArtifact.trashed_at.is_not(None) if only_if_trashed else true(),
                )
                .with_for_update()
            )
            is None
        ):
            return 0
        versions = db_session.scalars(
            select(ChatArtifactVersion.file_id)
            .where(ChatArtifactVersion.artifact_id == artifact_id)
            .order_by(ChatArtifactVersion.version)
        ).all()
        for version_file_id in versions:
            delete_chat_artifact_files([version_file_id])
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == artifact_id))
        db_session.commit()
    return len(versions)


# --- Heads and checkouts (the agent write path) ------------------------------


class LibraryVersionRef(BaseModel):
    """One available version of a file: its number, stored file and hash
    (None until computed), and the chat that wrote it."""

    model_config = ConfigDict(frozen=True)

    version: int
    file_id: str
    content_sha256: str | None
    chat_session_id: UUID | None


class LibraryHead(LibraryVersionRef):
    """A file's newest available version, and whether the file is trashed."""

    trashed: bool


def get_library_head(db_session: Session, file_id: UUID) -> LibraryHead | None:
    """The newest available version of the file (`newest_available_version`,
    the version a compare-and-swap save checks), or None without one."""
    newest = newest_available_version()
    row = db_session.execute(
        select(
            newest.c.version,
            newest.c.file_id,
            ChatArtifactVersion.content_sha256,
            newest.c.version_chat_session_id,
            ChatArtifact.trashed_at.is_not(None).label("trashed"),
        )
        .select_from(ChatArtifact)
        .join(newest, true())
        .join(
            ChatArtifactVersion,
            and_(
                ChatArtifactVersion.artifact_id == ChatArtifact.id,
                ChatArtifactVersion.version == newest.c.version,
            ),
        )
        .where(ChatArtifact.id == file_id)
    ).one_or_none()
    if row is None:
        return None
    return LibraryHead(
        version=row.version,
        file_id=row.file_id,
        content_sha256=row.content_sha256,
        chat_session_id=row.version_chat_session_id,
        trashed=row.trashed,
    )


def get_library_version_ref(
    db_session: Session, file_id: UUID, version: int
) -> LibraryVersionRef | None:
    """The version `version` of the file when it is available, else None."""
    newest = newest_available_version(version)
    row = db_session.execute(
        select(
            newest.c.version,
            newest.c.file_id,
            ChatArtifactVersion.content_sha256,
            newest.c.version_chat_session_id,
        )
        .select_from(ChatArtifact)
        .join(newest, true())
        .join(
            ChatArtifactVersion,
            and_(
                ChatArtifactVersion.artifact_id == ChatArtifact.id,
                ChatArtifactVersion.version == newest.c.version,
            ),
        )
        .where(ChatArtifact.id == file_id)
    ).one_or_none()
    if row is None:
        return None
    return LibraryVersionRef(
        version=row.version,
        file_id=row.file_id,
        content_sha256=row.content_sha256,
        chat_session_id=row.version_chat_session_id,
    )


def set_library_version_sha256(file_id: str, content_sha256: str) -> None:
    """Store the hash of a version that has none (rows from before the
    Library). Commits."""
    with get_session_with_current_tenant() as db_session:
        db_session.execute(
            update(ChatArtifactVersion)
            .where(
                ChatArtifactVersion.file_id == file_id,
                ChatArtifactVersion.content_sha256.is_(None),
            )
            .values(content_sha256=content_sha256)
        )
        db_session.commit()


def library_version_writers(
    db_session: Session, file_id: UUID, after: int, upto: int
) -> list[tuple[int, UUID | None, str | None]]:
    """The versions after `after` up to `upto` of the file, each with the
    chat that wrote it and that chat's title ("" for a chat without a
    title; the chat and title are None when no chat is recorded), in
    version order."""
    return [
        (row.version, row.chat_session_id, row.title)
        for row in db_session.execute(
            select(
                ChatArtifactVersion.version,
                ChatSession.id.label("chat_session_id"),
                case(
                    (ChatSession.id.is_(None), None),
                    else_=func.coalesce(ChatSession.description, ""),
                ).label("title"),
            )
            .outerjoin(
                ChatSession, ChatSession.id == ChatArtifactVersion.chat_session_id
            )
            .where(
                ChatArtifactVersion.artifact_id == file_id,
                ChatArtifactVersion.version > after,
                ChatArtifactVersion.version <= upto,
            )
            .order_by(ChatArtifactVersion.version)
        )
    ]


def get_library_folder_name(db_session: Session, folder_id: UUID) -> str | None:
    return db_session.scalar(
        select(LibraryFolder.name).where(LibraryFolder.id == folder_id)
    )


def get_chat_file_at_path(
    db_session: Session, chat_session_id: UUID, vm_path: str
) -> UUID | None:
    """The live file that the chat published at the VM path, if any."""
    return db_session.scalar(
        select(ChatArtifact.id).where(
            ChatArtifact.chat_session_id == chat_session_id,
            ChatArtifact.path == vm_path,
            ChatArtifact.trashed_at.is_(None),
        )
    )


def newest_version_written_by_chat(
    db_session: Session, file_id: UUID, chat_session_id: UUID
) -> int | None:
    newest = newest_available_version(written_by_chat=chat_session_id)
    return db_session.scalar(
        select(newest.c.version)
        .select_from(ChatArtifact)
        .join(newest, true())
        .where(ChatArtifact.id == file_id)
    )


def get_library_checkouts(
    db_session: Session, chat_session_id: UUID
) -> list[LibraryCheckout]:
    """The chat's checkouts whose file is live."""
    return list(
        db_session.scalars(
            select(LibraryCheckout)
            .join(ChatArtifact, ChatArtifact.id == LibraryCheckout.file_id)
            .where(
                LibraryCheckout.chat_session_id == chat_session_id,
                ChatArtifact.trashed_at.is_(None),
            )
        )
    )


def upsert_library_checkout(
    chat_session_id: UUID, vm_path: str, file_id: UUID, base_version: int
) -> None:
    """Record that the chat's copy at `vm_path` is `file_id` at
    `base_version`. Commits."""
    with get_session_with_current_tenant() as db_session:
        inserted = postgresql.insert(LibraryCheckout).values(
            chat_session_id=chat_session_id,
            vm_path=vm_path,
            file_id=file_id,
            base_version=base_version,
        )
        db_session.execute(
            inserted.on_conflict_do_update(
                index_elements=[
                    LibraryCheckout.chat_session_id,
                    LibraryCheckout.vm_path,
                ],
                set_={
                    "file_id": inserted.excluded.file_id,
                    "base_version": inserted.excluded.base_version,
                },
            )
        )
        db_session.commit()


# --- Adopt --------------------------------------------------------------------


class AdoptResult(BaseModel):
    """What an adopt run did: the rows it deleted, which leave the search
    index, and the orphans that the caller purges with their files."""

    deleted_ids: list[UUID]
    orphan_ids: list[UUID]
    placed: int


def adopt_unplaced_files(db_session: Session) -> AdoptResult:
    """Place the files that old code inserted without a folder in their
    creator's My Library root, under a free name, at most ADOPT_BATCH_SIZE a
    run. A file whose chat is deleted goes there already in the Trash, as
    the migration (ac494296dcae_add_library) places such files: old code
    hid it, so it does not come back as a live file. Deletes every
    versionless row, placed or not: an interrupted delete leaves one, and so
    does an old-code hard chat delete during a rolling deploy, which deletes
    the chat's versions but not a file that new code placed. Returns the
    unplaced rows without a creator (orphans of an old-code user delete),
    which the caller purges. Commits once per drive."""
    deleted_ids = delete_versionless_artifacts(db_session)
    db_session.commit()
    orphan_ids = list(
        db_session.scalars(
            select(ChatArtifact.id).where(
                ChatArtifact.folder_id.is_(None), ChatArtifact.user_id.is_(None)
            )
        )
    )
    owners = list(
        db_session.scalars(
            select(ChatArtifact.user_id)
            .where(ChatArtifact.folder_id.is_(None), ChatArtifact.user_id.is_not(None))
            .group_by(ChatArtifact.user_id)
            .order_by(func.min(ChatArtifact.created_at))
            .limit(ADOPT_BATCH_SIZE)
        )
    )
    placed = 0
    for owner_id in owners:
        if owner_id is None or placed >= ADOPT_BATCH_SIZE:
            continue
        root = _lock_root(db_session, owner_id)
        newest = newest_available_version()
        newest_any = (
            select(ChatArtifactVersion.file_id)
            .where(ChatArtifactVersion.artifact_id == ChatArtifact.id)
            .order_by(ChatArtifactVersion.version.desc())
            .limit(1)
            .scalar_subquery()
        )
        rows = db_session.execute(
            select(
                ChatArtifact.id,
                func.coalesce(ChatArtifact.name, newest.c.name, newest_any).label(
                    "name"
                ),
                func.coalesce(ChatSession.deleted, False).label("chat_deleted"),
            )
            .select_from(ChatArtifact)
            .outerjoin(newest, true())
            .outerjoin(ChatSession, ChatSession.id == ChatArtifact.chat_session_id)
            .where(ChatArtifact.folder_id.is_(None), ChatArtifact.user_id == owner_id)
            .order_by(ChatArtifact.created_at, ChatArtifact.id)
            .limit(ADOPT_BATCH_SIZE - placed)
            .with_for_update(of=ChatArtifact, skip_locked=True)
        ).all()
        taken = _live_sibling_names(db_session, root.id, LibraryItemKind.FILE)
        now = datetime.now(timezone.utc)
        for row in rows:
            name = row.name or str(row.id)
            if row.chat_deleted:
                values = {
                    "name": name,
                    "trashed_at": now,
                    "trash_root_id": row.id,
                    "path": None,
                    **_INDEX_REMOVED,
                }
            else:
                name = _free_name(taken, name, LibraryItemKind.FILE)
                taken.add(name.lower())
                values = {"name": name, **INDEX_PENDING}
            db_session.execute(
                update(ChatArtifact)
                .where(ChatArtifact.id == row.id)
                .values(folder_id=root.id, root_id=root.id, **values)
            )
            placed += 1
        db_session.commit()
    return AdoptResult(deleted_ids=deleted_ids, orphan_ids=orphan_ids, placed=placed)


# --- Search state ----------------------------------------------------------


def file_is_searchable() -> ColumnElement[bool]:
    """Whether the ChatArtifact row in the enclosing query may have a search
    document: it is placed and not trashed, and it and every folder above it
    are searchable."""
    parent = aliased(LibraryFolder)
    ancestor = aliased(LibraryFolder)
    return and_(
        ChatArtifact.folder_id.is_not(None),
        ChatArtifact.trashed_at.is_(None),
        ChatArtifact.searchable.is_(True),
        ~select(ancestor.id)
        .select_from(parent)
        .join(
            ancestor,
            ancestor.id == any_(func.array_append(parent.ancestor_ids, parent.id)),
        )
        .where(parent.id == ChatArtifact.folder_id, ancestor.searchable.is_(False))
        .exists(),
    )


def _sync_search_state(
    db_session: Session, *where: ColumnElement[bool]
) -> tuple[list[UUID], list[UUID]]:
    """Bring the index status of the files matching `where` in line with
    whether they may be searched: a file that may not and has a document
    becomes REMOVED, and one that may and was REMOVED becomes PENDING.
    Returns (the ids to delete from the index, the ids to index), for the
    caller to act on after its commit."""
    searchable = file_is_searchable()
    removed = list(
        db_session.scalars(
            update(ChatArtifact)
            .where(
                *where,
                ~searchable,
                ChatArtifact.index_status != ChatArtifactIndexStatus.REMOVED,
            )
            .values(**_INDEX_REMOVED)
            .returning(ChatArtifact.id)
            .execution_options(synchronize_session=False)
        )
    )
    pending = list(
        db_session.scalars(
            update(ChatArtifact)
            .where(
                *where,
                searchable,
                ChatArtifact.index_status == ChatArtifactIndexStatus.REMOVED,
            )
            .values(**INDEX_PENDING)
            .returning(ChatArtifact.id)
            .execution_options(synchronize_session=False)
        )
    )
    return removed, pending


class LibraryIndexChanges(BaseModel):
    """The search index work after a Library change commits: documents to
    delete and files to send to indexing."""

    remove_ids: list[UUID] = []
    index_ids: list[UUID] = []


def _subtree_folder_ids(folder: LibraryFolder) -> ColumnElement[bool]:
    """The folder and every folder below it (LibraryFolder rows)."""
    return or_(
        LibraryFolder.id == folder.id,
        LibraryFolder.ancestor_ids.contains([folder.id]),
    )


def _files_in_subtree(folder: LibraryFolder) -> ColumnElement[bool]:
    return ChatArtifact.folder_id.in_(
        select(LibraryFolder.id).where(_subtree_folder_ids(folder))
    )


# --- Folders ---------------------------------------------------------------


def _lock_owned_folder(
    db_session: Session, user_id: UUID, folder_id: UUID
) -> LibraryFolder:
    folder = db_session.execute(
        select(LibraryFolder).where(LibraryFolder.id == folder_id).with_for_update()
    ).scalar_one_or_none()
    if folder is None or not owns_library_item(user_id, folder):
        raise LibraryNotFound("Folder not found")
    db_session.refresh(folder)
    return folder


def create_library_folder__no_commit(
    db_session: Session, user_id: UUID, parent_id: UUID | None, name: str
) -> LibraryFolder:
    """A new folder in `parent_id`, by default the user's root. Raises
    LibraryNameTaken when a live sibling folder has the name. It locks the
    root first: the folder copies its parent's ancestors, which a concurrent
    move or trash of an ancestor would otherwise miss."""
    name = check_library_name(name)
    root = _lock_root(db_session, user_id)
    if parent_id is None:
        parent_id = root.id
    parent = _lock_owned_folder(db_session, user_id, parent_id)
    if parent.trashed_at is not None:
        raise LibraryInvalidOperation(f"The folder '{parent.name}' is in the Trash")
    if len(parent.ancestor_ids) + 1 > LIBRARY_FOLDER_MAX_DEPTH:
        raise LibraryInvalidOperation(
            f"Folders can be at most {LIBRARY_FOLDER_MAX_DEPTH} levels deep"
        )
    _require_free_name(db_session, parent.id, name, LibraryItemKind.FOLDER)
    folder = LibraryFolder(
        id=uuid4(),
        root_id=parent.root_id,
        parent_id=parent.id,
        ancestor_ids=[*parent.ancestor_ids, parent.id],
        name=name,
        created_by_user_id=user_id,
    )
    db_session.add(folder)
    db_session.flush()
    return folder


def _renamed(db_session: Session, statement: Update, name: str) -> None:
    """Run the rename `statement` in a savepoint; a concurrent rename that
    took the name first is LibraryNameTaken."""
    try:
        with db_session.begin_nested():
            db_session.execute(statement)
    except IntegrityError as error:
        raise LibraryNameTaken(f"'{name}' already exists in this folder") from error


def rename_library_folder__no_commit(
    db_session: Session, user_id: UUID, folder_id: UUID, name: str
) -> None:
    name = check_library_name(name)
    _lock_root(db_session, user_id)
    folder = _lock_owned_folder(db_session, user_id, folder_id)
    if folder.parent_id is None:
        raise LibraryInvalidOperation("My Library cannot be renamed")
    if folder.trashed_at is not None:
        raise LibraryInvalidOperation("A folder in the Trash cannot be renamed")
    _require_free_name(
        db_session, folder.parent_id, name, LibraryItemKind.FOLDER, exclude_id=folder.id
    )
    _renamed(
        db_session,
        update(LibraryFolder)
        .where(LibraryFolder.id == folder.id)
        .values(name=name, updated_at=func.now()),
        name,
    )


def rename_library_file__no_commit(
    db_session: Session, user_id: UUID, file_id: UUID, name: str
) -> None:
    """Give the file `file_id` of the user's drive the name `name`, and bump
    its updated_at as a publish does, which makes it PENDING for the search
    index. Its file records keep their names. A file that is gone or
    trashed raises LibraryNotFound, a name with another extension
    (`_require_kept_extension`) LibraryInvalidOperation, and a name that a
    live file of its folder has LibraryNameTaken. The caller checks the
    user's access, commits, and sends its indexing task.

    A version title that is the file's old name only repeats the file name,
    so the rename clears it and the label shows the new name. It locks the
    root, then the file, then its versions, as a trash and a delete do."""
    name = check_library_name(name)
    _lock_root(db_session, user_id)
    old = db_session.execute(
        select(ChatArtifact.name, ChatArtifact.folder_id)
        .where(ChatArtifact.id == file_id, ChatArtifact.trashed_at.is_(None))
        .with_for_update()
    ).one_or_none()
    if old is None:
        raise LibraryNotFound("File not found")
    _require_kept_extension(old.name, name)
    if old.folder_id is not None:
        _require_free_name(
            db_session, old.folder_id, name, LibraryItemKind.FILE, exclude_id=file_id
        )
    db_session.execute(
        update(ChatArtifactVersion)
        .where(
            ChatArtifactVersion.artifact_id == file_id,
            ChatArtifactVersion.title
            == (
                old.name
                if old.name is not None
                else select(FileRecord.display_name)
                .where(FileRecord.file_id == ChatArtifactVersion.file_id)
                .scalar_subquery()
            ),
        )
        .values(title=None)
        .execution_options(synchronize_session=False)
    )
    _renamed(
        db_session,
        update(ChatArtifact)
        .where(ChatArtifact.id == file_id)
        .values(
            name=name,
            updated_at=func.greatest(ChatArtifact.updated_at, func.clock_timestamp()),
            **INDEX_PENDING,
        )
        .execution_options(synchronize_session=False),
        name,
    )


def set_library_searchable__no_commit(
    db_session: Session, user_id: UUID, item: LibraryItemRef, searchable: bool
) -> LibraryIndexChanges:
    """Turn Searchable on or off for a file, or a folder and everything below
    it. Returns the index work for after the commit."""
    _lock_root(db_session, user_id)
    if item.kind == LibraryItemKind.FOLDER:
        folder = _lock_owned_folder(db_session, user_id, item.id)
        if folder.trashed_at is not None:
            raise LibraryInvalidOperation("A folder in the Trash cannot be changed")
        db_session.execute(
            update(LibraryFolder)
            .where(LibraryFolder.id == folder.id)
            .values(searchable=searchable, updated_at=func.now())
        )
        removed, pending = _sync_search_state(db_session, _files_in_subtree(folder))
    else:
        file = get_owned_library_file(db_session, user_id, item.id)
        if file.trashed_at is not None:
            raise LibraryInvalidOperation("A file in the Trash cannot be changed")
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == file.id)
            .values(searchable=searchable)
            .execution_options(synchronize_session=False)
        )
        removed, pending = _sync_search_state(db_session, ChatArtifact.id == file.id)
    return LibraryIndexChanges(remove_ids=removed, index_ids=pending)


# --- Move --------------------------------------------------------------------


def _rebase_descendants(
    db_session: Session, folder: LibraryFolder, new_ancestors: list[UUID]
) -> None:
    """Give every folder below `folder` the path `new_ancestors || [folder,
    ...rest]`, where `folder` now has the ancestors `new_ancestors`. The
    slice has an explicit upper bound: an open `[n:]` compiles to
    `[n:NULL]`, which is NULL."""
    old_depth = len(folder.ancestor_ids)
    db_session.execute(
        update(LibraryFolder)
        .where(LibraryFolder.ancestor_ids.contains([folder.id]))
        .values(
            ancestor_ids=literal(
                new_ancestors, postgresql.ARRAY(postgresql.UUID(as_uuid=True))
            ).op("||")(
                LibraryFolder.ancestor_ids[
                    old_depth + 1 : func.cardinality(LibraryFolder.ancestor_ids)
                ]
            )
        )
        .execution_options(synchronize_session=False)
    )


def move_library_file__no_commit(
    db_session: Session, user_id: UUID, file_id: UUID, folder_id: UUID
) -> LibraryIndexChanges:
    """Move a file into another folder of the same drive. Raises
    LibraryNameTaken when a live file there has its name."""
    _lock_root(db_session, user_id)
    target = _lock_owned_folder(db_session, user_id, folder_id)
    file = get_owned_library_file(db_session, user_id, file_id)
    if file.trashed_at is not None or target.trashed_at is not None:
        raise LibraryInvalidOperation("Items in the Trash cannot be moved")
    if file.folder_id == target.id:
        return LibraryIndexChanges()
    _require_free_name(
        db_session, target.id, file.name or "", LibraryItemKind.FILE, exclude_id=file.id
    )
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == file.id)
        .values(folder_id=target.id)
        .execution_options(synchronize_session=False)
    )
    removed, pending = _sync_search_state(db_session, ChatArtifact.id == file.id)
    return LibraryIndexChanges(remove_ids=removed, index_ids=pending)


def move_library_folder__no_commit(
    db_session: Session, user_id: UUID, folder_id: UUID, parent_id: UUID
) -> LibraryIndexChanges:
    """Move a folder, with everything below it, into another folder of the
    same drive. Raises LibraryInvalidOperation for a move into its own
    subtree, a move of the root, or a result deeper than
    LIBRARY_FOLDER_MAX_DEPTH, and LibraryNameTaken for a name clash."""
    _lock_root(db_session, user_id)
    folder = _lock_owned_folder(db_session, user_id, folder_id)
    target = _lock_owned_folder(db_session, user_id, parent_id)
    if folder.parent_id is None:
        raise LibraryInvalidOperation("My Library cannot be moved")
    if folder.trashed_at is not None or target.trashed_at is not None:
        raise LibraryInvalidOperation("Items in the Trash cannot be moved")
    if folder.parent_id == target.id:
        return LibraryIndexChanges()
    if target.id == folder.id or folder.id in target.ancestor_ids:
        raise LibraryInvalidOperation("A folder cannot move into itself")
    old_depth = len(folder.ancestor_ids)
    deepest = db_session.scalar(
        select(func.max(func.cardinality(LibraryFolder.ancestor_ids))).where(
            _subtree_folder_ids(folder)
        )
    )
    new_ancestors = [*target.ancestor_ids, target.id]
    if (deepest or old_depth) - old_depth + len(
        new_ancestors
    ) > LIBRARY_FOLDER_MAX_DEPTH:
        raise LibraryInvalidOperation(
            f"Folders can be at most {LIBRARY_FOLDER_MAX_DEPTH} levels deep"
        )
    _require_free_name(
        db_session, target.id, folder.name, LibraryItemKind.FOLDER, exclude_id=folder.id
    )
    _rebase_descendants(db_session, folder, new_ancestors)
    db_session.execute(
        update(LibraryFolder)
        .where(LibraryFolder.id == folder.id)
        .values(parent_id=target.id, ancestor_ids=new_ancestors, updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    db_session.expire_all()
    removed, pending = _sync_search_state(db_session, _files_in_subtree(folder))
    return LibraryIndexChanges(remove_ids=removed, index_ids=pending)


# --- Trash, restore, purge ---------------------------------------------------


def trash_library_items__no_commit(
    db_session: Session, user_id: UUID, items: Sequence[LibraryItemRef]
) -> LibraryIndexChanges:
    """Move files and folders to the Trash: each item and every live item
    below it gets `trashed_at` and `trash_root_id = item`, and its files lose
    their VM path and leave the search index. An item already in the Trash
    is skipped. Returns the index work for after the commit."""
    _lock_root(db_session, user_id)
    now = datetime.now(timezone.utc)
    removed: list[UUID] = []
    for item in items:
        if item.kind == LibraryItemKind.FOLDER:
            folder = _lock_owned_folder(db_session, user_id, item.id)
            if folder.parent_id is None:
                raise LibraryInvalidOperation("My Library cannot be moved to the Trash")
            if folder.trashed_at is not None:
                continue
            db_session.execute(
                update(LibraryFolder)
                .where(_subtree_folder_ids(folder), LibraryFolder.trashed_at.is_(None))
                .values(trashed_at=now, trash_root_id=folder.id)
                .execution_options(synchronize_session=False)
            )
            files_where: ColumnElement[bool] = _files_in_subtree(folder)
        else:
            file = get_owned_library_file(db_session, user_id, item.id)
            if file.trashed_at is not None:
                continue
            files_where = ChatArtifact.id == file.id
        removed += db_session.scalars(
            update(ChatArtifact)
            .where(files_where, ChatArtifact.trashed_at.is_(None))
            .values(trashed_at=now, trash_root_id=item.id, path=None, **_INDEX_REMOVED)
            .returning(ChatArtifact.id)
            .execution_options(synchronize_session=False)
        )
    db_session.expire_all()
    return LibraryIndexChanges(remove_ids=removed)


class LibraryRestoredItem(LibraryItemRef):
    """A restored item and the name it came back under."""

    name: str


class LibraryRestoreResult(LibraryIndexChanges):
    restored: list[LibraryRestoredItem] = []


def restore_library_items__no_commit(
    db_session: Session, user_id: UUID, items: Sequence[LibraryItemRef]
) -> LibraryRestoreResult:
    """Restore trashed items, each with everything that went to the Trash
    with it. An item that went with a folder can come back alone. An item
    whose folder is still in the Trash goes to the drive root, and a name
    that a live sibling took gets " (n)". Returns the final names and the
    index work for after the commit."""
    root = _lock_root(db_session, user_id)
    result = LibraryRestoreResult()
    for item in items:
        if item.kind == LibraryItemKind.FOLDER:
            folder = _lock_owned_folder(db_session, user_id, item.id)
            if folder.trashed_at is None or folder.parent_id is None:
                raise LibraryInvalidOperation(
                    "Only an item in the Trash can be restored"
                )
            trash_root_id = folder.trash_root_id
            parent = db_session.get_one(LibraryFolder, folder.parent_id)
            if parent.trashed_at is not None:
                _move_folder_to_root__no_commit(db_session, folder, root)
                parent = root
            name = free_library_name(
                db_session,
                parent.id,
                folder.name,
                LibraryItemKind.FOLDER,
                exclude_id=folder.id,
            )
            db_session.execute(
                update(LibraryFolder)
                .where(LibraryFolder.id == folder.id)
                .values(name=name)
                .execution_options(synchronize_session=False)
            )
            db_session.execute(
                update(LibraryFolder)
                .where(
                    _subtree_folder_ids(folder),
                    LibraryFolder.trash_root_id == trash_root_id,
                )
                .values(trashed_at=None, trash_root_id=None)
                .execution_options(synchronize_session=False)
            )
            restored = list(
                db_session.scalars(
                    update(ChatArtifact)
                    .where(
                        _files_in_subtree(folder),
                        ChatArtifact.trash_root_id == trash_root_id,
                    )
                    .values(trashed_at=None, trash_root_id=None)
                    .returning(ChatArtifact.id)
                    .execution_options(synchronize_session=False)
                )
            )
        else:
            file = db_session.get(ChatArtifact, item.id)
            if file is None or not owns_library_item(user_id, file):
                raise LibraryNotFound("File not found")
            if file.trashed_at is None or file.folder_id is None:
                raise LibraryInvalidOperation(
                    "Only an item in the Trash can be restored"
                )
            folder_id = file.folder_id
            parent = db_session.get_one(LibraryFolder, folder_id)
            if parent.trashed_at is not None:
                folder_id = root.id
            name = free_library_name(
                db_session,
                folder_id,
                file.name or str(file.id),
                LibraryItemKind.FILE,
                exclude_id=file.id,
            )
            db_session.execute(
                update(ChatArtifact)
                .where(ChatArtifact.id == file.id)
                .values(
                    folder_id=folder_id, name=name, trashed_at=None, trash_root_id=None
                )
                .execution_options(synchronize_session=False)
            )
            restored = [file.id]
        result.restored.append(
            LibraryRestoredItem(kind=item.kind, id=item.id, name=name)
        )
        db_session.expire_all()
        item_removed, item_pending = _sync_search_state(
            db_session, ChatArtifact.id.in_(restored)
        )
        result.remove_ids += item_removed
        result.index_ids += item_pending
    return result


def _move_folder_to_root__no_commit(
    db_session: Session, folder: LibraryFolder, root: LibraryFolder
) -> None:
    _rebase_descendants(db_session, folder, [root.id])
    db_session.execute(
        update(LibraryFolder)
        .where(LibraryFolder.id == folder.id)
        .values(parent_id=root.id, ancestor_ids=[root.id])
        .execution_options(synchronize_session=False)
    )


class LibraryPurgeTargets(BaseModel):
    """What a purge deletes: trashed files, one at a time with their stored
    files, then the trashed folders that are left empty."""

    file_ids: list[UUID]
    folder_ids: list[UUID]


def collect_library_purge_targets__no_commit(
    db_session: Session, user_id: UUID, items: Sequence[LibraryItemRef]
) -> LibraryPurgeTargets:
    """The trashed files and folders that a "Delete forever" of `items`
    removes. Each item must be one that the user moved to the Trash."""
    _lock_root(db_session, user_id)
    file_ids: list[UUID] = []
    folder_ids: list[UUID] = []
    for item in items:
        if item.kind == LibraryItemKind.FOLDER:
            folder = _lock_owned_folder(db_session, user_id, item.id)
            if folder.trash_root_id != folder.id:
                raise LibraryInvalidOperation("Only items in the Trash can be deleted")
            folder_ids.append(folder.id)
            file_ids += db_session.scalars(
                select(ChatArtifact.id).where(
                    _files_in_subtree(folder), ChatArtifact.trashed_at.is_not(None)
                )
            )
        else:
            file = get_owned_library_file(db_session, user_id, item.id)
            if file.trash_root_id != file.id:
                raise LibraryInvalidOperation("Only items in the Trash can be deleted")
            file_ids.append(file.id)
    return LibraryPurgeTargets(file_ids=file_ids, folder_ids=folder_ids)


def collect_expired_trash__no_commit(
    db_session: Session, *, older_than: timedelta = timedelta(days=LIBRARY_TRASH_DAYS)
) -> LibraryPurgeTargets:
    """The trashed items of every drive that the user trashed more than
    `older_than` ago, with everything below them."""
    cutoff = datetime.now(timezone.utc) - older_than
    folders = db_session.scalars(
        select(LibraryFolder).where(
            LibraryFolder.trash_root_id == LibraryFolder.id,
            LibraryFolder.trashed_at < cutoff,
        )
    ).all()
    file_ids = list(
        db_session.scalars(
            select(ChatArtifact.id).where(
                ChatArtifact.trash_root_id == ChatArtifact.id,
                ChatArtifact.trashed_at < cutoff,
            )
        )
    )
    for folder in folders:
        file_ids += db_session.scalars(
            select(ChatArtifact.id).where(
                _files_in_subtree(folder), ChatArtifact.trashed_at.is_not(None)
            )
        )
    return LibraryPurgeTargets(
        file_ids=list(dict.fromkeys(file_ids)),
        folder_ids=[folder.id for folder in folders],
    )


class LibraryPurgeResult(BaseModel):
    """The files a purge deleted, which leave the search index, and the ones
    whose stored files failed to delete, which stay in the Trash for a
    retry."""

    purged_ids: list[UUID]
    failed_ids: list[UUID]


def purge_library_targets(targets: LibraryPurgeTargets) -> LibraryPurgeResult:
    """Delete the target files, each with its stored files and only while it
    is still trashed (delete_chat_artifact), then the target folders that are
    still trashed and hold no file anymore."""
    purged_ids: list[UUID] = []
    failed_ids: list[UUID] = []
    for file_id in targets.file_ids:
        try:
            if delete_chat_artifact(file_id, only_if_trashed=True):
                purged_ids.append(file_id)
        except Exception:
            logger.exception("library_purge_failed file=%s", file_id)
            failed_ids.append(file_id)
    with get_session_with_current_tenant() as db_session:
        for folder_id in targets.folder_ids:
            folder = db_session.get(LibraryFolder, folder_id)
            if folder is None or folder.trashed_at is None:
                continue
            db_session.execute(
                delete(LibraryFolder).where(
                    LibraryFolder.id == folder.id,
                    LibraryFolder.trashed_at.is_not(None),
                    ~select(ChatArtifact.id).where(_files_in_subtree(folder)).exists(),
                )
            )
        db_session.commit()
    return LibraryPurgeResult(purged_ids=purged_ids, failed_ids=failed_ids)


def purge_user_library__no_commit(
    db_session: Session, user_id: UUID
) -> tuple[list[UUID], list[str]]:
    """Delete the user's drive in the user delete's transaction: every file
    of their root and every unplaced file they created, then the folders.
    Returns (the deleted file ids, which leave the search index, and the
    stored file ids to delete after the commit). The version rows stay
    locked until the commit, so a concurrent preview link waits."""
    root_id = library_root_id(user_id)
    db_session.execute(
        select(LibraryFolder.id).where(LibraryFolder.id == root_id).with_for_update()
    )
    owned = or_(
        ChatArtifact.root_id == root_id,
        and_(ChatArtifact.folder_id.is_(None), ChatArtifact.user_id == user_id),
    )
    file_ids = list(
        db_session.scalars(
            select(ChatArtifact.id)
            .where(owned)
            .order_by(ChatArtifact.id)
            .with_for_update()
        )
    )
    stored_file_ids: list[str] = []
    for file_id, thumbnail_file_id, preview_file_id in lock_chat_artifact_version_files(
        db_session, owned
    ):
        stored_file_ids.extend(
            stored_file_id
            for stored_file_id in (
                thumbnail_file_id,
                preview_file_id,
                f"{ARTIFACT_TEXT_FILE_PREFIX}{file_id}",
                file_id,
            )
            if stored_file_id is not None
        )
    db_session.execute(
        delete(ChatArtifact)
        .where(ChatArtifact.id.in_(file_ids))
        .execution_options(synchronize_session=False)
    )
    # The parent FK cascades to every folder below the root.
    db_session.execute(delete(LibraryFolder).where(LibraryFolder.id == root_id))
    return file_ids, stored_file_ids


# --- Reads for the Library page --------------------------------------------


def library_folder_path(
    folder_id: ColumnElement[UUID] | InstrumentedAttribute[UUID | None],
) -> ColumnElement[str]:
    """The path of the folder `folder_id` (a column of the enclosing query)
    from its root, such as "My Library/Reports/Q3", as a scalar subquery;
    NULL for no folder."""
    folder = aliased(LibraryFolder)
    ancestor = aliased(LibraryFolder)
    chain = (
        func.unnest(func.array_append(folder.ancestor_ids, folder.id))
        .table_valued("id", with_ordinality="ordinal")
        .render_derived(name="chain")
    )
    return (
        select(
            func.array_to_string(
                func.array_agg(
                    postgresql.aggregate_order_by(ancestor.name, chain.c.ordinal)
                ),
                "/",
            )
        )
        .select_from(folder)
        .join(chain, true())
        .join(ancestor, ancestor.id == chain.c.id)
        .where(folder.id == folder_id)
        .scalar_subquery()
    )


def _folder_paths() -> Select:
    return select(
        LibraryFolder.id,
        LibraryFolder.name,
        library_folder_path(LibraryFolder.id).label("path"),
    )


def get_library_folder_path(db_session: Session, folder_id: UUID) -> Row | None:
    """The folder's `id`, `name` and `path` (`library_folder_path`)."""
    return db_session.execute(
        _folder_paths().where(LibraryFolder.id == folder_id)
    ).one_or_none()


def list_library_folder_paths(
    db_session: Session, parent_id: UUID, limit: int
) -> list[Row]:
    """Up to `limit` live child folders of `parent_id` by name, each with
    its `id`, `name` and `path` (`library_folder_path`)."""
    return list(
        db_session.execute(
            _folder_paths()
            .where(
                LibraryFolder.parent_id == parent_id,
                LibraryFolder.trashed_at.is_(None),
            )
            .order_by(func.lower(LibraryFolder.name), LibraryFolder.id)
            .limit(limit)
        ).all()
    )


def library_breadcrumb(
    db_session: Session, folder: LibraryFolder
) -> list[LibraryFolder]:
    """The folder's ancestors and the folder, root first."""
    ancestors = {
        ancestor.id: ancestor
        for ancestor in db_session.scalars(
            select(LibraryFolder).where(LibraryFolder.id.in_(folder.ancestor_ids))
        )
    }
    return [
        ancestors[ancestor_id]
        for ancestor_id in folder.ancestor_ids
        if ancestor_id in ancestors
    ] + [folder]


def library_file_rows(*where: ColumnElement[bool]) -> tuple[Select, LateralFromClause]:
    """A select of Library files with their newest available version
    (`newest`), filtered by `where`. Files without an available version are
    left out."""
    newest = newest_available_version()
    statement = (
        select(
            ChatArtifact.id,
            ChatArtifact.name,
            ChatArtifact.folder_id,
            ChatArtifact.updated_at,
            ChatArtifact.chat_session_id,
            ChatArtifact.searchable,
            ChatArtifact.trashed_at,
            ChatArtifact.source,
            newest.c.version,
            newest.c.file_id,
            newest.c.thumbnail_file_id,
            newest.c.file_type,
            newest.c.file_size,
        )
        .join(newest, true())
        .where(*where)
    )
    return statement, newest


def get_library_file_row(db_session: Session, file_id: UUID) -> Row | None:
    """The file with its newest available version (`library_file_rows`)."""
    statement, _ = library_file_rows(ChatArtifact.id == file_id)
    return db_session.execute(statement).one_or_none()


# A position in a keyset-paged listing: the last row's sort key (a
# lowercase name or a time) and id.
LibraryPagePosition = tuple[str | datetime, UUID]


def _keyset_page(
    statement: Select,
    key: ColumnElement[str] | ColumnElement[datetime] | InstrumentedAttribute,
    id_column: InstrumentedAttribute[UUID],
    *,
    descending: bool,
    after: LibraryPagePosition | None,
    limit: int,
) -> Select:
    """`statement` ordered by (`key`, `id_column`), from after `after`, at
    most `limit` rows, each with its `sort_key`."""
    if after is not None:
        position = tuple_(key, id_column)
        bound = tuple_(literal(after[0]), literal(after[1]))
        statement = statement.where(
            position < bound if descending else position > bound
        )
    order = (
        (key.desc(), id_column.desc()) if descending else (key.asc(), id_column.asc())
    )
    return statement.add_columns(key.label("sort_key")).order_by(*order).limit(limit)


def list_library_child_folders(
    db_session: Session,
    parent_id: UUID,
    *,
    sort_by_name: bool,
    after: LibraryPagePosition | None,
    limit: int,
) -> list[Row]:
    """Up to `limit` live child folders of `parent_id` (each row: the
    LibraryFolder and its `sort_key`), by name, or newest change first."""
    return list(
        db_session.execute(
            _keyset_page(
                select(LibraryFolder).where(
                    LibraryFolder.parent_id == parent_id,
                    LibraryFolder.trashed_at.is_(None),
                ),
                func.lower(LibraryFolder.name)
                if sort_by_name
                else LibraryFolder.updated_at,
                LibraryFolder.id,
                descending=not sort_by_name,
                after=after,
                limit=limit,
            )
        ).all()
    )


def list_library_folder_files(
    db_session: Session,
    folder_id: UUID,
    *,
    sort_by_name: bool,
    after: LibraryPagePosition | None,
    limit: int,
) -> list[Row]:
    """Up to `limit` live files of the folder (`library_file_rows`, with
    `sort_key`), by name, or newest change first."""
    statement, _ = library_file_rows(
        ChatArtifact.folder_id == folder_id, ChatArtifact.trashed_at.is_(None)
    )
    return list(
        db_session.execute(
            _keyset_page(
                statement,
                func.lower(ChatArtifact.name)
                if sort_by_name
                else ChatArtifact.updated_at,
                ChatArtifact.id,
                descending=not sort_by_name,
                after=after,
                limit=limit,
            )
        ).all()
    )


def count_library_items(db_session: Session, root_id: UUID) -> tuple[int, int]:
    """(live folders below the root, live files) of a drive."""
    folders = db_session.scalar(
        select(func.count())
        .select_from(LibraryFolder)
        .where(
            LibraryFolder.root_id == root_id,
            LibraryFolder.id != root_id,
            LibraryFolder.trashed_at.is_(None),
        )
    )
    files = db_session.scalar(
        select(func.count())
        .select_from(ChatArtifact)
        .where(ChatArtifact.root_id == root_id, ChatArtifact.trashed_at.is_(None))
    )
    return folders or 0, files or 0


def list_library_trash_folders(
    db_session: Session,
    root_id: UUID,
    *,
    after: LibraryPagePosition | None,
    limit: int,
) -> list[Row]:
    """Up to `limit` folders that the user moved to the Trash (each row:
    the LibraryFolder and its `sort_key`), newest trash first."""
    return list(
        db_session.execute(
            _keyset_page(
                select(LibraryFolder).where(
                    LibraryFolder.root_id == root_id,
                    LibraryFolder.trashed_at.is_not(None),
                    LibraryFolder.trash_root_id == LibraryFolder.id,
                ),
                LibraryFolder.trashed_at,
                LibraryFolder.id,
                descending=True,
                after=after,
                limit=limit,
            )
        ).all()
    )


def list_library_trash_files(
    db_session: Session,
    root_id: UUID,
    *,
    after: LibraryPagePosition | None,
    limit: int,
) -> list[Row]:
    """Up to `limit` files that the user moved to the Trash
    (`library_file_rows`, with `sort_key`), newest trash first."""
    statement, _ = library_file_rows(
        ChatArtifact.root_id == root_id,
        ChatArtifact.trashed_at.is_not(None),
        ChatArtifact.trash_root_id == ChatArtifact.id,
    )
    return list(
        db_session.execute(
            _keyset_page(
                statement,
                ChatArtifact.trashed_at,
                ChatArtifact.id,
                descending=True,
                after=after,
                limit=limit,
            )
        ).all()
    )


def list_library_file_versions(db_session: Session, file_id: UUID) -> list[Row]:
    """The file's versions whose stored file is available, newest first."""
    return list(
        db_session.execute(
            select(
                ChatArtifactVersion.version,
                ChatArtifactVersion.file_id,
                ChatArtifactVersion.title,
                ChatArtifactVersion.version_reason,
                ChatArtifactVersion.thumbnail_file_id,
                ChatArtifactVersion.chat_session_id,
                ChatArtifactVersion.created_at,
                FileRecord.file_type,
                FileRecord.file_size,
            )
            .join(FileRecord, FileRecord.file_id == ChatArtifactVersion.file_id)
            .where(
                ChatArtifactVersion.artifact_id == file_id,
                FileRecord.file_origin == FileOrigin.CHAT_ARTIFACT,
                FileRecord.file_size.is_distinct_from(FILE_SIZE_MISSING_SENTINEL),
            )
            .order_by(ChatArtifactVersion.version.desc())
        ).all()
    )


def list_recent_library_files(
    db_session: Session,
    root_id: UUID,
    *,
    query: str | None,
    sort_by_name: bool,
    after: LibraryPagePosition | None,
    limit: int,
) -> list[Row]:
    """Up to `limit` live files of the drive whose name holds `query` (any
    case), newest change first from ix_chat_artifact_root_id_updated_at, or
    by name; each row has `sort_key`, the lowercase name or the change time
    that `after` (the last row's sort key and id) pages from."""
    statement, _ = library_file_rows(
        ChatArtifact.root_id == root_id,
        ChatArtifact.trashed_at.is_(None),
        true() if not query else ChatArtifact.name.icontains(query, autoescape=True),
    )
    return list(
        db_session.execute(
            _keyset_page(
                statement,
                func.lower(ChatArtifact.name)
                if sort_by_name
                else ChatArtifact.updated_at,
                ChatArtifact.id,
                descending=not sort_by_name,
                after=after,
                limit=limit,
            )
        ).all()
    )
