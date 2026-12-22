"""Memory changes against version tokens, by memory functions that run at
the same time (several chats or agents of one user), with reading off, and
removals, which run without approval and never in incognito."""

import contextvars
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest
from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.db.enums import IncognitoRecordMode
from onyx.db.memory import memory_version, write_memory_file
from onyx.db.models import User
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.memory.memory_tool import (
    READING_OFF_CHANGE_MESSAGE,
    MemoryAppendTool,
    MemoryChangeTool,
    MemoryDeleteTool,
    MemoryStrReplaceTool,
    MemoryWriteTool,
)
from shared_configs.contextvars import CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR
from tests.external_dependency_unit.tools.conftest import memory_content

MEMORY = "- Prefers short answers\n- Lives in Berlin"
VERSION = memory_version(MEMORY)


def _call(
    tool: type[MemoryChangeTool],
    user: User,
    arguments: dict[str, JsonValue],
    *,
    can_read: bool = True,
) -> ToolResult:
    result = tool(1, user.id, None, can_read, MagicMock()).run(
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
    assert "leave out if_version" in result.text


def test_an_append_without_a_version_adds_to_the_file(
    user: User, db_session: Session
) -> None:
    """An addition overwrites nothing, so it needs no version; a change to
    existing text does."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    appended = _call(MemoryAppendTool, user, {"path": "MEMORY.md", "content": "- a"})
    assert not appended.is_error
    made = _call(MemoryWriteTool, user, {"path": "new.md", "content": "- b"})
    assert not made.is_error
    refused = _call(MemoryWriteTool, user, {"path": "MEMORY.md", "content": "- c"})
    assert refused.is_error
    assert "needs if_version" in refused.text
    assert memory_content(user.id, "MEMORY.md", db_session) == f"{MEMORY}\n- a"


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
        assert READING_OFF_CHANGE_MESSAGE in refused.text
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


_REMOVALS = [
    (MemoryDeleteTool, {}),
    (MemoryWriteTool, {"content": "- Prefers short answers"}),
    (MemoryStrReplaceTool, {"old_str": "- Lives in Berlin", "new_str": ""}),
]


@pytest.mark.parametrize("tool, arguments", _REMOVALS)
def test_a_removal_runs_without_approval(
    user: User,
    db_session: Session,
    tool: type[MemoryChangeTool],
    arguments: dict[str, JsonValue],
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    assert tool(1, user.id, None, True, MagicMock()).approval is None
    result = _call(
        tool, user, {"path": "MEMORY.md", "if_version": VERSION, **arguments}
    )
    assert not result.is_error
    assert "Lives in Berlin" not in (
        memory_content(user.id, "MEMORY.md", db_session) or ""
    )


@pytest.mark.parametrize("tool, arguments", _REMOVALS)
def test_a_removal_is_refused_in_incognito(
    user: User,
    db_session: Session,
    tool: type[MemoryChangeTool],
    arguments: dict[str, JsonValue],
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    token = CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.set(
        IncognitoRecordMode.USAGE_ONLY.value
    )
    try:
        result = _call(
            tool, user, {"path": "MEMORY.md", "if_version": VERSION, **arguments}
        )
    finally:
        CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.reset(token)
    assert result.is_error
    assert "incognito" in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY
