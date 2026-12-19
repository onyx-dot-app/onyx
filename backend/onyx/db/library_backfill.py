"""Puts chat artifacts from before the Library (never placed: folder_id and
root_id NULL) into their owner's My files root. Upgrade migration 1bb6db1c0cfa
runs it, the artifact tools run it for one file before they change it, and
each tick of the chat artifact indexing beat runs it for the files that a pod
from before the Library published or that the migration skipped (a row that
another transaction held).

The migration runs this code against the schema of that revision. Select,
insert and update only named columns, never whole entities, so a column that
a later revision adds does not break the upgrade. A later column on these
tables needs a server default, not a Python-side default or onupdate."""

import posixpath
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    and_,
    exists,
    func,
    select,
    true,
    update,
)
from sqlalchemy.orm import Session, aliased

from onyx.db.chat_artifact_sql import newest_available_version
from onyx.db.library_locks import lock_roots
from onyx.db.library_names import (
    UNNAMED_FILE,
    free_name,
    next_free_name,
    taken_names,
)
from onyx.db.library_roots import ensure_my_files_root
from onyx.db.library_types import ItemKind
from onyx.db.models import ChatArtifact, ChatArtifactVersion


def _never_placed() -> ColumnElement[bool]:
    """A Library file whose folder was deleted (folder_id SET NULL) keeps its
    root_id, so it does not match. A row with no chat or no version was
    deleted, so it does not match."""
    any_version = aliased(ChatArtifactVersion)
    return and_(
        ChatArtifact.folder_id.is_(None),
        ChatArtifact.root_id.is_(None),
        ChatArtifact.user_id.is_not(None),
        ChatArtifact.chat_session_id.is_not(None),
        # An alias, so the EXISTS never correlates to a version of the outer
        # query.
        exists().where(any_version.artifact_id == ChatArtifact.id),
    )


def backfill_library_rows(
    db_session: Session,
    batch_size: int,
    artifact_ids: Sequence[UUID] | None = None,
) -> int:
    """Put up to `batch_size` never-placed artifacts (oldest first, only
    `artifact_ids` when given) into their owner's My files root under their
    effective name, " (2)" on a clash, and return how many. 0 also when
    another transaction locks the next rows. Does not commit."""
    candidate_query = select(ChatArtifact.id, ChatArtifact.user_id).where(
        _never_placed()
    )
    if artifact_ids is not None:
        candidate_query = candidate_query.where(ChatArtifact.id.in_(artifact_ids))
    candidates = db_session.execute(
        candidate_query.order_by(ChatArtifact.created_at, ChatArtifact.id).limit(
            batch_size
        )
    ).all()
    if not candidates:
        return 0

    root_ids = {
        owner_id: ensure_my_files_root(db_session, owner_id)
        for owner_id in sorted({owner for _, owner in candidates if owner is not None})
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
        .where(
            ChatArtifact.id.in_([artifact_id for artifact_id, _ in candidates]),
            ChatArtifact.user_id.in_(list(root_ids)),
            _never_placed(),
        )
        .order_by(ChatArtifact.created_at, ChatArtifact.id)
        .with_for_update(of=ChatArtifact, skip_locked=True)
    ).all()

    # One scan of each root per batch; the names this batch gives join it.
    taken: dict[UUID, set[str]] = {
        root_id: taken_names(db_session, root_id, "") for root_id in root_ids.values()
    }
    for artifact_id, owner_id, name, path in rows:
        if owner_id is None:
            raise RuntimeError("Bug: the batch has only rows with an owner")
        root_id = root_ids[owner_id]
        # Every placed file has a name, so the name checks of a folder read
        # only ChatArtifact.name. A file with no available version takes the
        # name of its chat path.
        if name is None:
            name = posixpath.basename(path or "") or UNNAMED_FILE
        if name.isascii():
            new_name = free_name(name, kind=ItemKind.FILE, taken=taken[root_id])
        else:
            # Postgres lower() can differ from str.lower() outside ASCII.
            new_name = next_free_name(db_session, root_id, name, kind=ItemKind.FILE)
        taken[root_id].add(new_name.lower())
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == artifact_id)
            .values(
                folder_id=root_id,
                root_id=root_id,
                ancestor_ids=[root_id],
                name=new_name,
            )
        )

    artifact_ids = [row[0] for row in rows]
    if artifact_ids:
        db_session.execute(
            update(ChatArtifactVersion)
            .where(
                ChatArtifactVersion.artifact_id == ChatArtifact.id,
                ChatArtifact.id.in_(artifact_ids),
            )
            .values(
                chat_session_id=func.coalesce(
                    ChatArtifactVersion.chat_session_id, ChatArtifact.chat_session_id
                ),
                created_by_user_id=func.coalesce(
                    ChatArtifactVersion.created_by_user_id, ChatArtifact.user_id
                ),
            )
        )
    return len(rows)
