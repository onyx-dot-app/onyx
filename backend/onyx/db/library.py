"""The Library: each user's My Library drive of folders (LibraryFolder) and
files (ChatArtifact).

Ownership: a drive's root has `owner_user_id`, and its id is
`library_root_id(owner)`, so every folder and placed file names its owner in
`root_id`. Only the owner reaches an item (`owns_library_item`); a reader of
a shared chat also opens the versions that the chat wrote
(`can_read_version`). A file that old code inserted during a rolling deploy
has no folder yet; its `user_id` owns it until `adopt_unplaced_files`
places it.

Locks, in this order: the drive root, folders, files, versions. Structural
changes (move, delete collection) lock the root FOR UPDATE. A new file locks
its folder FOR UPDATE. No lock is held across a file store call, except in
`delete_chat_artifact`, which handles one file at a time.

This module must not import db/chat.py; chat.py calls the shared helpers
here."""

import hashlib
import posixpath
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import (
    ColumnElement,
    Row,
    SQLColumnExpression,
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
    type_coerce,
    union_all,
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
from onyx.db.enums import ChatArtifactIndexStatus, LibraryFileSource, LibraryItemKind
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatMessage,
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
from onyx.tools.tool_implementations.sandbox.models import (
    ARTIFACT_TYPE_EXTENSIONS,
    ArtifactType,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

LIBRARY_ROOT_NAME = "My Library"
# Folders below the root, so a path stays short enough to show and move.
LIBRARY_FOLDER_MAX_DEPTH = 20
LIBRARY_NAME_MAX_CHARS = 255
# Files placed by one adopt run, so a tick stays short.
ADOPT_BATCH_SIZE = 500

# A change to a file's newest version, name or searchability: the indexing
# beat writes its document again.
INDEX_PENDING = {"index_status": ChatArtifactIndexStatus.PENDING, "index_attempts": 0}


class LibraryError(Exception):
    """A Library operation that cannot run; its message is for the user."""


class LibraryNotFound(LibraryError):
    """The item does not exist or the user does not own it."""


class LibraryNameTaken(LibraryError):
    """A sibling already has the name, ignoring case."""


class LibraryInvalidOperation(LibraryError):
    """The operation does not apply to the item, for example a move into its
    own subtree or a delete of the root."""


class LibraryItemRef(BaseModel):
    """One file or folder that a delete or a Searchable change acts on."""

    model_config = ConfigDict(frozen=True)

    kind: LibraryItemKind
    id: UUID


class LibraryIndexChanges(BaseModel):
    """The search index work after a Library change commits: documents to
    delete and files to send to indexing."""

    remove_ids: list[UUID] = []
    index_ids: list[UUID] = []

    def add(self, other: "LibraryIndexChanges") -> None:
        self.remove_ids += other.remove_ids
        self.index_ids += other.index_ids


# --- Roots and ownership -------------------------------------------------


def library_root_id(user_id: UUID) -> UUID:
    """The id of the user's My Library root. The migration
    (ac494296dcae_add_library) makes it the same way, in SQL."""
    return UUID(
        hashlib.md5(
            f"library_root:{user_id}".encode(), usedforsecurity=False
        ).hexdigest()
    )


def _root_values(user_id: UUID) -> dict[str, Any]:
    root_id = library_root_id(user_id)
    return {
        "id": root_id,
        "root_id": root_id,
        "parent_id": None,
        "ancestor_ids": [],
        "owner_user_id": user_id,
        "name": LIBRARY_ROOT_NAME,
    }


def get_or_create_library_root(db_session: Session, user_id: UUID) -> LibraryFolder:
    """The user's My Library root, which this makes on first use. Flushes,
    does not commit."""
    db_session.execute(
        postgresql.insert(LibraryFolder)
        .values(**_root_values(user_id), created_by_user_id=user_id)
        .on_conflict_do_nothing(index_elements=[LibraryFolder.id])
    )
    return db_session.get_one(LibraryFolder, library_root_id(user_id))


def get_library_root(db_session: Session, user_id: UUID) -> LibraryFolder:
    """The user's My Library root for a read: the row, or, before the first
    write makes it, an unsaved root with the same id, so reads never write."""
    root = db_session.get(LibraryFolder, library_root_id(user_id))
    if root is not None:
        return root
    now = datetime.now(timezone.utc)
    return LibraryFolder(
        **_root_values(user_id), searchable=True, created_at=now, updated_at=now
    )


def _lock_root(db_session: Session, user_id: UUID) -> None:
    """Lock the user's drive root FOR UPDATE: the first lock of every
    structural change in that drive."""
    db_session.execute(
        select(LibraryFolder.id)
        .where(LibraryFolder.id == library_root_id(user_id))
        .with_for_update()
    )


def owns_library_item(user_id: UUID, item: ChatArtifact | LibraryFolder) -> bool:
    """Whether the user owns the file or folder: it is in their drive, or it
    is an unplaced file that they created."""
    if item.root_id is not None:
        return item.root_id == library_root_id(user_id)
    return isinstance(item, ChatArtifact) and item.user_id == user_id


def library_file_owned_by(user_id: UUID) -> ColumnElement[bool]:
    """`owns_library_item` in SQL, for the ChatArtifact row in the enclosing
    query."""
    return or_(
        ChatArtifact.root_id == library_root_id(user_id),
        and_(ChatArtifact.root_id.is_(None), ChatArtifact.user_id == user_id),
    )


def get_library_file(db_session: Session, file_id: UUID) -> ChatArtifact | None:
    """The file, whoever owns it; the caller checks access."""
    return db_session.get(ChatArtifact, file_id)


def can_read_version(
    db_session: Session,
    user: User,
    file: ChatArtifact,
    written_by_chat: UUID | None,
) -> bool:
    """Whether the user may open a version of the file that the chat
    `written_by_chat` wrote: they own the file, or they can read that chat
    and the chat's owner owns the file. `chat_version_readable` is the same
    rule in SQL."""
    if owns_library_item(user.id, file):
        return True
    if written_by_chat is None or not user_can_read_chat_session(
        db_session, written_by_chat, user.id
    ):
        return False
    chat_owner_id = db_session.scalar(
        select(ChatSession.user_id).where(ChatSession.id == written_by_chat)
    )
    return chat_owner_id is not None and owns_library_item(chat_owner_id, file)


def chat_version_readable(
    reader_id: UUID, chat_owner_id: UUID | None
) -> ColumnElement[bool]:
    """`can_read_version` in SQL, for the ChatArtifact row in the enclosing
    query and a version that a chat of `chat_owner_id` wrote. The caller
    checks that `reader_id` can read that chat."""
    readable = library_file_owned_by(reader_id)
    if chat_owner_id is None:
        return readable
    return or_(readable, library_file_owned_by(chat_owner_id))


def require_library_folder(
    db_session: Session, user_id: UUID, folder_id: UUID
) -> LibraryFolder:
    """The user's folder; else LibraryNotFound."""
    if folder_id == library_root_id(user_id):
        return get_library_root(db_session, user_id)
    folder = db_session.get(LibraryFolder, folder_id)
    if folder is None or not owns_library_item(user_id, folder):
        raise LibraryNotFound("Folder not found")
    return folder


def require_library_file(
    db_session: Session, user_id: UUID, file_id: UUID
) -> ChatArtifact:
    """The user's placed file; else LibraryNotFound."""
    file = db_session.get(ChatArtifact, file_id)
    if file is None or file.root_id is None or not owns_library_item(user_id, file):
        raise LibraryNotFound("File not found")
    return file


def why_library_file_missed(
    db_session: Session, user_id: UUID, file_id: UUID
) -> Literal["deleted", "versionless"] | None:
    """Why a lookup of the user's file found nothing: it is gone (or not
    theirs, which looks the same), or an interrupted delete left it without
    versions."""
    file = db_session.get(ChatArtifact, file_id)
    if file is None or not owns_library_item(user_id, file):
        return "deleted"
    has_versions = db_session.scalar(
        select(
            select(ChatArtifactVersion.artifact_id)
            .where(ChatArtifactVersion.artifact_id == file_id)
            .exists()
        )
    )
    return None if has_versions else "versionless"


# --- Names -----------------------------------------------------------------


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


def _sibling_names(
    db_session: Session,
    folder_id: UUID,
    kind: LibraryItemKind,
    exclude_id: UUID | None = None,
) -> set[str]:
    """The lowercase names of the files, or folders, in the folder."""
    model = ChatArtifact if kind == LibraryItemKind.FILE else LibraryFolder
    parent = (
        ChatArtifact.folder_id
        if kind == LibraryItemKind.FILE
        else LibraryFolder.parent_id
    )
    names = select(func.lower(model.name)).where(
        parent == folder_id, model.id != exclude_id if exclude_id else true()
    )
    return {name for name in db_session.scalars(names) if name is not None}


def _free_name(taken: set[str], name: str, kind: LibraryItemKind) -> str:
    """`name`, or the first "stem (n).ext" from n = 2 that is not in `taken`
    (lowercase names). A folder name has no extension."""
    stem, extension = (
        posixpath.splitext(name) if kind == LibraryItemKind.FILE else (name, "")
    )
    if not stem:
        stem, extension = name, ""
    candidate, suffix = name, 2
    while candidate.lower() in taken:
        candidate = f"{stem} ({suffix}){extension}"
        suffix += 1
    return candidate


def _require_free_name(
    db_session: Session,
    folder_id: UUID,
    name: str,
    kind: LibraryItemKind,
    exclude_id: UUID | None = None,
) -> None:
    if name.lower() in _sibling_names(db_session, folder_id, kind, exclude_id):
        raise LibraryNameTaken(f"'{name}' already exists in this folder")


def require_free_file_name(db_session: Session, file_id: UUID, name: str) -> str:
    """`name`, checked (`check_library_name`, `_require_kept_extension`),
    when no other file of the file's folder has it; else LibraryNameTaken. A
    rename that races this one still hits the unique index, which the
    callers turn into LibraryNameTaken too."""
    name = check_library_name(name)
    file = db_session.get(ChatArtifact, file_id)
    if file is None:
        return name
    _require_kept_extension(file.name, name)
    if file.folder_id is not None:
        _require_free_name(
            db_session, file.folder_id, name, LibraryItemKind.FILE, file_id
        )
    return name


def _renamed(db_session: Session, statement: Update, name: str) -> None:
    """Run the rename `statement` in a savepoint; a concurrent rename that
    took the name first is LibraryNameTaken."""
    try:
        with db_session.begin_nested():
            db_session.execute(statement)
    except IntegrityError as error:
        raise LibraryNameTaken(f"'{name}' already exists in this folder") from error


# --- Folders ---------------------------------------------------------------


def _lock_folder(
    db_session: Session, user_id: UUID, folder_id: UUID, *, lock_root: bool = False
) -> LibraryFolder:
    """Lock the user's folder FOR UPDATE (their root, which this makes on
    first use, by its id); else LibraryNotFound. With `lock_root`, first
    lock the drive's root, the first lock of a structural change."""
    if folder_id == library_root_id(user_id):
        get_or_create_library_root(db_session, user_id)
    if lock_root:
        _lock_root(db_session, user_id)
    folder = db_session.execute(
        select(LibraryFolder)
        .where(
            LibraryFolder.id == folder_id,
            LibraryFolder.root_id == library_root_id(user_id),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if folder is None:
        raise LibraryNotFound("Folder not found")
    return folder


def lock_folder_for_new_file(
    db_session: Session, user_id: UUID, folder_id: UUID | None, name: str
) -> tuple[LibraryFolder, str]:
    """Lock the folder that `user_id` adds a new file to (`folder_id`, by
    default their root) and pick a name that is free there while the lock
    lasts. Raises LibraryNotFound for a folder that is not theirs or is
    deleted."""
    folder = _lock_folder(db_session, user_id, folder_id or library_root_id(user_id))
    taken = _sibling_names(db_session, folder.id, LibraryItemKind.FILE)
    return folder, _free_name(taken, name, LibraryItemKind.FILE)


def create_library_folder__no_commit(
    db_session: Session, user_id: UUID, parent_id: UUID | None, name: str
) -> LibraryFolder:
    """A new folder in `parent_id`, by default the user's root. It locks the
    root first: the folder copies its parent's ancestors, which a concurrent
    move or delete of an ancestor would otherwise miss."""
    name = check_library_name(name)
    parent = _lock_folder(
        db_session, user_id, parent_id or library_root_id(user_id), lock_root=True
    )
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


def rename_library_folder__no_commit(
    db_session: Session, user_id: UUID, folder_id: UUID, name: str
) -> None:
    name = check_library_name(name)
    folder = _lock_folder(db_session, user_id, folder_id, lock_root=True)
    if folder.parent_id is None:
        raise LibraryInvalidOperation("My Library cannot be renamed")
    _require_free_name(
        db_session, folder.parent_id, name, LibraryItemKind.FOLDER, folder.id
    )
    _renamed(
        db_session,
        update(LibraryFolder)
        .where(LibraryFolder.id == folder.id)
        .values(name=name, updated_at=func.now()),
        name,
    )


def _lock_file(db_session: Session, user_id: UUID, file_id: UUID) -> ChatArtifact:
    """Lock the user's file FOR UPDATE; else LibraryNotFound."""
    file = db_session.execute(
        select(ChatArtifact)
        .where(ChatArtifact.id == file_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if file is None or not owns_library_item(user_id, file):
        raise LibraryNotFound("File not found")
    return file


def rename_library_file__no_commit(
    db_session: Session, user_id: UUID, file_id: UUID, name: str
) -> None:
    """Give the user's file the name `name` and make it PENDING for the
    search index; its file records keep their names. Raises LibraryNotFound,
    LibraryInvalidOperation for another extension (`_require_kept_extension`)
    and LibraryNameTaken. A version title that is the file's old name only
    repeats the file name, so the rename clears it. It locks the root, then
    the file, then its versions, as a delete does."""
    name = check_library_name(name)
    _lock_root(db_session, user_id)
    file = _lock_file(db_session, user_id, file_id)
    _require_kept_extension(file.name, name)
    if file.folder_id is not None:
        _require_free_name(
            db_session, file.folder_id, name, LibraryItemKind.FILE, file_id
        )
    db_session.execute(
        update(ChatArtifactVersion)
        .where(
            ChatArtifactVersion.artifact_id == file_id,
            ChatArtifactVersion.title
            == (
                file.name
                if file.name is not None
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


# --- Search state ----------------------------------------------------------


def file_is_searchable() -> ColumnElement[bool]:
    """Whether the ChatArtifact row in the enclosing query may have a search
    document: it is placed, and it and every folder above it are
    searchable."""
    parent = aliased(LibraryFolder)
    ancestor = aliased(LibraryFolder)
    return and_(
        ChatArtifact.folder_id.is_not(None),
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
) -> LibraryIndexChanges:
    """Bring the index status of the files matching `where` in line with
    whether they may be searched: a file that may not and has a document
    becomes REMOVED, and one that may and was REMOVED becomes PENDING."""
    searchable = file_is_searchable()
    removed = ChatArtifact.index_status == ChatArtifactIndexStatus.REMOVED

    def mark(condition: ColumnElement[bool], status: ChatArtifactIndexStatus) -> list:
        return list(
            db_session.scalars(
                update(ChatArtifact)
                .where(*where, condition)
                .values(index_status=status, index_attempts=0)
                .returning(ChatArtifact.id)
                .execution_options(synchronize_session=False)
            )
        )

    return LibraryIndexChanges(
        remove_ids=mark(and_(~searchable, ~removed), ChatArtifactIndexStatus.REMOVED),
        index_ids=mark(and_(searchable, removed), ChatArtifactIndexStatus.PENDING),
    )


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


def count_library_folder_files(db_session: Session, folder: LibraryFolder) -> int:
    """The number of files in the folder and in every folder below it."""
    return (
        db_session.scalar(
            select(func.count())
            .select_from(ChatArtifact)
            .where(_files_in_subtree(folder))
        )
        or 0
    )


def set_library_searchable__no_commit(
    db_session: Session, user_id: UUID, item: LibraryItemRef, searchable: bool
) -> LibraryIndexChanges:
    """Turn Searchable on or off for a file, or a folder and everything below
    it. Returns the index work for after the commit."""
    if item.kind == LibraryItemKind.FOLDER:
        folder = _lock_folder(db_session, user_id, item.id, lock_root=True)
        db_session.execute(
            update(LibraryFolder)
            .where(LibraryFolder.id == folder.id)
            .values(searchable=searchable, updated_at=func.now())
        )
        return _sync_search_state(db_session, _files_in_subtree(folder))
    file = require_library_file(db_session, user_id, item.id)
    _lock_root(db_session, user_id)
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == file.id)
        .values(searchable=searchable)
        .execution_options(synchronize_session=False)
    )
    return _sync_search_state(db_session, ChatArtifact.id == file.id)


# --- Move --------------------------------------------------------------------


def move_library_file__no_commit(
    db_session: Session, user_id: UUID, file_id: UUID, folder_id: UUID
) -> LibraryIndexChanges:
    """Move the user's file into another of their folders. Raises
    LibraryNameTaken when a file there has its name."""
    require_library_file(db_session, user_id, file_id)
    _lock_root(db_session, user_id)
    target = _lock_folder(db_session, user_id, folder_id)
    file = _lock_file(db_session, user_id, file_id)
    if file.folder_id == target.id:
        return LibraryIndexChanges()
    _require_free_name(
        db_session, target.id, file.name or "", LibraryItemKind.FILE, file.id
    )
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == file.id)
        .values(folder_id=target.id)
        .execution_options(synchronize_session=False)
    )
    return _sync_search_state(db_session, ChatArtifact.id == file.id)


def move_library_folder__no_commit(
    db_session: Session, user_id: UUID, folder_id: UUID, parent_id: UUID
) -> LibraryIndexChanges:
    """Move the user's folder, with everything below it, into another of
    their folders. Raises LibraryInvalidOperation for a move into its own
    subtree, a move of the root, or a result deeper than
    LIBRARY_FOLDER_MAX_DEPTH, and LibraryNameTaken for a name clash."""
    folder = _lock_folder(db_session, user_id, folder_id, lock_root=True)
    target = _lock_folder(db_session, user_id, parent_id)
    if folder.parent_id is None:
        raise LibraryInvalidOperation("My Library cannot be moved")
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
        db_session, target.id, folder.name, LibraryItemKind.FOLDER, folder.id
    )
    # Every folder below gets `new_ancestors || [folder, ...rest]`. The slice
    # has an explicit upper bound: an open `[n:]` compiles to `[n:NULL]`,
    # which is NULL.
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
    db_session.execute(
        update(LibraryFolder)
        .where(LibraryFolder.id == folder.id)
        .values(parent_id=target.id, ancestor_ids=new_ancestors, updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    db_session.expire_all()
    return _sync_search_state(db_session, _files_in_subtree(folder))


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
            ChatArtifactVersion.content_sha256,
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


class LibraryVersionRef(BaseModel):
    """One available version of a file: its number, stored file and hash
    (None until computed), and the chat that wrote it."""

    model_config = ConfigDict(frozen=True)

    version: int
    file_id: str
    content_sha256: str | None
    chat_session_id: UUID | None


def get_library_version_ref(
    db_session: Session, file_id: UUID, version: int | None = None
) -> LibraryVersionRef | None:
    """The file's version `version` when it is available, by default its
    newest available one (the head that a compare-and-swap save checks),
    else None."""
    newest = newest_available_version(version)
    row = db_session.execute(
        select(
            newest.c.version,
            newest.c.file_id,
            newest.c.content_sha256,
            newest.c.version_chat_session_id,
        )
        .select_from(ChatArtifact)
        .join(newest, true())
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
    rows = db_session.execute(
        select(
            ChatArtifactVersion.version,
            ChatSession.id,
            case(
                (ChatSession.id.is_(None), None),
                else_=func.coalesce(ChatSession.description, ""),
            ),
        )
        .outerjoin(ChatSession, ChatSession.id == ChatArtifactVersion.chat_session_id)
        .where(
            ChatArtifactVersion.artifact_id == file_id,
            ChatArtifactVersion.version > after,
            ChatArtifactVersion.version <= upto,
        )
        .order_by(ChatArtifactVersion.version)
    ).tuples()
    return list(rows)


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


# --- Checkouts (the agent write path) ----------------------------------------


def get_chat_file_at_path(
    db_session: Session, chat_session_id: UUID, vm_path: str
) -> UUID | None:
    """The file that the chat published at the VM path, if any."""
    return db_session.scalar(
        select(ChatArtifact.id).where(
            ChatArtifact.chat_session_id == chat_session_id,
            ChatArtifact.path == vm_path,
        )
    )


def get_library_checkouts(
    db_session: Session, chat_session_id: UUID
) -> list[LibraryCheckout]:
    return list(
        db_session.scalars(
            select(LibraryCheckout).where(
                LibraryCheckout.chat_session_id == chat_session_id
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


def delete_library_checkout__no_commit(
    db_session: Session, chat_session_id: UUID, vm_path: str
) -> None:
    db_session.execute(
        delete(LibraryCheckout).where(
            LibraryCheckout.chat_session_id == chat_session_id,
            LibraryCheckout.vm_path == vm_path,
        )
    )


# --- Delete -----------------------------------------------------------------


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
    all. Raises the first failure after it tries every file. The callers
    that remove file rows delete their search documents after their
    commit."""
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


def delete_chat_artifact(artifact_id: UUID) -> int:
    """Hard-delete the file `artifact_id`: each version's thumbnail, preview
    and file, oldest first (delete_chat_artifact_files), then the row, and
    return the number of versions deleted (0 when the file is gone). It
    holds the row lock throughout, so a concurrent publish of the file waits.
    Raises the first failed file delete and stops there, so the newest
    version stays with the file and a later publish never reuses a deleted
    version's number. The caller checks access and deletes the search
    document after this returns.

    This whole-file purge is the only delete of a version, so a version
    number always names one text (db/chat.py:save_chat_artifact)."""
    with get_session_with_current_tenant() as db_session:
        locked = db_session.scalar(
            select(ChatArtifact.id)
            .where(ChatArtifact.id == artifact_id)
            .with_for_update()
        )
        if locked is None:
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


class LibraryDeleteTargets(BaseModel):
    """What a delete removes: files, one at a time with their stored files,
    then the folders."""

    file_ids: list[UUID]
    folder_ids: list[UUID]


class LibraryDeleteResult(BaseModel):
    """The files a delete removed, and the files and folders that it could
    not delete yet (a stored file failed to delete), which stay for a
    retry."""

    deleted_ids: list[UUID] = []
    failed_ids: list[UUID] = []


def collect_library_delete_targets__no_commit(
    db_session: Session, user_id: UUID, items: Sequence[LibraryItemRef]
) -> LibraryDeleteTargets:
    """The files and folders that a delete of the user's `items` removes:
    each item, and for a folder every file below it."""
    _lock_root(db_session, user_id)
    targets = LibraryDeleteTargets(file_ids=[], folder_ids=[])
    for item in items:
        if item.kind == LibraryItemKind.FILE:
            targets.file_ids.append(
                require_library_file(db_session, user_id, item.id).id
            )
            continue
        if item.id == library_root_id(user_id):
            raise LibraryInvalidOperation("My Library cannot be deleted")
        folder = _lock_folder(db_session, user_id, item.id)
        targets.folder_ids.append(folder.id)
        targets.file_ids += db_session.scalars(
            select(ChatArtifact.id).where(_files_in_subtree(folder))
        )
    targets.file_ids = list(dict.fromkeys(targets.file_ids))
    return targets


def _delete_files(file_ids: Sequence[UUID], result: LibraryDeleteResult) -> None:
    """Delete each file (delete_chat_artifact), then its search document at
    once, so a stop midway leaves no document of a deleted file."""
    from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index

    for file_id in file_ids:
        try:
            if delete_chat_artifact(file_id):
                result.deleted_ids.append(file_id)
                delete_chat_artifacts_from_index([file_id])
        except Exception:
            logger.exception("library_delete_failed file=%s", file_id)
            result.failed_ids.append(file_id)


def delete_owned_library_items(
    user_id: UUID, items: Sequence[LibraryItemRef]
) -> LibraryDeleteResult:
    """Delete the user's `items` for good: collect the targets under the root
    lock and commit, then delete them (delete_library_targets) with no lock
    or transaction held across the file store calls."""
    with get_session_with_current_tenant() as db_session:
        targets = collect_library_delete_targets__no_commit(db_session, user_id, items)
        db_session.commit()
    return delete_library_targets(targets)


def delete_library_targets(targets: LibraryDeleteTargets) -> LibraryDeleteResult:
    """Delete the target files, each with its stored files and then its
    search document, then the target folders with everything below them.

    The folder step locks the root and the folders FOR UPDATE, as a new file,
    a new folder and a move do, so nothing new can go into them. It deletes
    the files that went into them after the collection, then the folders
    (the parent FK cascades). A folder that still holds a file that failed
    to delete stays, and is in `failed_ids`."""
    result = LibraryDeleteResult()
    _delete_files(targets.file_ids, result)
    if not targets.folder_ids:
        return result
    with get_session_with_current_tenant() as db_session:
        root_ids = db_session.scalars(
            select(LibraryFolder.root_id)
            .where(LibraryFolder.id.in_(targets.folder_ids))
            .distinct()
        ).all()
        db_session.execute(
            select(LibraryFolder.id)
            .where(LibraryFolder.id.in_(root_ids))
            .order_by(LibraryFolder.id)
            .with_for_update()
        )
        folder_ids = db_session.scalars(
            select(LibraryFolder.id)
            .where(
                or_(
                    LibraryFolder.id.in_(targets.folder_ids),
                    LibraryFolder.ancestor_ids.overlap(list(targets.folder_ids)),
                )
            )
            .order_by(LibraryFolder.id)
            .with_for_update()
        ).all()
        late = select(ChatArtifact.id).where(ChatArtifact.folder_id.in_(folder_ids))
        _delete_files(
            [
                file_id
                for file_id in db_session.scalars(late)
                if file_id not in result.failed_ids
            ],
            result,
        )
        if db_session.scalars(late.limit(1)).first() is not None:
            result.failed_ids += targets.folder_ids
            return result
        try:
            db_session.execute(
                delete(LibraryFolder).where(LibraryFolder.id.in_(targets.folder_ids))
            )
            db_session.commit()
        except IntegrityError:
            logger.exception("library_delete_folders_failed")
            result.failed_ids += targets.folder_ids
    return result


def purge_user_library__no_commit(
    db_session: Session, user_id: UUID
) -> tuple[list[UUID], list[str]]:
    """Delete the user's drive in the user delete's transaction: every file
    they own, then the folders. Returns (the deleted file ids, which leave
    the search index, and the stored file ids to delete after the commit).
    The version rows stay locked until the commit, so a concurrent preview
    link waits."""
    _lock_root(db_session, user_id)
    owned = library_file_owned_by(user_id)
    file_ids = list(
        db_session.scalars(
            select(ChatArtifact.id)
            .where(owned)
            .order_by(ChatArtifact.id)
            .with_for_update()
        )
    )
    stored_file_ids = [
        stored_file_id
        for file_id, thumbnail_file_id, preview_file_id in (
            lock_chat_artifact_version_files(db_session, owned)
        )
        for stored_file_id in (
            thumbnail_file_id,
            preview_file_id,
            f"{ARTIFACT_TEXT_FILE_PREFIX}{file_id}",
            file_id,
        )
        if stored_file_id is not None
    ]
    db_session.execute(
        delete(ChatArtifact)
        .where(ChatArtifact.id.in_(file_ids))
        .execution_options(synchronize_session=False)
    )
    # The parent FK cascades to every folder below the root.
    db_session.execute(
        delete(LibraryFolder).where(LibraryFolder.id == library_root_id(user_id))
    )
    return file_ids, stored_file_ids


# --- Adopt --------------------------------------------------------------------


class AdoptResult(BaseModel):
    """What an adopt run did: the rows it deleted, which leave the search
    index, and the orphans that the caller purges with their files."""

    deleted_ids: list[UUID]
    orphan_ids: list[UUID]
    placed: int


def adopt_unplaced_files(db_session: Session) -> AdoptResult:
    """Place the files that old code inserted without a folder, during a
    rolling deploy, and those that the migration left unplaced for a name
    clash, in their creator's My Library root under a free name, at most
    ADOPT_BATCH_SIZE a run. Deletes every versionless row, placed or not: an
    interrupted delete leaves one, and so does an old-code hard chat delete,
    which deletes the chat's versions but not a file that new code placed.
    Returns the unplaced rows without a creator (orphans of an old-code user
    delete), which the caller purges. Commits once per drive."""
    deleted_ids = delete_versionless_artifacts(db_session)
    db_session.commit()
    unplaced = ChatArtifact.folder_id.is_(None)
    orphan_ids = list(
        db_session.scalars(
            select(ChatArtifact.id).where(unplaced, ChatArtifact.user_id.is_(None))
        )
    )
    owners = db_session.scalars(
        select(ChatArtifact.user_id)
        .where(unplaced, ChatArtifact.user_id.is_not(None))
        .group_by(ChatArtifact.user_id)
        .order_by(func.min(ChatArtifact.created_at))
        .limit(ADOPT_BATCH_SIZE)
    ).all()
    placed = 0
    for owner_id in owners:
        if owner_id is None or placed >= ADOPT_BATCH_SIZE:
            continue
        root = get_or_create_library_root(db_session, owner_id)
        _lock_root(db_session, owner_id)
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
                func.coalesce(ChatArtifact.name, newest.c.name, newest_any),
            )
            .select_from(ChatArtifact)
            .outerjoin(newest, true())
            .where(unplaced, ChatArtifact.user_id == owner_id)
            .order_by(ChatArtifact.created_at, ChatArtifact.id)
            .limit(ADOPT_BATCH_SIZE - placed)
            .with_for_update(of=ChatArtifact, skip_locked=True)
        ).tuples()
        taken = _sibling_names(db_session, root.id, LibraryItemKind.FILE)
        for file_id, name in rows:
            name = _free_name(taken, name or str(file_id), LibraryItemKind.FILE)
            taken.add(name.lower())
            db_session.execute(
                update(ChatArtifact)
                .where(ChatArtifact.id == file_id)
                .values(folder_id=root.id, root_id=root.id, name=name, **INDEX_PENDING)
            )
            placed += 1
        db_session.commit()
    return AdoptResult(deleted_ids=deleted_ids, orphan_ids=orphan_ids, placed=placed)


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
    """Up to `limit` child folders of `parent_id` by name, each with its
    `id`, `name` and `path`."""
    return list(
        db_session.execute(
            _folder_paths()
            .where(LibraryFolder.parent_id == parent_id)
            .order_by(func.lower(LibraryFolder.name), LibraryFolder.id)
            .limit(limit)
        ).all()
    )


def get_library_folder_name(db_session: Session, folder_id: UUID) -> str | None:
    return db_session.scalar(
        select(LibraryFolder.name).where(LibraryFolder.id == folder_id)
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


def _library_file_rows(*where: ColumnElement[bool]) -> Select:
    """A select of Library files with their newest available version,
    filtered by `where`. Files without an available version are left out."""
    newest = newest_available_version()
    return (
        select(
            ChatArtifact.id,
            ChatArtifact.name,
            ChatArtifact.folder_id,
            ChatArtifact.updated_at,
            ChatArtifact.chat_session_id,
            ChatArtifact.searchable,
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


def get_library_file_row(db_session: Session, file_id: UUID) -> Row | None:
    """The file with its newest available version (`_library_file_rows`)."""
    return db_session.execute(
        _library_file_rows(ChatArtifact.id == file_id)
    ).one_or_none()


# A position in a keyset-paged listing: the last row's sort key (a
# lowercase name or a time) and id.
LibraryPagePosition = tuple[str | datetime, UUID]


def _keyset_page(
    db_session: Session,
    statement: Select,
    model: type[ChatArtifact] | type[LibraryFolder],
    *,
    sort_by_name: bool,
    after: LibraryPagePosition | None,
    limit: int,
) -> list[Row]:
    """Up to `limit` rows of `statement`, each with its `sort_key`: by
    lowercase name, or newest change first, with the id as the tie-break,
    from after `after`."""
    key = func.lower(model.name) if sort_by_name else model.updated_at
    if after is not None:
        position = tuple_(key, model.id)
        bound = tuple_(literal(after[0]), literal(after[1]))
        statement = statement.where(
            position > bound if sort_by_name else position < bound
        )
    order = (
        (key.asc(), model.id.asc()) if sort_by_name else (key.desc(), model.id.desc())
    )
    return list(
        db_session.execute(
            statement.add_columns(key.label("sort_key")).order_by(*order).limit(limit)
        ).all()
    )


def list_library_child_folders(
    db_session: Session,
    parent_id: UUID,
    *,
    sort_by_name: bool,
    after: LibraryPagePosition | None,
    limit: int,
) -> list[Row]:
    """Up to `limit` child folders of `parent_id`; each row has the
    LibraryFolder and its `sort_key` (`_keyset_page`)."""
    return _keyset_page(
        db_session,
        select(LibraryFolder).where(LibraryFolder.parent_id == parent_id),
        LibraryFolder,
        sort_by_name=sort_by_name,
        after=after,
        limit=limit,
    )


def artifact_category_clause(
    name: SQLColumnExpression[str | None], category: ArtifactType
) -> ColumnElement[bool]:
    """Whether the file `name` is of `category` by the text after its last
    dot, as `artifact_type` reads it; "other" is every name of no category."""
    extension = func.lower(func.substring(name, r"\.([^.]*)$"))
    if category != "other":
        return extension.in_(ARTIFACT_TYPE_EXTENSIONS[category])
    return or_(
        extension.is_(None),
        extension.not_in(
            [ext for exts in ARTIFACT_TYPE_EXTENSIONS.values() for ext in exts]
        ),
    )


def list_library_files(
    db_session: Session,
    *,
    sort_by_name: bool,
    after: LibraryPagePosition | None,
    limit: int,
    folder_id: UUID | None = None,
    root_id: UUID | None = None,
    query: str | None = None,
    source: LibraryFileSource | None = None,
    category: ArtifactType | None = None,
    chat_session_id: UUID | None = None,
) -> list[Row]:
    """Up to `limit` files (`_library_file_rows`, with `sort_key`) of the
    folder `folder_id` or of the drive `root_id`, by name or newest change
    first (`_keyset_page`): only those whose name holds `query` (any case),
    of `source` and `category`, and that the chat `chat_session_id` wrote a
    version of, each when given."""
    statement = _library_file_rows(
        true() if folder_id is None else ChatArtifact.folder_id == folder_id,
        true() if root_id is None else ChatArtifact.root_id == root_id,
        true() if not query else ChatArtifact.name.icontains(query, autoescape=True),
        true() if source is None else ChatArtifact.source == source,
        true()
        if category is None
        else artifact_category_clause(ChatArtifact.name, category),
        true()
        if chat_session_id is None
        else ChatArtifact.id.in_(
            select(ChatArtifactVersion.artifact_id).where(
                ChatArtifactVersion.chat_session_id == chat_session_id
            )
        ),
    )
    return _keyset_page(
        db_session,
        statement,
        ChatArtifact,
        sort_by_name=sort_by_name,
        after=after,
        limit=limit,
    )


def count_library_items(db_session: Session, root_id: UUID) -> tuple[int, int]:
    """(folders below the root, files) of a drive."""
    folders = db_session.scalar(
        select(func.count()).where(
            LibraryFolder.root_id == root_id, LibraryFolder.id != root_id
        )
    )
    files = db_session.scalar(
        select(func.count()).where(ChatArtifact.root_id == root_id)
    )
    return folders or 0, files or 0


def latest_library_file_chat(
    db_session: Session, user_id: UUID, file_id: UUID
) -> UUID | None:
    """The user's newest chat with the file: one whose message mentioned it
    (`@`), or one that wrote a version of it."""
    users_chats = select(ChatSession.id).where(
        ChatSession.user_id == user_id, ChatSession.deleted.is_(False)
    )
    mentioned = select(
        ChatMessage.chat_session_id.label("chat_id"),
        ChatMessage.time_sent.label("at"),
    ).where(
        ChatMessage.chat_session_id.in_(users_chats),
        type_coerce(ChatMessage.mentions, postgresql.JSONB).contains(
            [{"type": "file", "library_file_id": str(file_id)}]
        ),
    )
    wrote = select(
        ChatArtifactVersion.chat_session_id, ChatArtifactVersion.created_at
    ).where(
        ChatArtifactVersion.artifact_id == file_id,
        ChatArtifactVersion.chat_session_id.in_(users_chats),
    )
    chats = union_all(mentioned, wrote).subquery()
    return db_session.scalar(
        select(chats.c.chat_id).order_by(chats.c.at.desc()).limit(1)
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
