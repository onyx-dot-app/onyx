"""The checkout store: which version a chat copied to which sandbox path."""

import contextvars
import threading
from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.library_checkouts import (
    MAX_CHECKOUT_PATH_BYTES,
    Checkout,
    CheckoutChanged,
    CopyOfSave,
    confirm_checkout_write,
    get_checkout,
    move_checkout_after_submit,
    record_checkout,
)
from onyx.db.models import ChatArtifact, ChatSession, LibraryCheckout
from onyx.server.features.sandbox.harness_base import SandboxPathError
from onyx.server.features.sandbox.models import session_workspace
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.library_coedit_helpers import (
    CoeditFile,
    coedit_file,
)

pytestmark = pytest.mark.usefixtures("tenant_context", "initialize_file_store")

_SHA_A = "a" * 64
_SHA_B = "b" * 64
# How long a call must stay blocked to count as waiting on the other session.
_WAIT_SECONDS = 1


@pytest.fixture
def file(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[CoeditFile, None, None]:
    with coedit_file(db_session, make_test_user("library_checkouts")) as created:
        yield created


def _checkout_count(db_session: Session, file: CoeditFile) -> int:
    return (
        db_session.scalar(
            select(func.count())
            .select_from(LibraryCheckout)
            .where(LibraryCheckout.file_id == file.file_id)
        )
        or 0
    )


def test_record_replaces_the_checkout_at_each_spelling_of_a_path(
    db_session: Session, file: CoeditFile
) -> None:
    first = record_checkout(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path="docs/notes.md",
        base_version=1,
        base_sha256=_SHA_A,
    )
    assert first.vm_path == "docs/notes.md"
    assert (first.base_version, first.base_sha256) == (1, _SHA_A)

    absolute = f"{session_workspace(file.chat_id)}/docs/notes.md"
    second = record_checkout(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path=absolute,
        base_version=2,
        base_sha256=_SHA_B,
    )
    assert second.vm_path == "docs/notes.md"
    assert second.updated_at > first.updated_at
    assert _checkout_count(db_session, file) == 1

    for spelling in ("docs/notes.md", "./docs/notes.md", "docs/../docs//notes.md"):
        found = get_checkout(db_session, chat_session_id=file.chat_id, vm_path=spelling)
        assert found == second
    assert (
        get_checkout(db_session, chat_session_id=file.chat_id, vm_path="other.md")
        is None
    )


@pytest.mark.parametrize(
    "bad_path",
    [
        "../notes.md",
        "docs/../../notes.md",
        "/etc/passwd",
        f"{session_workspace(uuid4())}/notes.md",
        ".",
        "",
        "a\x00.md",
        "a\ud800.md",
        "a" * (MAX_CHECKOUT_PATH_BYTES + 1),
        # 2 bytes for each character.
        "é" * (MAX_CHECKOUT_PATH_BYTES // 2 + 1),
    ],
)
def test_a_bad_path_is_rejected_on_write_and_on_lookup(
    db_session: Session, file: CoeditFile, bad_path: str
) -> None:
    with pytest.raises(SandboxPathError):
        record_checkout(
            db_session,
            chat_session_id=file.chat_id,
            file_id=file.file_id,
            vm_path=bad_path,
            base_version=1,
            base_sha256=_SHA_A,
        )
    with pytest.raises(SandboxPathError):
        get_checkout(db_session, chat_session_id=file.chat_id, vm_path=bad_path)
    assert _checkout_count(db_session, file) == 0


def test_the_longest_path_is_stored(db_session: Session, file: CoeditFile) -> None:
    longest = "a" * MAX_CHECKOUT_PATH_BYTES
    assert _record(db_session, file, longest).vm_path == longest


def _record(
    db_session: Session,
    file: CoeditFile,
    vm_path: str,
    *,
    base_version: int = 1,
    base_sha256: str = _SHA_A,
) -> Checkout:
    return record_checkout(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path=vm_path,
        base_version=base_version,
        base_sha256=base_sha256,
    )


def test_a_record_at_a_path_with_a_checkout_replaces_it(
    db_session: Session, file: CoeditFile
) -> None:
    _record(db_session, file, "a.md")
    _record(db_session, file, "b.md")

    def listed_paths() -> list[str]:
        return list(
            db_session.scalars(
                select(LibraryCheckout.vm_path).where(
                    LibraryCheckout.chat_session_id == file.chat_id,
                    LibraryCheckout.file_id == file.file_id,
                )
            )
        )

    assert sorted(listed_paths()) == ["a.md", "b.md"]
    first = get_checkout(db_session, chat_session_id=file.chat_id, vm_path="a.md")
    assert first is not None

    # A record at a path that has a checkout replaces it, with a new generation.
    moved = record_checkout(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path="./a.md",
        base_version=3,
        base_sha256=_SHA_B,
    )
    assert sorted(listed_paths()) == ["a.md", "b.md"]
    assert (moved.base_version, moved.base_sha256) == (3, _SHA_B)
    assert moved.generation > first.generation


def test_a_copy_of_a_different_file_replaces_the_checkout(
    db_session: Session, make_test_user: MakeTestUser, file: CoeditFile
) -> None:
    _record(db_session, file, "a.md")
    with coedit_file(db_session, make_test_user("library_checkouts_other")) as other:
        replaced = record_checkout(
            db_session,
            chat_session_id=file.chat_id,
            file_id=other.file_id,
            vm_path="a.md",
            base_version=1,
            base_sha256=_SHA_B,
        )
        assert (
            get_checkout(db_session, chat_session_id=file.chat_id, vm_path="a.md")
            == replaced
        )
        assert replaced.file_id == other.file_id

        db_session.rollback()


_PATH = "docs/notes.md"


def _state(
    db_session: Session, file: CoeditFile
) -> tuple[int, str, int | None, str | None] | None:
    db_session.expire_all()
    found = get_checkout(db_session, chat_session_id=file.chat_id, vm_path=_PATH)
    if found is None:
        return None
    return (
        found.base_version,
        found.base_sha256,
        found.pending_base_version,
        found.pending_sha256,
    )


def _move(
    db_session: Session,
    file: CoeditFile,
    read: Checkout | None,
    new_sha256: str,
    new_base_version: int = 2,
    submitted_sha256: str = _SHA_A,
    refuse_changed: bool = False,
) -> int | None:
    """The new generation, or None when the row is not the one read."""
    moved = move_checkout_after_submit(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        copy=CopyOfSave(
            stored_path=_PATH,
            read_generation=None if read is None else read.generation,
            refuse_changed=refuse_changed,
            base_version=1,
            submitted_sha256=submitted_sha256,
            new_sha256=new_sha256,
        ),
        new_base_version=new_base_version,
    )
    db_session.commit()
    return moved


def test_a_submit_moves_the_checkout_or_makes_it_pending(
    db_session: Session, file: CoeditFile
) -> None:
    read = _record(db_session, file, _PATH)

    # The copy holds the new bytes: the base moves.
    moved = _move(db_session, file, read, _SHA_A)
    assert moved is not None and moved > read.generation
    assert _state(db_session, file) == (2, _SHA_A, None, None)

    # The copy must get other bytes: the base stays, and the row is pending.
    read = get_checkout(db_session, chat_session_id=file.chat_id, vm_path=_PATH)
    assert read is not None and not read.is_pending
    assert read.generation == moved
    assert _move(db_session, file, read, _SHA_B, new_base_version=3)
    assert _state(db_session, file) == (2, _SHA_A, 3, _SHA_B)
    pending = get_checkout(db_session, chat_session_id=file.chat_id, vm_path=_PATH)
    assert pending is not None and pending.is_pending

    # A confirm needs the pending hash, and it works one time.
    assert not confirm_checkout_write(
        db_session, chat_session_id=file.chat_id, vm_path=_PATH, written_sha256=_SHA_A
    )
    assert _state(db_session, file) == (2, _SHA_A, 3, _SHA_B)
    confirmed = confirm_checkout_write(
        db_session,
        chat_session_id=file.chat_id,
        vm_path="./" + _PATH,
        written_sha256=_SHA_B,
    )
    db_session.commit()
    assert _state(db_session, file) == (3, _SHA_B, None, None)
    after = get_checkout(db_session, chat_session_id=file.chat_id, vm_path=_PATH)
    assert after is not None and confirmed == after.generation > pending.generation
    assert not confirm_checkout_write(
        db_session, chat_session_id=file.chat_id, vm_path=_PATH, written_sha256=_SHA_B
    )
    assert not confirm_checkout_write(
        db_session,
        chat_session_id=file.chat_id,
        vm_path="none.md",
        written_sha256=_SHA_B,
    )
    with pytest.raises(SandboxPathError):
        confirm_checkout_write(
            db_session,
            chat_session_id=file.chat_id,
            vm_path="../x",
            written_sha256=_SHA_B,
        )


def test_a_submit_does_not_move_a_checkout_that_it_did_not_read(
    db_session: Session, file: CoeditFile
) -> None:
    read = _record(db_session, file, _PATH)
    # A new copy of the same version and bytes: only the generation differs.
    again = _record(db_session, file, _PATH)
    assert (again.base_version, again.base_sha256) == (
        read.base_version,
        read.base_sha256,
    )
    before = _state(db_session, file)

    assert not _move(db_session, file, read, _SHA_B)
    assert not _move(db_session, file, read, _SHA_A)
    # The submit read no checkout, and a copy was made during it.
    assert not _move(db_session, file, None, _SHA_B)
    assert _state(db_session, file) == before

    # A row that became pending after the read is not the row that was read.
    assert _move(db_session, file, again, _SHA_B)
    assert not _move(db_session, file, again, _SHA_A)
    assert _state(db_session, file) == (1, _SHA_A, 2, _SHA_B)

    # A submit bound to its read raises, and changes nothing.
    pending = _state(db_session, file)
    with pytest.raises(CheckoutChanged):
        _move(db_session, file, again, _SHA_A, refuse_changed=True)
    db_session.rollback()
    with pytest.raises(CheckoutChanged):
        _move(db_session, file, None, _SHA_A, refuse_changed=True)
    db_session.rollback()
    assert _state(db_session, file) == pending


def test_a_submit_with_no_checkout_makes_one_and_a_new_copy_ends_pending(
    db_session: Session, file: CoeditFile
) -> None:
    # The base is what the submit named; the copy holds the submitted bytes.
    assert _move(db_session, file, None, _SHA_B, new_base_version=4)
    assert _state(db_session, file) == (1, _SHA_A, 4, _SHA_B)

    _record(db_session, file, _PATH, base_version=4, base_sha256=_SHA_B)

    assert _state(db_session, file) == (4, _SHA_B, None, None)
    assert not confirm_checkout_write(
        db_session, chat_session_id=file.chat_id, vm_path=_PATH, written_sha256=_SHA_B
    )


def test_two_sessions_record_one_path(db_session: Session, file: CoeditFile) -> None:
    engine = SqlEngine.get_engine()
    chat_id, file_id = file.chat_id, file.file_id
    errors: list[BaseException] = []

    def second_session_records() -> None:
        try:
            with Session(engine) as session:
                record_checkout(
                    session,
                    chat_session_id=chat_id,
                    file_id=file_id,
                    vm_path="./a.md",
                    base_version=2,
                    base_sha256=_SHA_B,
                )
                session.commit()
        except BaseException as e:
            errors.append(e)

    try:
        with Session(engine) as first_session:
            record_checkout(
                first_session,
                chat_session_id=chat_id,
                file_id=file_id,
                vm_path="a.md",
                base_version=1,
                base_sha256=_SHA_A,
            )
            # The record committed: a different session sees it.
            db_session.rollback()
            assert _checkout_count(db_session, file) == 1
            # As a save does: hold the row of the path.
            first_session.execute(
                select(LibraryCheckout.id)
                .where(LibraryCheckout.chat_session_id == chat_id)
                .with_for_update()
            )
            context = contextvars.copy_context()
            second = threading.Thread(
                target=lambda: context.run(second_session_records)
            )
            second.start()
            second.join(timeout=_WAIT_SECONDS)
            assert second.is_alive(), "the second record did not wait for the first"
            first_session.commit()
            second.join(timeout=10)
            assert not second.is_alive()

        assert errors == []
        db_session.rollback()
        assert _checkout_count(db_session, file) == 1
        found = get_checkout(db_session, chat_session_id=chat_id, vm_path="a.md")
        assert found is not None
        assert (found.base_version, found.base_sha256) == (2, _SHA_B)
    finally:
        db_session.rollback()
        db_session.execute(
            delete(LibraryCheckout).where(LibraryCheckout.chat_session_id == chat_id)
        )
        db_session.commit()


def test_a_chat_delete_keeps_the_checkouts_of_other_chats(
    db_session: Session, file: CoeditFile
) -> None:
    other_chat = ChatSession(
        id=uuid4(), user_id=file.owner.id, persona_id=DEFAULT_PERSONA_ID
    )
    db_session.add(other_chat)
    db_session.flush()
    for chat_id, vm_path in (
        (file.chat_id, "a.md"),
        (file.chat_id, "b.md"),
        (other_chat.id, "a.md"),
    ):
        record_checkout(
            db_session,
            chat_session_id=chat_id,
            file_id=file.file_id,
            vm_path=vm_path,
            base_version=1,
            base_sha256=_SHA_A,
        )

    db_session.execute(delete(ChatSession).where(ChatSession.id == other_chat.id))
    assert _checkout_count(db_session, file) == 2


def test_a_delete_of_the_file_removes_its_checkouts(
    db_session: Session, file: CoeditFile
) -> None:
    record_checkout(
        db_session,
        chat_session_id=file.chat_id,
        file_id=file.file_id,
        vm_path="a.md",
        base_version=1,
        base_sha256=_SHA_A,
    )
    # A savepoint, so the fixture can still delete the stored bytes.
    with db_session.begin_nested() as savepoint:
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == file.file_id))
        assert _checkout_count(db_session, file) == 0
        savepoint.rollback()
