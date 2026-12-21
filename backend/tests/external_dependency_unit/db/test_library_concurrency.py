"""Library races between sessions: a user delete against a new My files
root, and a folder delete against a new folder and a save into it."""

import contextvars
import threading
from collections.abc import Callable
from uuid import UUID

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.db import library_delete
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.library_folders import create_folder
from onyx.db.library_locks import lock_folder
from onyx.db.library_roots import ensure_my_files_root, get_or_create_my_files_root
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import ChatArtifact, LibraryFolder, User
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


def test_folder_delete_and_a_save_into_a_new_child(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A child folder commits after the delete reads the subtree, and a save
    into it holds its lock during the delete's empty check. The delete
    waits for the save, sees the file and deletes nothing."""
    user = make_test_user("library_race_folder_delete")
    root_id = get_or_create_my_files_root(db_session, user.id).id
    root = db_session.get(LibraryFolder, root_id)
    assert root is not None
    parent = create_folder(db_session, parent=root, name="Old", actor_id=user.id)
    db_session.commit()
    parent_id = parent.id
    engine = SqlEngine.get_engine()
    saved = threading.Event()
    child_ids: list[UUID] = []
    file_ids: list[UUID] = []
    save_errors: list[BaseException] = []

    def save_into(child_id: UUID) -> None:
        try:
            with Session(engine) as session:
                lock_folder(session, child_id)
                artifact = ChatArtifact(
                    folder_id=child_id,
                    root_id=root_id,
                    ancestor_ids=[root_id, parent_id, child_id],
                    name="late.pdf",
                )
                session.add(artifact)
                session.flush()
                file_ids.append(artifact.id)
                saved.set()
                # Hold the lock while the delete runs its empty check.
                threading.Event().wait(_WAIT_SECONDS)
                session.commit()
        except BaseException as e:
            save_errors.append(e)
            saved.set()

    real_subtree = library_delete._subtree_folder_ids
    savers: list[threading.Thread] = []

    def read_then_race(session: Session, items: list[LibraryItemRef]) -> list[UUID]:
        folder_ids = real_subtree(session, items)
        if not savers:
            with Session(engine) as creator:
                held = creator.get(LibraryFolder, parent_id)
                assert held is not None
                child = create_folder(
                    creator, parent=held, name="New", actor_id=user.id
                )
                creator.commit()
                child_ids.append(child.id)
            savers.append(_start(lambda: save_into(child_ids[0])))
            assert saved.wait(timeout=10)
        return folder_ids

    monkeypatch.setattr(library_delete, "_subtree_folder_ids", read_then_race)

    try:
        with get_session_with_current_tenant() as delete_session:
            deleted = library_delete._delete_folders_if_empty(
                delete_session, [LibraryItemRef(kind=ItemKind.FOLDER, id=parent_id)]
            )
        savers[0].join(timeout=10)
        assert not savers[0].is_alive()
        assert save_errors == []

        assert not deleted
        db_session.expire_all()
        artifact = db_session.get(ChatArtifact, file_ids[0])
        assert artifact is not None
        assert artifact.folder_id == child_ids[0]
        assert db_session.get(LibraryFolder, parent_id) is not None
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.root_id == root_id))
        db_session.execute(delete(LibraryFolder).where(LibraryFolder.id == root_id))
        db_session.commit()
