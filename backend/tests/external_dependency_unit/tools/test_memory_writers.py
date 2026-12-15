"""Memory changes against version tokens, by memory functions that run at
the same time (several chats or agents of one user), with reading off, and
their removal approval cards."""

import contextvars
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest
from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.db.memory import memory_version, write_memory_file
from onyx.db.models import User
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.memory.memory_tool import (
    MemoryAppendTool,
    MemoryChangeTool,
    MemoryDeleteTool,
    MemoryRemovals,
    MemoryStrReplaceTool,
    MemoryWriteTool,
)
from tests.external_dependency_unit.tools.conftest import memory_content

MEMORY = "- Prefers short answers\n- Lives in Berlin"
VERSION = memory_version(MEMORY)


def _call(
    tool: type[MemoryChangeTool],
    user: User,
    arguments: dict[str, JsonValue],
    *,
    can_read: bool = True,
    removals: MemoryRemovals = "allow",
) -> ToolResult:
    result = tool(1, user.id, None, removals, can_read, MagicMock()).run(
        ToolInvocation(
            call_id="memory",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )
    assert isinstance(result, ToolResult)
    return result


def test_a_change_returns_the_new_version(user: User, db_session: Session) -> None:
    made = _call(
        MemoryWriteTool,
        user,
        {"path": "/MEMORY.md", "content": MEMORY, "if_version": "new"},
    )
    assert json.loads(made.text) == {"path": "/MEMORY.md", "version": VERSION}
    added = _call(
        MemoryAppendTool,
        user,
        {"path": "MEMORY.md", "content": "- Has a cat", "if_version": VERSION},
    )
    new = f"{MEMORY}\n- Has a cat"
    assert json.loads(added.text)["version"] == memory_version(new)
    replaced = _call(
        MemoryStrReplaceTool,
        user,
        {
            "path": "MEMORY.md",
            "old_str": "- Has a cat",
            "new_str": "- Has two cats",
            "if_version": memory_version(new),
        },
    )
    assert not replaced.is_error
    assert memory_content(user.id, "MEMORY.md", db_session) == (
        f"{MEMORY}\n- Has two cats"
    )


@pytest.mark.parametrize(
    "tool, arguments",
    [
        (MemoryWriteTool, {"content": "- Other"}),
        (MemoryAppendTool, {"content": "- Has a cat"}),
    ],
)
def test_new_on_an_existing_file_returns_its_text_and_version(
    user: User,
    db_session: Session,
    tool: type[MemoryChangeTool],
    arguments: dict[str, JsonValue],
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    result = _call(tool, user, {"path": "MEMORY.md", "if_version": "new", **arguments})
    assert result.is_error
    assert "MEMORY.md already exists" in result.text
    assert f"Its current version is {VERSION}" in result.text
    assert result.text.endswith(MEMORY)
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY


@pytest.mark.parametrize(
    "tool, arguments",
    [
        (MemoryWriteTool, {"content": "- Other"}),
        (MemoryAppendTool, {"content": "- Has a cat"}),
        (MemoryStrReplaceTool, {"old_str": "- Lives in Berlin", "new_str": "- Oslo"}),
        (MemoryDeleteTool, {}),
    ],
)
def test_a_stale_version_returns_the_current_text(
    user: User,
    db_session: Session,
    tool: type[MemoryChangeTool],
    arguments: dict[str, JsonValue],
) -> None:
    """Another chat changed the file after this model read it: nothing is
    saved, and the result shows the change it missed."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    current = f"{MEMORY}\n- Moved to Oslo"
    write_memory_file(user.id, "MEMORY.md", current, None, db_session)
    result = _call(
        tool, user, {"path": "MEMORY.md", "if_version": VERSION, **arguments}
    )
    assert result.is_error
    assert f"version {VERSION} is not its current version" in result.text
    assert memory_version(current) in result.text
    assert "- Moved to Oslo" in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == current


def test_a_long_file_conflict_asks_to_read_it_again(
    user: User, db_session: Session
) -> None:
    # Past 9,000 characters.
    long = "- " + "x" * 9_000
    write_memory_file(user.id, "notes.md", long, None, db_session)
    result = _call(
        MemoryAppendTool,
        user,
        {"path": "notes.md", "content": "- a", "if_version": "new"},
    )
    assert result.is_error
    assert memory_version(long) in result.text
    assert "read it again with memory_read" in result.text
    assert "xxxx" not in result.text


def test_a_failed_match_returns_the_current_text(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    result = _call(
        MemoryStrReplaceTool,
        user,
        {
            "path": "MEMORY.md",
            "old_str": "- Lives in Paris",
            "new_str": "- x",
            "if_version": VERSION,
        },
    )
    assert result.is_error
    assert "appears 0 times" in result.text
    assert result.text.endswith(MEMORY)


def test_a_version_for_a_missing_file_says_to_make_it(user: User) -> None:
    result = _call(
        MemoryAppendTool,
        user,
        {"path": "new.md", "content": "- a", "if_version": VERSION},
    )
    assert result.is_error
    assert "pass if_version new" in result.text


def test_with_reading_off_a_model_can_only_add(user: User, db_session: Session) -> None:
    """With reading off, the model never sees a file: it can append to any
    file and make new ones, but not change or delete text, and a refusal
    shows no text."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    appended = _call(
        MemoryAppendTool,
        user,
        {"path": "MEMORY.md", "content": "- Has a cat", "if_version": "new"},
        can_read=False,
    )
    assert not appended.is_error
    made = _call(
        MemoryWriteTool,
        user,
        {"path": "pets.md", "content": "- Cat: Tom", "if_version": "new"},
        can_read=False,
    )
    assert not made.is_error
    own_version = json.loads(appended.text)["version"]
    for tool, arguments in (
        (MemoryWriteTool, {"content": "- Only this"}),
        (MemoryStrReplaceTool, {"old_str": "- Lives in Berlin", "new_str": ""}),
        (MemoryDeleteTool, {}),
    ):
        # Not even with the version of the model's own append.
        refused = _call(
            tool,
            user,
            {"path": "MEMORY.md", "if_version": own_version, **arguments},
            can_read=False,
        )
        assert refused.is_error
        assert "turned off reading memories" in refused.text
        assert "Berlin" not in refused.text
    assert memory_content(user.id, "MEMORY.md", db_session) == f"{MEMORY}\n- Has a cat"


def test_writers_at_the_same_time_lose_no_change(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", "- Start", None, db_session)
    lines = [f"- Fact {i}" for i in range(8)]

    errors: list[str] = []

    def append(line: str) -> None:
        # A version check per append would refuse all but one; these race on
        # the lock only, as appends with reading off do.
        result = _call(
            MemoryAppendTool,
            user,
            {"path": "MEMORY.md", "content": line, "if_version": "new"},
            can_read=False,
        )
        if result.is_error:
            errors.append(result.text)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, append, line) for line in lines
        ]
        for future in futures:
            future.result()

    assert errors == []
    saved = (memory_content(user.id, "MEMORY.md", db_session) or "").splitlines()
    assert sorted(saved) == sorted(["- Start", *lines])


def test_racing_writers_with_the_same_version_lose_no_change(
    user: User, db_session: Session
) -> None:
    """Two chats read the same MEMORY.md and both rewrite a line at once: one
    change lands, the other is refused with the text that includes it."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    edits = [
        ("- Lives in Berlin", "- Lives in Munich"),
        ("- Prefers short answers", "- Prefers long answers"),
    ]

    def replace(index: int) -> ToolResult:
        old, new = edits[index]
        return _call(
            MemoryStrReplaceTool,
            user,
            {
                "path": "MEMORY.md",
                "old_str": old,
                "new_str": new,
                "if_version": VERSION,
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda i: contextvars.copy_context().run(replace, i), [0, 1])
        )

    refused = [r.text for r in results if r.is_error]
    assert len(refused) == 1
    saved = memory_content(user.id, "MEMORY.md", db_session) or ""
    assert ("Munich" in saved) != ("long answers" in saved)
    assert ("Munich" in refused[0]) or ("long answers" in refused[0])


def test_a_file_changed_and_changed_back_accepts_the_change(
    user: User, db_session: Session
) -> None:
    """A version names the text, so a file that another chat changed and
    then restored still matches."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    write_memory_file(user.id, "MEMORY.md", MEMORY + "\n- Has a cat", None, db_session)
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    result = _call(
        MemoryStrReplaceTool,
        user,
        {
            "path": "MEMORY.md",
            "old_str": "- Lives in Berlin",
            "new_str": "- Lives in Munich",
            "if_version": VERSION,
        },
    )
    assert not result.is_error


@pytest.mark.parametrize(
    "tool, arguments, payload",
    [
        (
            MemoryDeleteTool,
            {},
            {
                "delete file": "MEMORY.md",
                "remove": ["Prefers short answers", "Lives in Berlin"],
            },
        ),
        (
            MemoryWriteTool,
            {"content": "- Prefers short answers"},
            {"file": "MEMORY.md", "remove": ["Lives in Berlin"]},
        ),
        (
            MemoryWriteTool,
            {"content": "- Prefers bullet lists"},
            {
                "file": "MEMORY.md",
                "remove": ["Prefers short answers", "Lives in Berlin"],
                "replace with": ["Prefers bullet lists"],
            },
        ),
        (
            MemoryStrReplaceTool,
            {"old_str": "- Lives in Berlin", "new_str": ""},
            {"file": "MEMORY.md", "remove": ["Lives in Berlin"]},
        ),
    ],
)
def test_a_change_that_removes_entries_shows_them_on_its_card(
    user: User,
    db_session: Session,
    tool: type[MemoryChangeTool],
    arguments: dict[str, JsonValue],
    payload: dict[str, JsonValue],
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    gated = tool(1, user.id, None, "ask", True, MagicMock())
    details = gated.approval_details(
        {"path": "MEMORY.md", "if_version": VERSION, **arguments}
    )
    assert details is not None
    assert details.payload == payload
    # A change against another version fails when it runs, so it asks nothing.
    assert (
        gated.approval_details(
            {"path": "MEMORY.md", "if_version": "0" * 12, **arguments}
        )
        is None
    )


@pytest.mark.parametrize(
    "tool, arguments",
    [
        (MemoryWriteTool, {"content": f"{MEMORY}\n- Has a cat"}),
        (
            MemoryWriteTool,
            {"content": "- Prefers short answers\n- Lives in Munich"},
        ),
        (
            MemoryStrReplaceTool,
            {"old_str": "- Lives in Berlin", "new_str": "- Lives in Munich"},
        ),
    ],
)
def test_adds_and_updates_ask_nothing(
    user: User,
    db_session: Session,
    tool: type[MemoryChangeTool],
    arguments: dict[str, JsonValue],
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    gated = tool(1, user.id, None, "ask", True, MagicMock())
    assert (
        gated.approval_details(
            {"path": "MEMORY.md", "if_version": VERSION, **arguments}
        )
        is None
    )


def test_with_nobody_to_ask_a_shrinking_write_is_refused(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    result = _call(
        MemoryWriteTool,
        user,
        {
            "path": "MEMORY.md",
            "content": "- Prefers short answers",
            "if_version": VERSION,
        },
        removals="refuse",
    )
    assert result.is_error
    assert "Nobody can approve" in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY
    grown = _call(
        MemoryWriteTool,
        user,
        {
            "path": "MEMORY.md",
            "content": f"{MEMORY}\n- Has a cat",
            "if_version": VERSION,
        },
        removals="refuse",
    )
    assert not grown.is_error
