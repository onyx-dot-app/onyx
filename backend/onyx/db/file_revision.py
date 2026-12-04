"""Version history for a group of text files that a feature stores, such as a
user's memory. The feature keeps the files' current text; this module records
each change as a revision (the text of each changed file, before and after),
serializes the writers of one file set, and supports undo.

A writer takes `lock_file_set`, reads the current files, changes them, and
calls `record_file_revision__no_commit` in the same transaction."""

from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from onyx.db.enums import FileRevisionSource, FileSetKind
from onyx.db.models import FileRevision

# The revisions of one file set that stay; older ones are deleted.
MAX_KEPT_REVISIONS = 100

# The first key of the advisory lock, so these locks never meet other ones.
_LOCK_NAMESPACE = 0x0F11E5


def lock_file_set(kind: FileSetKind, owner_id: UUID, db_session: Session) -> None:
    """Hold the file set's write lock until the transaction ends."""
    db_session.execute(
        select(
            func.pg_advisory_xact_lock(
                _LOCK_NAMESPACE, func.hashtext(f"{kind.value}:{owner_id}")
            )
        )
    )


def record_file_revision__no_commit(
    kind: FileSetKind,
    owner_id: UUID,
    source: FileRevisionSource,
    changes: list[dict[str, str | None]],
    chat_session_id: UUID | None,
    db_session: Session,
) -> FileRevision:
    revision = FileRevision(
        file_set_kind=kind,
        user_id=owner_id,
        source=source,
        chat_session_id=chat_session_id,
        changes=changes,
    )
    db_session.add(revision)
    db_session.flush()
    kept = (
        select(FileRevision.id)
        .where(FileRevision.file_set_kind == kind, FileRevision.user_id == owner_id)
        .order_by(FileRevision.id.desc())
        .limit(MAX_KEPT_REVISIONS)
    )
    db_session.execute(
        delete(FileRevision).where(
            FileRevision.file_set_kind == kind,
            FileRevision.user_id == owner_id,
            FileRevision.id.not_in(kept),
        )
    )
    return revision


def list_file_revisions(
    kind: FileSetKind, owner_id: UUID, db_session: Session
) -> Sequence[FileRevision]:
    """Newest first."""
    return db_session.scalars(
        select(FileRevision)
        .where(FileRevision.file_set_kind == kind, FileRevision.user_id == owner_id)
        .order_by(FileRevision.id.desc())
    ).all()


def get_revision_to_undo(
    kind: FileSetKind, owner_id: UUID, revision_id: int, db_session: Session
) -> FileRevision | None:
    """The revision, locked, or None when there is no such revision that is
    not undone yet. Call with the file set's lock held."""
    return db_session.scalars(
        select(FileRevision)
        .where(
            FileRevision.id == revision_id,
            FileRevision.file_set_kind == kind,
            FileRevision.user_id == owner_id,
            FileRevision.undone_at.is_(None),
        )
        .with_for_update()
    ).one_or_none()


def mark_undone__no_commit(revision: FileRevision) -> None:
    revision.undone_at = datetime.now(timezone.utc)


class RevertConflict(Exception):
    """A later change edited the lines that a change added."""


def revert_lines(
    before: str | None, after: str | None, current: str | None
) -> str | None:
    """`current` with one change (`before` → `after`) taken back line by line,
    keeping every later change: lines the change added are removed, and lines
    it removed are put back after the line that preceded them. None means the
    file should not exist. Raises RevertConflict when a later change removed
    or replaced a line this change added, or deleted the file, since putting
    the old lines back would revive what that change replaced."""
    old = before.splitlines() if before else []
    new = after.splitlines() if after else []
    result = current.splitlines() if current else []
    # A later change deleted the file, or re-created a file this change
    # deleted.
    if (current is None) != (after is None):
        raise RevertConflict
    added = Counter(new) - Counter(old)
    removed = Counter(old) - Counter(new)
    if added - Counter(result):
        raise RevertConflict
    for line, count in added.items():
        for _ in range(count):
            result.remove(line)
    for index, line in enumerate(old):
        # Skip a line that is not this change's to put back, or that a later
        # change already put back.
        if removed[line] == 0 or result.count(line) >= old.count(line):
            continue
        removed[line] -= 1
        position = 0
        for previous in reversed(old[:index]):
            if previous in result:
                position = result.index(previous) + 1
                break
        result.insert(position, line)
    if before is None and not any(line.strip() for line in result):
        return None
    return "\n".join(result)
