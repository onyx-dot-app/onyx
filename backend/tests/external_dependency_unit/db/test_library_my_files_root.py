"""Concurrent get-or-create calls for a user's My files root create one row."""

import threading
from uuid import UUID

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.library_roots import MY_FILES_ROOT_NAME, get_or_create_my_files_root
from onyx.db.models import LibraryFolder
from tests.external_dependency_unit.conftest import MakeTestUser

pytestmark = pytest.mark.usefixtures("tenant_context")


def _root_count(db_session: Session, user_id: UUID) -> int:
    return (
        db_session.scalar(
            select(func.count())
            .select_from(LibraryFolder)
            .where(LibraryFolder.owner_user_id == user_id)
        )
        or 0
    )


def test_two_concurrent_sessions_get_one_root(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user_id = make_test_user("library_root_race").id
    engine = SqlEngine.get_engine()
    second_result: list[UUID] = []
    second_errors: list[BaseException] = []

    try:
        with Session(engine) as session_a:
            root_a = get_or_create_my_files_root(session_a, user_id)

            def create_second() -> None:
                try:
                    with Session(engine) as session_b:
                        root_b = get_or_create_my_files_root(session_b, user_id)
                        second_result.append(root_b.id)
                        session_b.commit()
                except BaseException as e:
                    second_errors.append(e)

            waiter = threading.Thread(target=create_second)
            waiter.start()
            waiter.join(timeout=1)
            assert waiter.is_alive(), "the second call did not wait for the first"
            session_a.commit()
            root_a_id = root_a.id
            waiter.join(timeout=10)
            assert not waiter.is_alive()

        assert second_errors == []
        assert second_result == [root_a_id]
        assert _root_count(db_session, user_id) == 1

        root = db_session.get(LibraryFolder, root_a_id)
        assert root is not None
        assert root.root_id == root.id
        assert root.parent_id is None
        assert root.ancestor_ids == []
        assert root.name == MY_FILES_ROOT_NAME

        # A later call returns the same row.
        again = get_or_create_my_files_root(db_session, user_id)
        db_session.commit()
        assert again.id == root_a_id
        assert _root_count(db_session, user_id) == 1
    finally:
        db_session.rollback()
        db_session.execute(
            delete(LibraryFolder).where(LibraryFolder.owner_user_id == user_id)
        )
        db_session.commit()
