"""The memory tool's commands and past-chat search against real Postgres."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from onyx.configs.constants import MessageType
from onyx.db.chat_search import recent_chat_messages
from onyx.db.enums import IncognitoRecordMode, ScheduledTaskTriggerSource
from onyx.db.memory import (
    MAX_MEMORY_FILE_CHARS,
    MAX_MEMORY_FILES,
    MAX_MEMORY_INDEX_CHARS,
    MEMORY_INDEX_PATH,
    get_memories,
    list_memory_files,
    write_memory_file,
)
from onyx.db.models import ChatSession, ScheduledTask, ScheduledTaskRun, User
from onyx.db.user_preferences import fetch_user_preferences
from onyx.tools.models import MemoryCommand, MemoryRequest, MemoryResult
from onyx.tools.tool_implementations.memory.memory_tool import (
    MemoryToolError,
    run_memory_command,
)
from onyx.tools.tool_implementations.memory.search_chats_tool import search_chats
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.tools.conftest import (
    create_chat,
    memory_content,
)


def _run(
    user_id: UUID,
    command: MemoryCommand,
    path: str | None = None,
    content: str | None = None,
    old_str: str | None = None,
    new_str: str | None = None,
    insert_line: int | None = None,
    new_path: str | None = None,
    view_range: tuple[int, int] | None = None,
    line_numbers: bool = False,
) -> tuple[str, MemoryResult]:
    """The text and the details, without the file hash (which later turns
    read; see test_memory_writers)."""
    text, details = run_memory_command(
        MemoryRequest(
            command=command,
            path=path,
            content=content,
            old_str=old_str,
            new_str=new_str,
            insert_line=insert_line,
            new_path=new_path,
            view_range=view_range,
            line_numbers=line_numbers,
        ),
        user_id,
        None,
        seen=None,
    )
    return text, details.model_copy(update={"hash": None})


def _memory_index(user: User, db_session: Session) -> str | None:
    return get_memories(
        user, fetch_user_preferences(user, db_session), db_session
    ).memory_index


def test_view_lists_files(user: User) -> None:
    assert _run(user.id, "view")[0] == "The user has no memory files yet."

    _run(user.id, "create", "MEMORY.md", "- Keeps bees")
    _run(user.id, "create", "projects/onyx.md", "Ships on Fridays")

    listing, details = _run(user.id, "view")
    lines = listing.splitlines()
    assert [line.split(" ")[0] for line in lines] == ["MEMORY.md", "projects/onyx.md"]
    assert lines[0].startswith("MEMORY.md (12 chars, updated ")
    assert details == MemoryResult(command="view", path=None)
    assert _run(user.id, "view", "projects/onyx.md")[0] == "Ships on Fridays"
    with pytest.raises(MemoryToolError, match="does not exist"):
        _run(user.id, "view", "missing.md")
    _run(user.id, "create", "empty.md", "")
    assert _run(user.id, "view", "empty.md")[0] == "(empty file)"


def test_create_and_append(user: User, db_session: Session) -> None:
    text, details = _run(user.id, "create", "notes.md", "first\n")
    assert text == "Saved notes.md."
    assert details == MemoryResult(command="create", path="notes.md")
    with pytest.raises(MemoryToolError, match="already exists"):
        _run(user.id, "create", "notes.md", "again")
    assert memory_content(user.id, "notes.md", db_session) == "first"

    _run(user.id, "append", "MEMORY.md", "- Keeps bees")
    _, details = _run(user.id, "append", "MEMORY.md", "- Likes tea\n")
    assert details == MemoryResult(command="append", path="MEMORY.md")
    assert memory_content(user.id, "MEMORY.md", db_session) == (
        "- Keeps bees\n- Likes tea"
    )


@pytest.mark.parametrize("blank", ["", "\n\n", "   "])
def test_blank_append_is_rejected(user: User, blank: str) -> None:
    with pytest.raises(MemoryToolError, match="content"):
        _run(user.id, "append", "MEMORY.md", blank)


def test_str_replace(user: User, db_session: Session) -> None:
    _run(user.id, "create", "MEMORY.md", "- Keeps bees\n- Likes tea\n- Likes tea too")

    _, details = _run(user.id, "str_replace", "MEMORY.md", None, "bees", "wasps")
    assert details == MemoryResult(command="str_replace", path="MEMORY.md")
    with pytest.raises(MemoryToolError, match="appears 0 times"):
        _run(user.id, "str_replace", "MEMORY.md", None, "coffee", "x")
    with pytest.raises(MemoryToolError, match="appears 2 times"):
        _run(user.id, "str_replace", "MEMORY.md", None, "Likes tea", "x")

    _, details = _run(user.id, "str_replace", "MEMORY.md", None, "- Keeps wasps", "")
    assert details == MemoryResult(command="str_replace", path="MEMORY.md")
    assert memory_content(user.id, "MEMORY.md", db_session) == (
        "- Likes tea\n- Likes tea too"
    )


@pytest.mark.parametrize(
    "start, old, new, expected",
    [
        (
            "- Préfère le café ☕ [added: 2026-12-03]\n- `code` **bold** | pipe",
            "café ☕",
            "thé 🍵",
            "- Préfère le thé 🍵 [added: 2026-12-03]\n- `code` **bold** | pipe",
        ),
        ("- a\r\n- b", "- a\r\n", "", "- b"),
        ("- a", "- a", "- a", "- a"),
        ("- Uses a.*b regex\n- Uses aXXb", "a.*b", "c", "- Uses c regex\n- Uses aXXb"),
        ("- a\n- b\n- c", "- b", "", "- a\n- c"),
        ("- Likes tea and coffee\n- b", " and coffee", "", "- Likes tea\n- b"),
        ("- a\n- b", "- b", "", "- a"),
    ],
    ids=[
        "unicode_markdown",
        "crlf",
        "same_text",
        "regex_chars",
        "whole_line",
        "end_of_line",
        "last_line",
    ],
)
def test_str_replace_is_literal(
    user: User, db_session: Session, start: str, old: str, new: str, expected: str
) -> None:
    _run(user.id, "create", "MEMORY.md", start)
    assert memory_content(user.id, "MEMORY.md", db_session) == start
    _run(user.id, "str_replace", "MEMORY.md", old_str=old, new_str=new)
    assert memory_content(user.id, "MEMORY.md", db_session) == expected


def test_delete(user: User, db_session: Session) -> None:
    _run(user.id, "create", "old.md", "stale")
    text, details = _run(user.id, "delete", "old.md")
    assert text == "Deleted old.md."
    assert details == MemoryResult(command="delete", path="old.md")
    assert memory_content(user.id, "old.md", db_session) is None
    with pytest.raises(MemoryToolError, match="does not exist"):
        _run(user.id, "delete", "old.md")


def test_emptied_or_deleted_index_loads_empty(user: User, db_session: Session) -> None:
    _run(user.id, "create", "MEMORY.md", "- only")
    _run(user.id, "str_replace", "MEMORY.md", old_str="- only", new_str="")
    assert memory_content(user.id, "MEMORY.md", db_session) == ""
    assert _memory_index(user, db_session) == ""

    _run(user.id, "delete", "MEMORY.md")
    assert _memory_index(user, db_session) == ""
    _run(user.id, "append", "MEMORY.md", "- b")
    assert memory_content(user.id, "MEMORY.md", db_session) == "- b"


@pytest.mark.parametrize(
    "path, start, old, new",
    [
        # The index cap is inclusive.
        (MEMORY_INDEX_PATH, "x" * MAX_MEMORY_INDEX_CHARS, None, "y"),
        (MEMORY_INDEX_PATH, "x" * (MAX_MEMORY_INDEX_CHARS - 1), None, "yy"),
        ("big.md", "x" * MAX_MEMORY_FILE_CHARS, None, "y"),
        (
            MEMORY_INDEX_PATH,
            "- a\n" + "x" * (MAX_MEMORY_INDEX_CHARS - 10),
            "- a",
            "- " + "a" * 50,
        ),
    ],
    ids=["index_full", "index_over_by_one", "topic_file", "replace"],
)
def test_size_limit_leaves_file_unchanged(
    user: User,
    db_session: Session,
    path: str,
    start: str,
    old: str | None,
    new: str,
) -> None:
    _run(user.id, "create", path, start)
    with pytest.raises(MemoryToolError, match="the limit is .*Nothing was saved"):
        if old is None:
            _run(user.id, "append", path, new)
        else:
            _run(user.id, "str_replace", path, old_str=old, new_str=new)
    assert memory_content(user.id, path, db_session) == start


def test_file_count_cap(user: User, db_session: Session) -> None:
    for i in range(MAX_MEMORY_FILES):
        write_memory_file(user.id, f"f{i}.md", "x", None, db_session)
    with pytest.raises(MemoryToolError, match="limit"):
        _run(user.id, "create", "one-more.md", "x")
    _run(user.id, "append", "f0.md", "y")
    assert len(list_memory_files(user.id, db_session)) == MAX_MEMORY_FILES


@pytest.mark.parametrize(
    "path",
    [
        "../x.md",
        "a.txt",
        "a/b/c/d.md",
        "",
        "a" * 118 + ".md",
        ".md",
        "my notes.md",
        "a\\b.md",
        "a/./b.md",
        "a/..b.md",
        "MEMORY.md/",
        "notas/café.md",
        "x" * 300 + "/" + "y" * 300 + ".md",
    ],
)
def test_invalid_paths_are_rejected(user: User, path: str) -> None:
    with pytest.raises(MemoryToolError, match="valid memory path|Give a `path`"):
        _run(user.id, "create", path, "x")


def test_memories_prefix_is_normalized(user: User, db_session: Session) -> None:
    _, details = _run(user.id, "create", "/memories/MEMORY.md", "- Keeps bees")
    assert details.path == MEMORY_INDEX_PATH
    assert memory_content(user.id, MEMORY_INDEX_PATH, db_session) == "- Keeps bees"


def test_users_never_see_each_others_files(
    make_test_user: MakeTestUser, db_session: Session
) -> None:
    owner = make_test_user("memory_owner")
    other = make_test_user("memory_other")
    _run(owner.id, "create", "MEMORY.md", "- Owner secret")

    assert _run(other.id, "view")[0] == "The user has no memory files yet."
    with pytest.raises(MemoryToolError, match="does not exist"):
        _run(other.id, "view", "MEMORY.md")
    _run(other.id, "create", "MEMORY.md", "- Other note")
    assert memory_content(owner.id, "MEMORY.md", db_session) == "- Owner secret"


def test_get_memories_splits_index_from_other_files(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "people/ana.md", "Ana leads design", None, db_session)
    write_memory_file(user.id, MEMORY_INDEX_PATH, "- Keeps bees", None, db_session)
    write_memory_file(user.id, "projects/onyx.md", "Ships Fridays", None, db_session)
    # memory.md is not MEMORY.md, so it is not loaded into every chat.
    _run(user.id, "create", "memory.md", "- Keeps wasps")

    context = get_memories(user, fetch_user_preferences(user, db_session), db_session)
    assert context.user_id == user.id
    assert context.memory_index == "- Keeps bees"
    assert context.memory_files == ("memory.md", "people/ana.md", "projects/onyx.md")


@pytest.mark.parametrize(
    "text",
    [
        "- Prefers short answers [added: 2026-12-03]】【。assistant 代final**Got it.**",
        "- Likes tea<|end|>",
        "- Likes tea �",
    ],
)
def test_leaked_chat_format_is_not_saved(
    user: User, db_session: Session, text: str
) -> None:
    with pytest.raises(MemoryToolError, match="chat-format"):
        _run(user.id, "append", "MEMORY.md", text)
    _run(user.id, "create", "MEMORY.md", "- a")
    with pytest.raises(MemoryToolError, match="chat-format"):
        _run(user.id, "str_replace", "MEMORY.md", old_str="- a", new_str=text)
    assert memory_content(user.id, "MEMORY.md", db_session) == "- a"


def test_search_chats_finds_earlier_messages(
    user: User, make_test_user: MakeTestUser, db_session: Session
) -> None:
    create_chat(
        db_session,
        user.id,
        "I still need to pick up the navy blazer from dry cleaning.",
        (MessageType.ASSISTANT, "Add the pickup to your list so you do not forget."),
        title="Closet cleanup",
    )
    create_chat(db_session, user.id, "My blazer has a stain.", title="Laundry")
    create_chat(
        db_session,
        user.id,
        "The blazer receipt is in my drawer.",
        title="Private",
        incognito=IncognitoRecordMode.USAGE_ONLY,
    )
    deleted = db_session.get(
        ChatSession,
        create_chat(db_session, user.id, "My blazer locker is behind the clock."),
    )
    if deleted is None:
        raise RuntimeError("the chat was just made")
    deleted.deleted = True
    db_session.commit()
    current = create_chat(db_session, user.id, "Which blazer did I leave?", title="Now")
    other = make_test_user("memory_search_other")
    create_chat(
        db_session, other.id, "My blazer is at the dry cleaning shop.", title="Theirs"
    )

    text = search_chats("blazer dry cleaning", user.id, current, 8)
    lines = text.splitlines()
    assert lines[0] == "2 best matches from the user's earlier chats:"
    # Any word can match; the message that matches more words comes first.
    assert '"Closet cleanup" · user: I still need to pick up' in lines[1]
    assert lines[2].endswith('"Laundry" · user: My blazer has a stain.')
    # Incognito, deleted, current and other users' chats never match.
    for hidden in ("receipt", "locker", "Which blazer", "shop"):
        assert hidden not in text

    limited = search_chats("blazer", user.id, current, 1).splitlines()
    assert limited[0].startswith("1 best") and len(limited) == 2
    assert search_chats("kayak", user.id, None, 8).startswith("No earlier chat matches")


@pytest.mark.parametrize(
    "chats, query, text, found",
    [
        # A negated word does not match everything.
        (
            [
                ("Closet", "Pick up the navy blazer from dry cleaning."),
                ("Garden", "Water the tomatoes on Sunday."),
            ],
            "blazer -receipt",
            "tomatoes",
            False,
        ),
        ([("Trips", "We went CAMPING in Yosemite.")], "camp", "Yosemite", True),
        ([("Kayak plans", "Let us meet at noon.")], "kayak", "noon", False),
    ],
    ids=["negated_word", "stemming_and_case", "titles_alone"],
)
def test_search_query_rules(
    user: User,
    db_session: Session,
    chats: list[tuple[str, str]],
    query: str,
    text: str,
    found: bool,
) -> None:
    for title, message in chats:
        create_chat(db_session, user.id, message, title=title)
    assert (text in search_chats(query, user.id, None, 8)) is found


@pytest.mark.parametrize(
    "query",
    [
        'blazer & | ! ( ) : * <-> "',
        '"dry cleaning',
        "'; DROP TABLE chat_message; --",
        "the and of a",
        "🎉",
        "x" * 5_000,
        "OR",
        "-",
    ],
)
def test_odd_queries_never_fail(user: User, db_session: Session, query: str) -> None:
    create_chat(db_session, user.id, "Pick up the navy blazer from dry cleaning.")
    text = search_chats(query, user.id, None, 8)
    assert text.startswith(("No earlier chat matches", "1 best matches"))


def test_long_message_is_excerpted(user: User, db_session: Session) -> None:
    long = (
        ("filler words here. " * 200)
        + "The secret word is pineapple. "
        + ("more filler. " * 200)
    )
    create_chat(db_session, user.id, long)
    text = search_chats("pineapple", user.id, None, 8)
    assert "pineapple" in text
    assert len(text) < 800


def test_view_of_the_memory_folder_lists_files(user: User) -> None:
    _run(user.id, "create", "MEMORY.md", "- Keeps bees")
    for root in ("/memories", "/memories/", "memories"):
        listing, details = _run(user.id, "view", root)
        assert listing.startswith("MEMORY.md (12 chars, updated ")
        assert details == MemoryResult(command="view", path=None)


def test_view_range_and_line_numbers(user: User) -> None:
    _run(user.id, "create", "notes.md", "- a\n- b\n- c")
    assert _run(user.id, "view", "/memories/notes.md", line_numbers=True)[0] == (
        "     1\t- a\n     2\t- b\n     3\t- c"
    )
    assert (
        _run(user.id, "view", "notes.md", view_range=(2, -1), line_numbers=True)[0]
        == "     2\t- b\n     3\t- c"
    )
    assert _run(user.id, "view", "notes.md", view_range=(1, 2))[0] == "- a\n- b"
    with pytest.raises(MemoryToolError, match="has 3 lines"):
        _run(user.id, "view", "notes.md", view_range=(4, -1))


def test_insert(user: User, db_session: Session) -> None:
    _run(user.id, "create", "notes.md", "- b\n- d")
    _run(user.id, "insert", "notes.md", "- a", insert_line=0)
    _run(user.id, "insert", "notes.md", "- c", insert_line=2)
    text, details = _run(
        user.id, "insert", "/memories/notes.md", "- e\n", insert_line=4
    )
    assert text == "Saved notes.md."
    assert details == MemoryResult(command="insert", path="notes.md")
    assert memory_content(user.id, "notes.md", db_session) == "- a\n- b\n- c\n- d\n- e"

    with pytest.raises(MemoryToolError, match="has 5 lines"):
        _run(user.id, "insert", "notes.md", "- f", insert_line=6)
    with pytest.raises(MemoryToolError, match="has 5 lines"):
        _run(user.id, "insert", "notes.md", "- f")
    with pytest.raises(MemoryToolError, match="insert_text"):
        _run(user.id, "insert", "notes.md", "  ", insert_line=0)
    with pytest.raises(MemoryToolError, match="does not exist"):
        _run(user.id, "insert", "missing.md", "- f", insert_line=0)
    assert memory_content(user.id, "notes.md", db_session) == "- a\n- b\n- c\n- d\n- e"


def test_insert_keeps_the_size_limit(user: User, db_session: Session) -> None:
    _run(user.id, "create", "MEMORY.md", "x" * (MAX_MEMORY_INDEX_CHARS - 3))
    with pytest.raises(MemoryToolError, match="limit"):
        _run(user.id, "insert", "MEMORY.md", "- a b", insert_line=1)
    assert memory_content(user.id, "MEMORY.md", db_session) == "x" * (
        MAX_MEMORY_INDEX_CHARS - 3
    )


def test_rename(user: User, db_session: Session) -> None:
    _run(user.id, "create", "travel.md", "- Visited Rome")
    text, details = _run(
        user.id, "rename", "/memories/travel.md", new_path="/memories/trips/italy.md"
    )
    assert text == "Renamed travel.md to trips/italy.md."
    assert details == MemoryResult(command="rename", path="trips/italy.md")
    db_session.expire_all()
    assert [f.path for f in list_memory_files(user.id, db_session)] == [
        "trips/italy.md"
    ]
    assert memory_content(user.id, "trips/italy.md", db_session) == "- Visited Rome"

    _run(user.id, "create", "other.md", "- Other")
    with pytest.raises(MemoryToolError, match="already exists"):
        _run(user.id, "rename", "other.md", new_path="trips/italy.md")
    with pytest.raises(MemoryToolError, match="does not exist"):
        _run(user.id, "rename", "travel.md", new_path="new.md")
    with pytest.raises(MemoryToolError, match="new_path"):
        _run(user.id, "rename", "other.md")
    with pytest.raises(MemoryToolError, match="not a valid memory path"):
        _run(user.id, "rename", "other.md", new_path="../x.md")
    db_session.expire_all()
    assert sorted(f.path for f in list_memory_files(user.id, db_session)) == [
        "other.md",
        "trips/italy.md",
    ]


def test_rename_to_the_index_keeps_its_size_limit(
    user: User, db_session: Session
) -> None:
    _run(user.id, "create", "big.md", "x" * (MAX_MEMORY_INDEX_CHARS + 1))
    with pytest.raises(MemoryToolError, match="limit"):
        _run(user.id, "rename", "big.md", new_path=MEMORY_INDEX_PATH)
    db_session.expire_all()
    assert [f.path for f in list_memory_files(user.id, db_session)] == ["big.md"]


def test_past_chat_search_finds_scheduled_task_runs_but_dreams_do_not(
    user: User, db_session: Session
) -> None:
    """A scheduled task's runs are the user's chats, so search finds them. A
    dream skips them: a run's user message is the task's prompt."""
    run_chat = create_chat(
        db_session,
        user.id,
        "Summarize the oboe reed suppliers.",
        (MessageType.ASSISTANT, "The best oboe reed supplier this week is Reedy Co."),
        title="Weekly reeds",
    )
    task = ScheduledTask(
        user_id=user.id,
        name="Weekly reeds",
        prompt="Summarize the oboe reed suppliers.",
        rrule="FREQ=WEEKLY",
        editor_mode="simple",
    )
    db_session.add(task)
    db_session.flush()
    db_session.add(
        ScheduledTaskRun(
            task_id=task.id,
            chat_session_id=run_chat,
            trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
        )
    )
    db_session.commit()

    assert "Reedy Co" in search_chats("oboe reed supplier", user.id, None, 8)
    since = datetime.now(timezone.utc) - timedelta(days=1)
    dreamed = recent_chat_messages(
        user.id,
        since,
        until=datetime.now(timezone.utc),
        limit=50,
        max_chars=500,
        db_session=db_session,
    )
    assert all(m.chat_session_id != run_chat for m in dreamed)
