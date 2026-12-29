"""Library races between sessions: a user delete against a new My files
root, a folder delete against a new folder and a save into it, a chat's hard
delete against a save of its file to the Library, and two saves from one
sandbox path."""

import contextvars
import threading
from collections.abc import Callable
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db import chat as db_chat
from onyx.db import library_delete, library_files
from onyx.db.chat import delete_chat_session, save_chat_artifact
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.library_checkouts import (
    CheckoutChanged,
    CopyOfSave,
    get_checkout,
    move_checkout_after_submit,
)
from onyx.db.library_files import save_chat_file_to_library
from onyx.db.library_folders import create_folder
from onyx.db.library_locks import lock_folder
from onyx.db.library_roots import ensure_my_files_root, get_or_create_my_files_root
from onyx.db.library_types import ItemKind, LibraryItemRef
from onyx.db.models import ChatArtifact, ChatSession, LibraryFolder, User
from onyx.db.users import delete_user_from_db__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.indexing import chat_artifact_index
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
from tests.external_dependency_unit.conftest import (
    MakeTestUser,
    wait_for_lock_waiter,
)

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


def _chat_id(db_session: Session, user: User) -> UUID:
    chat = ChatSession(id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    return chat.id


@pytest.mark.usefixtures("initialize_file_store")
def test_chat_hard_delete_and_a_save_of_its_file_to_the_library(
    db_session: Session,
    make_test_user: MakeTestUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The save starts while the delete removes the file's versions. It waits,
    then finds no file: the Library gets no file without content."""
    user = make_test_user("library_race_chat_delete")
    chat_id = _chat_id(db_session, user)
    artifact_id = save_chat_artifact(
        b"text",
        name="a.md",
        mime_type="text/plain",
        target=ArtifactAtPath(chat_session_id=chat_id, path="/w/a.md"),
        title=None,
        thumbnail=None,
        preview_pdf=None,
    ).artifact_id
    assert artifact_id is not None
    monkeypatch.setattr(
        chat_artifact_index, "delete_chat_artifacts_from_index", lambda _ids: None
    )
    monkeypatch.setattr(library_files, "send_chat_artifact_index_tasks", lambda _ids: 0)
    save_errors: list[BaseException] = []

    def save_to_library() -> None:
        try:
            with Session(SqlEngine.get_engine()) as session:
                actor = session.get_one(User, user.id)
                save_chat_file_to_library(session, actor, artifact_id, None)
        except BaseException as e:
            save_errors.append(e)

    delete_files = db_chat.delete_chat_artifact_files
    savers: list[threading.Thread] = []

    with get_session_with_current_tenant() as delete_session:

        def race_then_delete(file_ids: list[str]) -> None:
            savers.append(_start(save_to_library))
            wait_for_lock_waiter(delete_session)
            delete_files(file_ids)

        monkeypatch.setattr(db_chat, "delete_chat_artifact_files", race_then_delete)
        delete_chat_session(user.id, chat_id, delete_session, hard_delete=True)
    savers[0].join(timeout=10)
    assert not savers[0].is_alive()

    [save_error] = save_errors
    assert isinstance(save_error, OnyxError)
    assert save_error.error_code == OnyxErrorCode.NOT_FOUND
    db_session.expire_all()
    assert db_session.get(ChatArtifact, artifact_id) is None


@pytest.mark.parametrize("refuse_changed", [False, True])
def test_two_saves_from_a_path_without_a_checkout(
    db_session: Session, make_test_user: MakeTestUser, refuse_changed: bool
) -> None:
    """Both saves find no checkout. The second waits for the first, and then
    leaves its checkout: a forced save keeps its version, a strict one stops."""
    user = make_test_user("library_race_checkout")
    chat_id = _chat_id(db_session, user)
    file_ids = [uuid4(), uuid4()]
    db_session.add_all(ChatArtifact(id=file_id) for file_id in file_ids)
    db_session.commit()
    copy = CopyOfSave(
        stored_path="a.md",
        read_generation=None,
        refuse_changed=refuse_changed,
        base_version=1,
        submitted_sha256="a" * 64,
        new_sha256="a" * 64,
    )
    results: list[int | BaseException | None] = []

    def second_save() -> None:
        try:
            with Session(SqlEngine.get_engine()) as session:
                results.append(
                    move_checkout_after_submit(
                        session,
                        chat_session_id=chat_id,
                        file_id=file_ids[1],
                        copy=copy,
                        new_base_version=2,
                    )
                )
                session.commit()
        except BaseException as e:
            results.append(e)

    try:
        with Session(SqlEngine.get_engine()) as first:
            generation = move_checkout_after_submit(
                first,
                chat_session_id=chat_id,
                file_id=file_ids[0],
                copy=copy,
                new_base_version=2,
            )
            second = _start(second_save)
            wait_for_lock_waiter(first)
            first.commit()
        second.join(timeout=10)
        assert not second.is_alive()

        [result] = results
        if refuse_changed:
            assert isinstance(result, CheckoutChanged)
        else:
            assert result is None
        checkout = get_checkout(db_session, chat_session_id=chat_id, vm_path="a.md")
        assert checkout is not None
        assert (checkout.file_id, checkout.generation, checkout.base_version) == (
            file_ids[0],
            generation,
            2,
        )
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id.in_(file_ids)))
        db_session.commit()
