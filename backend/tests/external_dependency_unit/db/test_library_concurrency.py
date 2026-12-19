"""A Library race between two sessions: a user delete against a new My files
root."""

import contextvars
import threading
from collections.abc import Callable
from uuid import UUID

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.db import library_delete
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.library_roots import ensure_my_files_root
from onyx.db.models import LibraryFolder, User
from onyx.db.users import delete_user_from_db__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")

# How long a call must stay blocked to count as waiting on the other session.
_WAIT_SECONDS = 1


def _start(target: Callable[[], None]) -> threading.Thread:
    """Run `target` in a thread with this thread's context (the tenant)."""
    context = contextvars.copy_context()
    thread = threading.Thread(target=lambda: context.run(target))
    thread.start()
    return thread


def test_user_delete_and_a_new_my_files_root(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A root create that runs after the delete locks the user's drives
    waits, then fails with NOT_FOUND on the owner key. The delete commits."""
    user = make_test_user("library_race_deleted")
    user_id = user.id
    engine = SqlEngine.get_engine()
    create_errors: list[BaseException] = []

    def create_root() -> None:
        try:
            with Session(engine) as session:
                ensure_my_files_root(session, user_id)
                session.commit()
        except BaseException as e:
            create_errors.append(e)

    lock_user_drives = library_delete.lock_user_drives
    creators: list[threading.Thread] = []

    def lock_then_race(session: Session, owner_id: UUID) -> list[UUID]:
        root_ids = lock_user_drives(session, owner_id)
        creator = _start(create_root)
        creator.join(timeout=_WAIT_SECONDS)
        creators.append(creator)
        return root_ids

    monkeypatch.setattr(library_delete, "lock_user_drives", lock_then_race)

    try:
        delete_user_from_db__no_commit(user, db_session)
        db_session.commit()
        assert len(creators) == 1
        creators[0].join(timeout=10)
        assert not creators[0].is_alive()

        assert len(create_errors) == 1
        create_error = create_errors[0]
        assert isinstance(create_error, OnyxError)
        assert create_error.error_code == OnyxErrorCode.NOT_FOUND
        db_session.expire_all()
        assert db_session.get(User, user_id) is None
        assert (
            db_session.scalars(
                select(LibraryFolder.id).where(LibraryFolder.owner_user_id == user_id)
            ).all()
            == []
        )
    finally:
        db_session.rollback()
        db_session.execute(
            delete(LibraryFolder).where(LibraryFolder.owner_user_id == user_id)
        )
        db_session.commit()
