from collections.abc import Sequence
from datetime import timedelta
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import (
    and_,
    case,
    column,
    exists,
    func,
    or_,
    select,
    true,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session, joinedload, selectinload

from onyx.configs.constants import USER_FILE_PROCESSING_MAX_ATTEMPTS
from onyx.db.enums import UserFileStatus
from onyx.db.models import Persona, Project__UserFile, User, UserFile
from onyx.db.permissions import SKIP_USER_PERMISSIONS
from onyx.file_store.models import ChatFileInput, FileDescriptor, UserFileMetadata
from onyx.utils.logger import setup_logger

logger = setup_logger()


def fetch_chunk_counts_for_user_files(
    user_file_ids: list[str],
    db_session: Session,
) -> list[tuple[str, int]]:
    """
    Return a list of (user_file_id, chunk_count) tuples.
    If a user_file_id is not found in the database, it will be returned with a chunk_count of 0.
    """
    stmt = select(UserFile.id, UserFile.chunk_count).where(
        UserFile.id.in_(user_file_ids)
    )

    results = db_session.execute(stmt).all()

    chunk_counts = {str(row.id): row.chunk_count or 0 for row in results}

    return [
        (user_file_id, chunk_counts.get(user_file_id, 0))
        for user_file_id in user_file_ids
    ]


def calculate_user_files_token_count(file_ids: list[UUID], db_session: Session) -> int:
    """Calculate total token count for specified files"""
    total_tokens = 0

    if file_ids:
        file_tokens = (
            db_session.query(func.sum(UserFile.token_count))
            .filter(UserFile.id.in_(file_ids))
            .scalar()
            or 0
        )
        total_tokens += file_tokens

    return total_tokens


def fetch_user_project_ids_for_user_files(
    user_file_ids: list[str],
    db_session: Session,
) -> dict[str, list[int]]:
    """Fetch user project ids for specified user files"""
    user_file_uuid_ids = [UUID(user_file_id) for user_file_id in user_file_ids]
    stmt = select(Project__UserFile.user_file_id, Project__UserFile.project_id).where(
        Project__UserFile.user_file_id.in_(user_file_uuid_ids)
    )
    rows = db_session.execute(stmt).all()

    user_file_id_to_project_ids: dict[str, list[int]] = {
        user_file_id: [] for user_file_id in user_file_ids
    }
    for user_file_id, project_id in rows:
        user_file_id_to_project_ids[str(user_file_id)].append(project_id)

    return user_file_id_to_project_ids


def fetch_persona_ids_for_user_files(
    user_file_ids: list[str],
    db_session: Session,
) -> dict[str, list[int]]:
    """Fetch persona (assistant) ids for specified user files."""
    stmt = (
        select(UserFile)
        .where(UserFile.id.in_(user_file_ids))
        .options(selectinload(UserFile.assistants))
    )
    results = db_session.execute(stmt).scalars().all()
    return {
        str(user_file.id): [persona.id for persona in user_file.assistants]
        for user_file in results
    }


def get_user_file_by_id(
    user_file_id: UUID | str, db_session: Session
) -> UserFile | None:
    """Fetch a UserFile row by id. Accepts str for callers whose input may not
    even be a UserFile id (e.g. a storage file_id) — those resolve to None."""
    if isinstance(user_file_id, str):
        try:
            user_file_id = UUID(user_file_id)
        except ValueError:
            return None
    return db_session.query(UserFile).filter(UserFile.id == user_file_id).first()


def get_user_file_by_pk(db_session: Session, user_file_id: UUID) -> UserFile | None:
    """Primary-key lookup. Unlike `get_user_file_by_id`, this returns the row the
    session already holds without a query."""
    return db_session.get(UserFile, user_file_id)


def lock_user_file_statuses(
    db_session: Session, user_file_ids: Sequence[UUID], *, nowait: bool
) -> Sequence[Row[tuple[UUID, UserFileStatus]]]:
    """Lock the given rows and return their (id, status). With nowait, raises
    OperationalError when another transaction holds a lock on any of them;
    otherwise waits for it."""
    stmt = (
        select(UserFile.id, UserFile.status)
        .where(UserFile.id.in_(user_file_ids))
        .with_for_update(nowait=nowait)
    )
    return db_session.execute(stmt).all()


def fetch_user_files_with_assistant_files(
    db_session: Session, user_file_ids: Sequence[UUID | str]
) -> list[UserFile]:
    """Fetch user files with their assistants, and the files of each assistant,
    eagerly loaded."""
    return (
        db_session.query(UserFile)
        .options(selectinload(UserFile.assistants).selectinload(Persona.user_files))
        .filter(UserFile.id.in_(user_file_ids))
        .all()
    )


def fetch_user_file_ids_by_status(
    db_session: Session, status: UserFileStatus
) -> Sequence[UUID]:
    return (
        db_session.execute(select(UserFile.id).where(UserFile.status == status))
        .scalars()
        .all()
    )


def fetch_user_file_ids_needing_sync(db_session: Session) -> Sequence[UUID]:
    """COMPLETED files that wait for a project sync, a persona sync or a
    secondary-index reconcile."""
    return (
        db_session.execute(
            select(UserFile.id).where(
                and_(
                    or_(
                        UserFile.needs_project_sync.is_(True),
                        UserFile.needs_persona_sync.is_(True),
                        # re-enqueue un-reconciled files so the reconciler retries
                        UserFile.secondary_reconcile_pending.is_(True),
                    ),
                    UserFile.status == UserFileStatus.COMPLETED,
                )
            )
        )
        .scalars()
        .all()
    )


def delete_user_file__no_commit(db_session: Session, user_file: UserFile) -> None:
    db_session.delete(user_file)


def capture_user_file_metadata(
    user_files: Sequence[UserFile],
) -> list[UserFileMetadata]:
    """Copy loaded fields while the caller owns the database session."""
    return [UserFileMetadata.model_validate(user_file) for user_file in user_files]


def get_user_file_metadata(user_file_id: UUID, db_session: Session) -> UserFileMetadata:
    """Capture one file for content loading after the session closes."""
    user_file: UserFile | None = get_user_file_by_id(user_file_id, db_session)
    if user_file is None:
        raise ValueError(f"User file with id {user_file_id} not found")
    return UserFileMetadata.model_validate(user_file)


def get_file_id_by_user_file_id(user_file_id: str, db_session: Session) -> str | None:
    """Resolve a `UserFile.id` to its underlying `FileRecord.file_id`.

    Returns None when the input is not a known `UserFile.id` (e.g. when the
    caller is already passing a storage `file_id`), so the caller can fall
    through to a direct file-store lookup.
    """
    user_file = get_user_file_by_id(user_file_id, db_session)
    if user_file:
        return user_file.file_id
    return None


def get_owned_file_ids(
    file_ids: set[str], user_id: UUID, db_session: Session
) -> set[str]:
    return set(
        db_session.scalars(
            select(UserFile.file_id).where(
                UserFile.file_id.in_(file_ids), UserFile.user_id == user_id
            )
        ).all()
    )


def fetch_user_files_with_access_relationships(
    user_file_ids: list[str],
    db_session: Session,
    eager_load_groups: bool = False,
) -> list[UserFile]:
    """Fetch user files with the owner and assistant relationships
    eagerly loaded (needed for computing access control).

    When eager_load_groups is True, Persona.groups is also loaded so that
    callers can extract user-group names without a second DB round-trip."""
    persona_sub_options = [
        selectinload(Persona.users).options(*SKIP_USER_PERMISSIONS),
        selectinload(Persona.user).options(*SKIP_USER_PERMISSIONS),
    ]
    if eager_load_groups:
        persona_sub_options.append(selectinload(Persona.groups))

    return (
        db_session.query(UserFile)
        .options(
            joinedload(UserFile.user).options(*SKIP_USER_PERMISSIONS),
            selectinload(UserFile.assistants).options(*persona_sub_options),
        )
        .filter(UserFile.id.in_(user_file_ids))
        .all()
    )


# Port scope helpers. The port threads document ids as `str` (a user file's doc id is
# `str(UserFile.id)`), so these accept/return `str` and convert to UUID for the query;
# ordering is by UUID value and every bound converts the same way.


def fetch_port_scope_user_ids(db_session: Session) -> list[UUID]:
    """Users with at least one COMPLETED file — the port scheduler's work list, one
    scope per user (switchover-agnostic: users have no paused concept)."""
    return [
        user_id
        for user_id in db_session.scalars(
            select(UserFile.user_id)
            .where(UserFile.status == UserFileStatus.COMPLETED)
            .distinct()
        )
        if user_id is not None
    ]


class PortedUserScope(NamedTuple):
    user_id: UUID
    up_to_doc_id: str | None


def sample_ported_user_file_ids(
    db_session: Session,
    user_scopes: Sequence[PortedUserScope],
    per_scope_limit: int,
) -> list[str]:
    """Gets up to `per_scope_limit` user file IDs per user that its port copied.

    Only COMPLETED, non-incognito files inside the port's snapshot bound count, which
    is the scope the port itself copies. A user with a None `up_to_doc_id` is skipped:
    that port found no files when it started, and files completed since belong to the
    dual-write. Files with a NULL chunk_count are included; the column was added
    without a backfill.

    One LATERAL query serves every user. This runs on each 15-second swap-gate tick,
    and a tenant can have thousands of users with files.
    """
    scope_rows = [
        (scope.user_id, UUID(scope.up_to_doc_id))
        for scope in user_scopes
        if scope.up_to_doc_id is not None
    ]
    if per_scope_limit <= 0 or not scope_rows:
        return []
    scopes = values(
        column("user_id", PGUUID(as_uuid=True)),
        column("up_to_id", PGUUID(as_uuid=True)),
        name="user_scope",
    ).data(scope_rows)

    per_user = (
        select(UserFile.id)
        .where(
            UserFile.user_id == scopes.c.user_id,
            UserFile.status == UserFileStatus.COMPLETED,
            UserFile.incognito.is_(False),
            or_(UserFile.chunk_count.is_(None), UserFile.chunk_count > 0),
            UserFile.id <= scopes.c.up_to_id,
        )
        .order_by(UserFile.id)
        .limit(per_scope_limit)
        .lateral("sampled_user_file")
    )
    stmt = select(per_user.c.id).select_from(scopes.join(per_user, true()))
    return [str(file_id) for file_id in db_session.scalars(stmt)]


def get_user_file_ids_for_user_batch(
    db_session: Session,
    user_id: UUID,
    after_id: str | None,
    limit: int,
    up_to_id: str | None,
) -> list[str]:
    """One ascending cursor page of a user's COMPLETED file ids for the port copy.
    `up_to_id` (the snapshot max id at attempt creation) bounds the scan so the attempt
    terminates and covers every file COMPLETED as of creation (all have id <= max). Ids
    are random UUIDs, not creation-ordered, so a file that completes later with id <=
    up_to may also be picked up — harmless (create-only write); guaranteeing mid-run
    files reach FUTURE is the dual-write's job, not this bound."""
    stmt = select(UserFile.id).where(
        UserFile.user_id == user_id,
        UserFile.status == UserFileStatus.COMPLETED,
        UserFile.incognito.is_(False),
    )
    if after_id is not None:
        stmt = stmt.where(UserFile.id > UUID(after_id))
    if up_to_id is not None:
        stmt = stmt.where(UserFile.id <= UUID(up_to_id))
    stmt = stmt.order_by(UserFile.id).limit(limit)
    return [str(uf_id) for uf_id in db_session.scalars(stmt)]


def get_max_user_file_id_for_user(db_session: Session, user_id: UUID) -> str | None:
    """The greatest COMPLETED file id for a user — the attempt's snapshot upper bound."""
    max_id = db_session.scalar(
        select(UserFile.id)
        .where(
            UserFile.user_id == user_id,
            UserFile.status == UserFileStatus.COMPLETED,
        )
        .order_by(UserFile.id.desc())
        .limit(1)
    )
    return str(max_id) if max_id is not None else None


def filter_existing_user_file_ids(
    db_session: Session, user_id: UUID, ids: list[str]
) -> set[str]:
    """The subset of `ids` still COMPLETED for this user — the survival filter the port
    applies before its create-only write so a file deleted mid-run isn't resurrected."""
    if not ids:
        return set()
    rows = db_session.scalars(
        select(UserFile.id).where(
            UserFile.user_id == user_id,
            UserFile.status == UserFileStatus.COMPLETED,
            UserFile.id.in_([UUID(i) for i in ids]),
        )
    )
    return {str(uf_id) for uf_id in rows}


def filter_existing_user_file_ids_any_owner(
    db_session: Session, ids: list[str]
) -> set[str]:
    """Returns the subset of `ids` that are COMPLETED user files, regardless of owner.

    IDs that are not UUIDs are ignored, so connector document IDs can be mixed in.
    """
    if not ids:
        return set()
    parsed: list[UUID] = []
    for raw_id in ids:
        try:
            parsed.append(UUID(raw_id))
        except ValueError:
            continue
    if not parsed:
        return set()
    rows = db_session.scalars(
        select(UserFile.id).where(
            UserFile.status == UserFileStatus.COMPLETED,
            UserFile.id.in_(parsed),
        )
    )
    return {str(uf_id) for uf_id in rows}


def user_file_port_scope_active(db_session: Session, user_id: UUID) -> bool:
    """True while the user still exists — the user-scope analog of the cc_pair
    DELETING liveness guard. A hard-deleted user CASCADE-drops its port attempts, so
    this is a fast pre-check; per-file deletions are handled by the survival filter."""
    return db_session.get(User, user_id) is not None


def mark_user_file_reconcile_pending(db_session: Session, user_file_id: UUID) -> None:
    """Flag FUTURE as stale/missing for this file (deferred ACL or missing content).
    Owned by the sync/index path, never the port."""
    db_session.execute(
        update(UserFile)
        .where(UserFile.id == user_file_id)
        .values(secondary_reconcile_pending=True)
    )
    db_session.commit()


def clear_user_file_reconcile_pending(db_session: Session, user_file_id: UUID) -> None:
    """Clear the flag once FUTURE matches PRESENT. Owned by the reconciler."""
    db_session.execute(
        update(UserFile)
        .where(UserFile.id == user_file_id)
        .values(secondary_reconcile_pending=False)
    )
    db_session.commit()


def mark_user_file_needs_project_sync(db_session: Session, user_file_id: UUID) -> None:
    """Have the project sync write the file's metadata to its chunks again, once
    the file is COMPLETED."""
    db_session.execute(
        update(UserFile)
        .where(UserFile.id == user_file_id)
        .values(needs_project_sync=True)
    )
    db_session.commit()


def count_user_files_reconcile_pending(db_session: Session) -> int:
    """Count of user files whose FUTURE copy hasn't reconciled yet (swap progress)."""
    return db_session.execute(
        select(func.count()).where(UserFile.secondary_reconcile_pending.is_(True))
    ).scalar_one()


def any_user_file_reconcile_pending_for_users(
    db_session: Session, user_ids: list[UUID]
) -> bool:
    """Swap-gate check: any un-reconciled COMPLETED file among the port's users? Scoped to
    required_user_ids like the connector flag's required_cc_pairs. COMPLETED-only because only
    those are drainable — a flag stuck on a non-COMPLETED row must not wedge the swap."""
    if not user_ids:
        return False
    return bool(
        db_session.scalar(
            select(
                exists().where(
                    UserFile.user_id.in_(user_ids),
                    UserFile.status == UserFileStatus.COMPLETED,
                    UserFile.secondary_reconcile_pending.is_(True),
                )
            )
        )
    )


def consume_user_file_processing_attempt(
    db_session: Session, user_file: UserFile
) -> int | None:
    """Count one pickup and commit it before the slow work. Returns the number of
    the pickup, or None when the file is not to be processed any more. Past the cap
    the file is marked FAILED and None comes back.

    The database counts, on the committed row: a worker that was frozen since it
    read the file must not get the number of a worker that took over."""
    counted = db_session.execute(
        update(UserFile)
        .where(
            UserFile.id == user_file.id,
            UserFile.status.in_([UserFileStatus.PROCESSING, UserFileStatus.INDEXING]),
        )
        .values(
            processing_attempts=UserFile.processing_attempts + 1,
            status=case(
                (
                    UserFile.processing_attempts + 1
                    > USER_FILE_PROCESSING_MAX_ATTEMPTS,
                    UserFileStatus.FAILED,
                ),
                else_=UserFile.status,
            ),
        )
        .returning(UserFile.processing_attempts, UserFile.status)
        .execution_options(synchronize_session=False)
    ).one_or_none()
    db_session.commit()
    if counted is None or counted.status == UserFileStatus.FAILED:
        return None
    return counted.processing_attempts


def end_user_file_pickup(
    db_session: Session, user_file_id: UUID, pickup: int | None, status: UserFileStatus
) -> bool:
    """Set the status after a pickup, unless the file is being deleted or a pickup
    after `pickup` (its `processing_attempts`) started. The later pickup then
    decides. Returns whether the status was set.

    `pickup` is None when the error came before the count. The next pickup takes the
    file then, and another worker can have it already. Only a file that the caller
    claimed as INDEXING gets the status, because no pickup finds it again."""
    ended = db_session.scalar(
        update(UserFile)
        .where(
            UserFile.id == user_file_id,
            UserFile.status != UserFileStatus.DELETING,
            (
                UserFile.status == UserFileStatus.INDEXING
                if pickup is None
                else UserFile.processing_attempts == pickup
            ),
        )
        .values(status=status)
        .returning(UserFile.id)
    )
    db_session.commit()
    return ended is not None


def return_user_file_pickup(
    db_session: Session, user_file_id: UUID, pickup: int, max_age: timedelta
) -> bool:
    """End `pickup` without counting it, for a file that was uploaded less than
    `max_age` ago. Returns whether it did. A delete or a later pickup wins, as in
    `end_user_file_pickup`. A pickup returns only its own number, so the pickups
    that ended with a dead worker stay counted."""
    returned = db_session.scalar(
        update(UserFile)
        .where(
            UserFile.id == user_file_id,
            UserFile.status.in_([UserFileStatus.PROCESSING, UserFileStatus.INDEXING]),
            UserFile.processing_attempts == pickup,
            UserFile.created_at > func.now() - max_age,
        )
        .values(
            status=UserFileStatus.PROCESSING,
            processing_attempts=UserFile.processing_attempts - 1,
        )
        .returning(UserFile.id)
        .execution_options(synchronize_session=False)
    )
    db_session.commit()
    return returned is not None


def get_user_file_processing_info(
    file_ids: list[UUID], db_session: Session
) -> dict[str, tuple[int, UserFileStatus]]:
    """Read token counts and processing status without loading ORM relationships."""
    if not file_ids:
        return {}
    rows = db_session.execute(
        select(UserFile.id, UserFile.token_count, UserFile.status).where(
            UserFile.id.in_(file_ids)
        )
    )
    return {str(file_id): (tokens or 0, status) for file_id, tokens, status in rows}


def prepare_chat_file_inputs(
    descriptors: list[FileDescriptor], db_session: Session
) -> list[ChatFileInput]:
    """Capture processing status before reading attachment content."""
    # The lookup uses the canonical UUID string; clients may send other forms.
    canonical_ids: dict[str, str] = {}
    for descriptor in descriptors:
        raw_id = descriptor.get("user_file_id")
        if raw_id:
            try:
                canonical_ids[raw_id] = str(UUID(raw_id))
            except ValueError:
                logger.warning("Invalid user-file ID: %s", raw_id)
    metadata = get_user_file_processing_info(
        [UUID(canonical) for canonical in canonical_ids.values()], db_session
    )
    inputs: list[ChatFileInput] = []
    for descriptor in descriptors:
        tokens, status = metadata.get(
            canonical_ids.get(descriptor.get("user_file_id") or "", ""),
            (0, UserFileStatus.COMPLETED),
        )
        inputs.append(
            ChatFileInput(
                descriptor=descriptor,
                token_count=tokens,
                content_pending=status
                in (UserFileStatus.PROCESSING, UserFileStatus.INDEXING),
                indexed=status != UserFileStatus.SKIPPED,
            )
        )
    return inputs


def fetch_recent_user_files(db_session: Session, user_id: UUID) -> list[UserFile]:
    """The user's usable files, most recently accessed first."""
    return (
        db_session.query(UserFile)
        .filter(UserFile.user_id == user_id)
        .filter(UserFile.status != UserFileStatus.FAILED)
        .filter(UserFile.status != UserFileStatus.DELETING)
        # Incognito uploads live only inside their session, never in recents.
        .filter(UserFile.incognito.is_(False))
        .order_by(UserFile.last_accessed_at.desc())
        .all()
    )


def claim_next_processing_user_file__no_commit(db_session: Session) -> UUID | None:
    """Lock the oldest PROCESSING file and move it to INDEXING. The caller's
    commit releases the row lock. Returns None when no file is eligible."""
    file_id = db_session.execute(
        select(UserFile.id)
        .where(UserFile.status == UserFileStatus.PROCESSING)
        .order_by(UserFile.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if file_id is None:
        return None

    db_session.execute(
        update(UserFile)
        .where(UserFile.id == file_id)
        .values(status=UserFileStatus.INDEXING)
    )
    return file_id


def lock_next_deleting_user_file_id(
    db_session: Session, exclude_ids: set[UUID] | None = None
) -> UUID | None:
    """Lock the oldest DELETING file that is not in exclude_ids, until the
    caller's transaction ends."""
    stmt = (
        select(UserFile.id)
        .where(UserFile.status == UserFileStatus.DELETING)
        .order_by(UserFile.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if exclude_ids:
        stmt = stmt.where(UserFile.id.notin_(exclude_ids))
    return db_session.execute(stmt).scalar_one_or_none()


def lock_next_sync_user_file_id(
    db_session: Session, exclude_ids: set[UUID] | None = None
) -> UUID | None:
    """Lock the oldest COMPLETED file that needs a project or persona sync and
    is not in exclude_ids, until the caller's transaction ends."""
    stmt = (
        select(UserFile.id)
        .where(
            and_(
                or_(
                    UserFile.needs_project_sync.is_(True),
                    UserFile.needs_persona_sync.is_(True),
                ),
                UserFile.status == UserFileStatus.COMPLETED,
            )
        )
        .order_by(UserFile.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if exclude_ids:
        stmt = stmt.where(UserFile.id.notin_(exclude_ids))
    return db_session.execute(stmt).scalar_one_or_none()


def add_user_file__no_commit(db_session: Session, row: UserFile) -> None:
    db_session.add(row)
