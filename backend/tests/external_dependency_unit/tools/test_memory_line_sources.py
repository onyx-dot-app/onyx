"""Each memory line links to the chats that taught it."""

from datetime import date, datetime, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session

from onyx.db.chat import delete_chat_session
from onyx.db.memory import list_memory_line_sources, memory_hash, write_memory_file
from onyx.db.models import MemoryLineSource, User
from onyx.tools.models import MemoryRequest
from onyx.tools.tool_implementations.memory.memory_tool import (
    SeenHashes,
    run_memory_command,
)
from tests.external_dependency_unit.tools.conftest import create_chat


def _run(user: User, chat_id: object, **args: str) -> None:
    run_memory_command(MemoryRequest(**args), user.id, chat_id, None)  # ty: ignore[invalid-argument-type]


def _chats(user: User, db_session: Session, line: str) -> list[str | None]:
    db_session.expire_all()
    entries = list_memory_line_sources(user.id, db_session).get("MEMORY.md", [])
    entry = next((e for e in entries if e.line == line), None)
    return [chat.title for chat in entry.chats] if entry else []


def test_a_saved_line_links_to_its_chat(user: User, db_session: Session) -> None:
    chat = create_chat(db_session, user.id, "I keep bees.", title="Bees")
    _run(user, chat, command="append", path="MEMORY.md", content="- Keeps bees")
    assert _chats(user, db_session, "- Keeps bees") == ["Bees"]


def test_a_rewritten_line_keeps_its_sources(user: User, db_session: Session) -> None:
    first = create_chat(db_session, user.id, "I live in Berlin.", title="Move")
    _run(user, first, command="append", path="MEMORY.md", content="- Lives in Berlin")
    # The line was saved a while ago; a rewrite keeps that date.
    db_session.execute(
        update(MemoryLineSource)
        .where(MemoryLineSource.user_id == user.id)
        .values(created_at=datetime(2026, 1, 5, tzinfo=timezone.utc))
    )
    db_session.commit()
    second = create_chat(db_session, user.id, "Now Munich.", title="Update")
    # A change to part of a line.
    _run(
        user,
        second,
        command="str_replace",
        path="MEMORY.md",
        old_str="Berlin",
        new_str="Munich",
    )
    assert _chats(user, db_session, "- Lives in Munich") == ["Move", "Update"]
    assert _chats(user, db_session, "- Lives in Berlin") == []
    [entry] = list_memory_line_sources(user.id, db_session)["MEMORY.md"]
    assert entry.added_at.date() == date(2026, 1, 5)


def test_a_line_added_with_a_rewrite_links_only_to_its_own_chat(
    user: User, db_session: Session
) -> None:
    first = create_chat(db_session, user.id, "I live in Toronto.", title="Move")
    _run(user, first, command="append", path="MEMORY.md", content="- Lives in Toronto")
    second = create_chat(
        db_session, user.id, "Vancouver now; I play cello.", title="Cello"
    )
    _run(
        user,
        second,
        command="str_replace",
        path="MEMORY.md",
        old_str="- Lives in Toronto",
        new_str="- Lives in Vancouver\n- Plays the cello",
    )
    assert _chats(user, db_session, "- Lives in Vancouver") == ["Move", "Cello"]
    assert _chats(user, db_session, "- Plays the cello") == ["Cello"]


def test_a_change_across_two_lines_keeps_both_lines_sources(
    user: User, db_session: Session
) -> None:
    first = create_chat(db_session, user.id, "Berlin, and tea.", title="Intro")
    _run(
        user,
        first,
        command="append",
        path="MEMORY.md",
        content="- Lives in Berlin\n- Likes tea",
    )
    second = create_chat(db_session, user.id, "Munich, and I love tea.", title="Move")
    _run(
        user,
        second,
        command="str_replace",
        path="MEMORY.md",
        old_str="Berlin\n- Likes",
        new_str="Munich\n- Loves",
    )
    assert _chats(user, db_session, "- Lives in Munich") == ["Intro", "Move"]
    assert _chats(user, db_session, "- Loves tea") == ["Intro", "Move"]


def test_a_removed_line_and_a_deleted_chat_lose_their_links(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", "- Start", None, db_session)
    chat = create_chat(db_session, user.id, "Hi", title="Gone")
    _run(user, chat, command="append", path="MEMORY.md", content="- Keeps bees")
    _run(user, chat, command="append", path="MEMORY.md", content="- Has a cat")
    _run(user, chat, command="str_replace", path="MEMORY.md", old_str="- Has a cat")
    db_session.expire_all()
    lines = [e.line for e in list_memory_line_sources(user.id, db_session)["MEMORY.md"]]
    assert lines == ["- Keeps bees"]

    delete_chat_session(user.id, chat, db_session)
    assert _chats(user, db_session, "- Keeps bees") == []


def test_a_shortened_line_keeps_its_sources(user: User, db_session: Session) -> None:
    first = create_chat(db_session, user.id, "I like tea and coffee.", title="Drinks")
    _run(
        user,
        first,
        command="append",
        path="MEMORY.md",
        content="- Likes tea and coffee",
    )
    second = create_chat(db_session, user.id, "I quit coffee.", title="Quit")
    _run(
        user,
        second,
        command="str_replace",
        path="MEMORY.md",
        old_str=" and coffee",
        new_str="",
    )
    assert _chats(user, db_session, "- Likes tea") == ["Drinks", "Quit"]


def test_a_renamed_file_keeps_its_lines_sources(
    user: User, db_session: Session
) -> None:
    taught = create_chat(db_session, user.id, "I visited Rome.", title="Rome")
    _run(user, taught, command="create", path="travel.md", content="- Visited Rome")
    renamed = create_chat(db_session, user.id, "Tidy up.", title="Tidy")
    seen: SeenHashes = {}
    run_memory_command(
        MemoryRequest(command="view", path="travel.md"), user.id, renamed, seen
    )
    run_memory_command(
        MemoryRequest(command="rename", path="travel.md", new_path="trips/italy.md"),
        user.id,
        renamed,
        seen,
    )
    db_session.expire_all()
    sources = list_memory_line_sources(user.id, db_session)
    assert "travel.md" not in sources
    [entry] = sources["trips/italy.md"]
    assert entry.line == "- Visited Rome"
    assert [chat.title for chat in entry.chats] == ["Rome"]
    # The chat saw the rename: the old path gone, the new one with its text.
    assert None in seen["travel.md"]
    assert seen["trips/italy.md"] == {memory_hash("- Visited Rome")}
