"""Memory history, undo, and writers that run at the same time (several chats
or agents of one user, and the nightly dream)."""

import contextvars
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.db.enums import FileRevisionSource
from onyx.db.file_revision import MAX_KEPT_REVISIONS
from onyx.db.memory import (
    MAX_MEMORY_FILES,
    MAX_MEMORY_INDEX_CHARS,
    MemoryUndoError,
    edit_memory,
    get_memory_file,
    list_memory_revisions,
    undo_memory_revision,
    write_memory_file,
)
from onyx.db.models import User
from onyx.tools.models import MemoryArguments
from onyx.tools.tool_implementations.memory.memory_tool import (
    MemoryToolError,
    SeenRevisions,
    run_memory_command,
)
from tests.external_dependency_unit.tools.conftest import memory_content

MEMORY = "- Prefers short answers\n- Lives in Berlin"


def _seen(user: User, db_session: Session) -> SeenRevisions:
    """What a chat's model sees at the start of a turn: MEMORY.md."""
    db_session.expire_all()
    memory = get_memory_file(user.id, "MEMORY.md", db_session)
    return {"MEMORY.md": memory.revision if memory else None}


def _append(
    user: User, line: str, seen: SeenRevisions | None, path: str = "MEMORY.md"
) -> str:
    return run_memory_command(
        MemoryArguments(command="append", path=path, content=line),
        user.id,
        None,
        seen,
    )[0]


def _replace(user: User, old: str, new: str, seen: SeenRevisions | None) -> str:
    return run_memory_command(
        MemoryArguments(
            command="str_replace", path="MEMORY.md", old_str=old, new_str=new
        ),
        user.id,
        None,
        seen,
    )[0]


def test_a_chat_write_is_a_revision_the_user_can_undo(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    chat_id = uuid4()
    run_memory_command(
        MemoryArguments(
            command="str_replace",
            path="MEMORY.md",
            old_str="- Lives in Berlin",
            new_str="- Lives in Munich",
        ),
        user.id,
        chat_id,
        _seen(user, db_session),
    )
    [revision] = list_memory_revisions(user.id, db_session)
    assert revision.source == FileRevisionSource.CHAT
    assert revision.chat_session_id == chat_id

    assert undo_memory_revision(user.id, revision.id)
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY
    # Undone once only; the undo is a revision of its own.
    assert not undo_memory_revision(user.id, revision.id)
    assert [r.source for r in list_memory_revisions(user.id, db_session)] == [
        FileRevisionSource.UNDO,
        FileRevisionSource.CHAT,
    ]


def test_undo_keeps_later_changes(user: User, db_session: Session) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    _replace(user, "- Lives in Berlin", "- Lives in Munich", _seen(user, db_session))
    _append(user, "- Has a cat", _seen(user, db_session))
    replace_revision = list_memory_revisions(user.id, db_session)[-1]

    assert undo_memory_revision(user.id, replace_revision.id)
    assert memory_content(user.id, "MEMORY.md", db_session) == (
        "- Prefers short answers\n- Lives in Berlin\n- Has a cat"
    )


def test_undo_refuses_to_go_over_the_size_limit(
    user: User, db_session: Session
) -> None:
    long_entry = "- " + "x" * 2_000
    write_memory_file(user.id, "MEMORY.md", long_entry, None, db_session)
    _replace(user, long_entry, "- short", _seen(user, db_session))
    removal = list_memory_revisions(user.id, db_session)[0]
    _append(user, "- " + "y" * 2_500, _seen(user, db_session))
    before = memory_content(user.id, "MEMORY.md", db_session)

    with pytest.raises(MemoryUndoError):
        undo_memory_revision(user.id, removal.id)
    assert memory_content(user.id, "MEMORY.md", db_session) == before
    assert len(before or "") <= MAX_MEMORY_INDEX_CHARS


def test_undo_refuses_to_revive_an_entry_a_later_change_replaced(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    _replace(user, "- Lives in Berlin", "- Lives in Munich", _seen(user, db_session))
    _replace(user, "- Lives in Munich", "- Lives in Paris", _seen(user, db_session))
    to_munich = list_memory_revisions(user.id, db_session)[-1]
    before = memory_content(user.id, "MEMORY.md", db_session)

    with pytest.raises(MemoryUndoError):
        undo_memory_revision(user.id, to_munich.id)
    assert memory_content(user.id, "MEMORY.md", db_session) == before


def test_undo_refuses_to_revive_a_file_a_later_change_deleted(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "pets.md", "- Has a cat", None, db_session)
    seen: SeenRevisions = {}
    run_memory_command(
        MemoryArguments(command="view", path="pets.md"), user.id, None, seen
    )
    _append(user, "- Has a dog", seen, path="pets.md")
    run_memory_command(
        MemoryArguments(command="delete", path="pets.md"), user.id, None, seen
    )
    add_dog = list_memory_revisions(user.id, db_session)[-1]

    with pytest.raises(MemoryUndoError):
        undo_memory_revision(user.id, add_dog.id)
    assert memory_content(user.id, "pets.md", db_session) is None


def test_undo_refuses_to_revive_a_deleted_file_that_was_created_again(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "pets.md", "- Has a cat", None, db_session)
    with edit_memory(user.id, FileRevisionSource.CHAT, None) as edit:
        del edit.files["pets.md"]
    deletion = list_memory_revisions(user.id, db_session)[0]
    with edit_memory(user.id, FileRevisionSource.CHAT, None) as edit:
        edit.files["pets.md"] = "- Has a dog"

    with pytest.raises(MemoryUndoError):
        undo_memory_revision(user.id, deletion.id)
    assert memory_content(user.id, "pets.md", db_session) == "- Has a dog"


def test_undo_refuses_to_go_over_the_file_limit(
    user: User, db_session: Session
) -> None:
    with edit_memory(user.id, FileRevisionSource.CHAT, None) as edit:
        edit.files["extra.md"] = "- x"
    with edit_memory(user.id, FileRevisionSource.CHAT, None) as edit:
        del edit.files["extra.md"]
    deletion = list_memory_revisions(user.id, db_session)[0]
    with edit_memory(user.id, FileRevisionSource.CHAT, None) as edit:
        for i in range(MAX_MEMORY_FILES):
            edit.files[f"topic-{i}.md"] = "- x"

    with pytest.raises(MemoryUndoError):
        undo_memory_revision(user.id, deletion.id)
    assert memory_content(user.id, "extra.md", db_session) is None


def test_a_write_to_a_file_another_chat_changed_is_refused_with_its_latest_text(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    chat_a = _seen(user, db_session)
    chat_b = _seen(user, db_session)

    _append(user, "- Has a cat", chat_b)
    with pytest.raises(MemoryToolError) as refused:
        _replace(user, "- Lives in Berlin", "- Lives in Munich", chat_a)
    assert "changed since you last read it" in str(refused.value)
    assert "- Has a cat" in str(refused.value)
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY + "\n- Has a cat"

    # The refusal showed chat A the latest text, so the retry succeeds and
    # keeps chat B's change.
    _replace(user, "- Lives in Berlin", "- Lives in Munich", chat_a)
    assert memory_content(user.id, "MEMORY.md", db_session) == (
        "- Prefers short answers\n- Lives in Munich\n- Has a cat"
    )


def test_a_file_the_model_has_not_read_must_be_read_first(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "pets.md", "- Has a cat", None, db_session)
    seen: SeenRevisions = {}
    with pytest.raises(MemoryToolError) as refused:
        _append(user, "- Has a dog", seen, path="pets.md")
    assert "- Has a cat" in str(refused.value)
    _append(user, "- Has a dog", seen, path="pets.md")
    assert memory_content(user.id, "pets.md", db_session) == "- Has a cat\n- Has a dog"
    # A new file has nothing to overwrite.
    _append(user, "- Plays chess", seen, path="hobbies.md")
    # The model saw its own writes.
    _append(user, "- Plays go", seen, path="hobbies.md")
    assert (
        memory_content(user.id, "hobbies.md", db_session) == "- Plays chess\n- Plays go"
    )


def test_with_reading_off_a_model_can_only_append(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    run_memory_command(
        MemoryArguments(command="append", path="MEMORY.md", content="- Has a cat"),
        user.id,
        None,
        {},
        can_read=False,
    )
    with pytest.raises(MemoryToolError) as refused:
        run_memory_command(
            MemoryArguments(
                command="str_replace",
                path="MEMORY.md",
                old_str="- Has a cat",
                new_str="- Has a dog",
            ),
            user.id,
            None,
            {},
            can_read=False,
        )
    # The memory the user hid stays hidden.
    assert "Lives in Berlin" not in str(refused.value)
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY + "\n- Has a cat"


def test_with_reading_off_a_models_own_append_does_not_unlock_edits(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    seen: SeenRevisions = {}
    run_memory_command(
        MemoryArguments(command="append", path="MEMORY.md", content="- Has a cat"),
        user.id,
        None,
        seen,
        can_read=False,
    )
    with pytest.raises(MemoryToolError):
        run_memory_command(
            MemoryArguments(command="delete", path="MEMORY.md"),
            user.id,
            None,
            seen,
            can_read=False,
        )
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY + "\n- Has a cat"


def test_writers_at_the_same_time_lose_no_change(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", "- Start", None, db_session)
    lines = [f"- Fact {i}" for i in range(8)]

    def write(line: str) -> None:
        _append(user, line, None)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, write, line) for line in lines
        ]
        for future in futures:
            future.result()

    saved = (memory_content(user.id, "MEMORY.md", db_session) or "").splitlines()
    assert sorted(saved) == sorted(["- Start", *lines])
    assert len(list_memory_revisions(user.id, db_session)) == len(lines)


def test_only_the_latest_revisions_are_kept(user: User, db_session: Session) -> None:
    for i in range(MAX_KEPT_REVISIONS + 2):
        with edit_memory(user.id, FileRevisionSource.CHAT, None) as edit:
            edit.files["MEMORY.md"] = f"- {i}"
    revisions = list_memory_revisions(user.id, db_session)
    assert len(revisions) == MAX_KEPT_REVISIONS
    assert revisions[0].changes[0]["after"] == f"- {MAX_KEPT_REVISIONS + 1}"
