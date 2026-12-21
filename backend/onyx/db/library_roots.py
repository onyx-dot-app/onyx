"""The My files root of a user. A leaf module, so db/chat.py can import it."""

from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from onyx.db.models import LibraryFolder
from onyx.db.utils import is_fk_violation
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

MY_FILES_ROOT_NAME = "My files"
_MY_FILES_ROOT_NAMESPACE = UUID("7db0b132-e4af-4568-8557-51a0d707a55e")


def my_files_root_id(user_id: UUID) -> UUID:
    """uuid5 of the owner. Every My files root has this id: only
    `ensure_my_files_root` makes one, and the owner filter
    (library_access.owns_library_item) relies on it."""
    return uuid5(_MY_FILES_ROOT_NAMESPACE, str(user_id))


def ensure_my_files_root(db_session: Session, user_id: UUID) -> UUID:
    """Create the user's My files root if it does not exist, and return its
    id. Does not commit. Migration 1bb6db1c0cfa runs this, so it names its
    columns, and a later library_folder column needs a server default."""
    root_id = my_files_root_id(user_id)
    try:
        db_session.execute(
            insert(LibraryFolder)
            .values(
                id=root_id,
                root_id=root_id,
                parent_id=None,
                ancestor_ids=[],
                owner_user_id=user_id,
                name=MY_FILES_ROOT_NAME,
                created_by_user_id=user_id,
            )
            # No conflict target: the fixed id conflicts on the primary key too.
            .on_conflict_do_nothing()
        )
    except IntegrityError as exc:
        # A concurrent user delete committed first.
        if is_fk_violation(exc, "library_folder_owner_user_id_fkey"):
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "User not found") from exc
        raise
    existing = get_my_files_root_id(db_session, user_id)
    if existing is None:
        raise RuntimeError("Bug: the insert or a concurrent one made the root")
    return existing


def get_or_create_my_files_root(db_session: Session, user_id: UUID) -> LibraryFolder:
    """`ensure_my_files_root`, as the row."""
    root_id = ensure_my_files_root(db_session, user_id)
    return db_session.execute(
        select(LibraryFolder).where(LibraryFolder.id == root_id)
    ).scalar_one()


def get_my_files_root_id(db_session: Session, user_id: UUID) -> UUID | None:
    return db_session.scalar(
        select(LibraryFolder.id).where(
            LibraryFolder.owner_user_id == user_id,
            LibraryFolder.parent_id.is_(None),
        )
    )
