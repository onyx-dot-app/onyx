"""Moves chat files (root_id NULL) into their owner's My files root: the files
that the publish tool made before the Library, and the files that a chat
publishes while the Library is off. The chat artifact indexing beat runs it
while the Library is on. A file moves on the same terms as
save_chat_file_to_library: its row moves in, with its chat, path and
versions."""

import posixpath

from sqlalchemy import ColumnElement, and_, exists, func, select, true, update
from sqlalchemy.orm import Session

from onyx.db.chat_artifact_sql import (
    ARTIFACT_CHANGED_AT,
    artifact_has_version,
    newest_available_version,
)
from onyx.db.enums import AccountType, ChatArtifactIndexStatus
from onyx.db.library_locks import lock_roots
from onyx.db.library_names import UNNAMED_FILE, free_name, next_free_name, taken_names
from onyx.db.library_roots import ensure_my_files_root
from onyx.db.library_types import ItemKind
from onyx.db.models import ChatArtifact, ChatSession, User


def _movable() -> ColumnElement[bool]:
    """A chat file that its owner can still open: a live root chat of the
    owner holds it, and the owner has a Library. A file of a deleted chat
    stays out, so a move does not bring back what the user deleted."""
    return and_(
        ChatArtifact.root_id.is_(None),
        ChatArtifact.folder_id.is_(None),
        ChatArtifact.user_id.is_not(None),
        artifact_has_version(),
        exists().where(
            ChatSession.id == ChatArtifact.chat_session_id,
            ChatSession.user_id == ChatArtifact.user_id,
            ChatSession.deleted.is_(False),
            ChatSession.spawned_by_message_id.is_(None),
        ),
        exists().where(
            ChatArtifact.user_id == User.id,
            User.account_type.not_in(
                [AccountType.ANONYMOUS, AccountType.SERVICE_ACCOUNT]
            ),
        ),
    )


def move_chat_files_to_library(db_session: Session, batch_size: int) -> int:
    """Move up to `batch_size` chat files, oldest first, into their owners'
    My files roots under their names, " (2)" on a clash, make them PENDING
    for search, and return how many. 0 also when other transactions hold
    the next rows. Does not commit. The caller sends the indexing tasks."""
    owners = db_session.scalars(
        select(ChatArtifact.user_id)
        .where(_movable())
        .order_by(ChatArtifact.created_at, ChatArtifact.id)
        .limit(batch_size)
    ).all()
    if not owners:
        return 0
    # Lock order: the roots, then the files.
    root_ids = {
        owner: ensure_my_files_root(db_session, owner)
        for owner in sorted({owner for owner in owners if owner is not None})
    }
    lock_roots(db_session, set(root_ids.values()))

    newest = newest_available_version()
    rows = db_session.execute(
        select(
            ChatArtifact.id,
            ChatArtifact.user_id,
            func.coalesce(ChatArtifact.name, newest.c.name),
            ChatArtifact.path,
        )
        .outerjoin(newest, true())
        .where(_movable(), ChatArtifact.user_id.in_(list(root_ids)))
        .order_by(ChatArtifact.created_at, ChatArtifact.id)
        .limit(batch_size)
        .with_for_update(of=ChatArtifact, skip_locked=True)
    ).all()

    # One read of each root's names per batch; the names this batch gives
    # join it.
    taken = {
        root_id: taken_names(db_session, root_id, "") for root_id in root_ids.values()
    }
    # Postgres lower() can differ from str.lower() outside ASCII, also for a
    # name in the folder.
    ascii_roots = {
        root_id
        for root_id, names in taken.items()
        if all(name.isascii() for name in names)
    }
    for artifact_id, owner_id, name, path in rows:
        root_id = root_ids[owner_id]
        # A file with no available version takes the name of its chat path.
        name = name or posixpath.basename(path or "") or UNNAMED_FILE
        if name.isascii() and root_id in ascii_roots:
            new_name = free_name(name, kind=ItemKind.FILE, taken=taken[root_id])
        else:
            new_name = next_free_name(db_session, root_id, name, kind=ItemKind.FILE)
        taken[root_id].add(new_name.lower())
        if not new_name.isascii():
            ascii_roots.discard(root_id)
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == artifact_id)
            .values(
                folder_id=root_id,
                root_id=root_id,
                ancestor_ids=[root_id],
                name=new_name,
                updated_at=ARTIFACT_CHANGED_AT,
                index_status=ChatArtifactIndexStatus.PENDING,
                index_attempts=0,
            )
        )
    return len(rows)
