"""Memory writers that run at the same time (several chats or agents of one
user, and the nightly dream)."""

import contextvars
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.db.memory import get_memory_file, memory_hash, write_memory_file
from onyx.db.models import User
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult, ToolResultMessage, UserMessage
from onyx.tools.models import MemoryRequest, MemorySeen, ToolContext
from onyx.tools.tool_implementations.memory.memory_tool import (
    MemoryTool,
    MemoryToolError,
    SeenHashes,
    run_memory_command,
)
from tests.external_dependency_unit.tools.conftest import memory_content

MEMORY = "- Prefers short answers\n- Lives in Berlin"


def _seen(user: User, db_session: Session) -> SeenHashes:
    """What a chat's model sees at the start of a turn: MEMORY.md."""
    db_session.expire_all()
    memory = get_memory_file(user.id, "MEMORY.md", db_session)
    return {"MEMORY.md": {memory_hash(memory.memory_text) if memory else None}}


def _append(
    user: User, line: str, seen: SeenHashes | None, path: str = "MEMORY.md"
) -> str:
    return run_memory_command(
        MemoryRequest(command="append", path=path, content=line),
        user.id,
        None,
        seen,
    )[0]


def _replace(user: User, old: str, new: str, seen: SeenHashes | None) -> str:
    return run_memory_command(
        MemoryRequest(
            command="str_replace", path="MEMORY.md", old_str=old, new_str=new
        ),
        user.id,
        None,
        seen,
    )[0]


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
    seen: SeenHashes = {}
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
        MemoryRequest(command="append", path="MEMORY.md", content="- Has a cat"),
        user.id,
        None,
        {},
        can_read=False,
    )
    with pytest.raises(MemoryToolError) as refused:
        run_memory_command(
            MemoryRequest(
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
    seen: SeenHashes = {}
    run_memory_command(
        MemoryRequest(command="append", path="MEMORY.md", content="- Has a cat"),
        user.id,
        None,
        seen,
        can_read=False,
    )
    with pytest.raises(MemoryToolError):
        run_memory_command(
            MemoryRequest(command="delete", path="MEMORY.md"),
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


def test_racing_writers_with_the_same_view_lose_no_change(
    user: User, db_session: Session
) -> None:
    """Two chats saw the same MEMORY.md and both rewrite a line at once: one
    write lands, the other is refused with the text that includes it."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    views = [_seen(user, db_session), _seen(user, db_session)]
    edits = [
        ("- Lives in Berlin", "- Lives in Munich"),
        ("- Prefers short answers", "- Prefers long answers"),
    ]

    def write(index: int) -> str:
        old, new = edits[index]
        try:
            return _replace(user, old, new, views[index])
        except MemoryToolError as error:
            return f"refused: {error}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda i: contextvars.copy_context().run(write, i), [0, 1])
        )

    refused = [r for r in results if r.startswith("refused")]
    assert len(refused) == 1
    saved = memory_content(user.id, "MEMORY.md", db_session) or ""
    # The refusal shows the other chat's change, so a retry keeps it.
    assert ("Munich" in saved) != ("long answers" in saved)
    assert ("Munich" in refused[0]) or ("long answers" in refused[0])


def test_a_file_changed_and_changed_back_accepts_the_write(
    user: User, db_session: Session
) -> None:
    """The check compares text, so a file another chat changed and then
    restored still matches what the model saw."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    chat = _seen(user, db_session)
    write_memory_file(user.id, "MEMORY.md", MEMORY + "\n- Has a cat", None, db_session)
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    _replace(user, "- Lives in Berlin", "- Lives in Munich", chat)
    assert "Munich" in (memory_content(user.id, "MEMORY.md", db_session) or "")


def test_an_approved_removal_runs_in_an_agent_rebuilt_after_the_pause(
    user: User, db_session: Session
) -> None:
    """A removal waits for approval, and the turn resumes in a rebuilt agent
    that holds no record of the files its model read."""
    write_memory_file(
        user.id, "hobbies.md", "- Keeps bees\n- Likes tea", None, db_session
    )
    tool = MemoryTool(
        tool_id=0,
        user_id=user.id,
        chat_session_id=None,
        removals="ask",
        tool_family=ToolFamily.OPENAI,
    )

    def run(**arguments: str) -> bool:
        invocation = ToolInvocation(
            call_id="call",
            arguments={"path": "hobbies.md", **arguments},
            cancellation=MagicMock(),
            update=MagicMock(),
        )
        return tool._run(invocation, ToolContext()).is_error

    # An update the user did not approve still needs a read first.
    assert run(command="str_replace", old_str="- Likes tea", new_str="- Likes coffee")
    assert not run(command="str_replace", old_str="- Keeps bees\n", new_str="")
    assert memory_content(user.id, "hobbies.md", db_session) == "- Likes tea"


def test_a_refusal_counts_as_read_only_from_the_models_next_step(
    user: User, db_session: Session
) -> None:
    """The model reads a refusal after its step ends, so the other calls it
    wrote in that step cannot pass on text it has not seen."""
    write_memory_file(user.id, "pets.md", "- Has a cat", None, db_session)
    tool = MemoryTool(
        tool_id=0,
        user_id=user.id,
        chat_session_id=None,
        removals="allow",
        tool_family=ToolFamily.OPENAI,
    )
    context = ToolContext()

    def run(step: int, **arguments: str) -> bool:
        invocation = ToolInvocation(
            call_id="call",
            arguments={"path": "pets.md", **arguments},
            cancellation=MagicMock(),
            update=MagicMock(),
            messages=[UserMessage(content="Hi")] * step,
        )
        return tool._run(invocation, context).is_error

    assert run(1, command="append", content="- Has a dog")
    assert run(1, command="delete")
    assert memory_content(user.id, "pets.md", db_session) == "- Has a cat"
    # The next step saw the refusal's text.
    assert not run(3, command="append", content="- Has a dog")
    assert memory_content(user.id, "pets.md", db_session) == "- Has a cat\n- Has a dog"


@pytest.mark.parametrize("changed_during_wait", [False, True])
def test_an_approved_delete_runs_only_on_the_entries_the_user_saw(
    user: User,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    changed_during_wait: bool,
) -> None:
    write_memory_file(user.id, "pets.md", "- Has a cat", None, db_session)
    tool = MemoryTool(
        tool_id=0,
        user_id=user.id,
        chat_session_id=uuid4(),
        removals="ask",
        tool_family=ToolFamily.OPENAI,
    )
    card = tool.approval_details({"command": "delete", "path": "pets.md"})
    assert card is not None
    assert isinstance(card.payload, dict)
    assert card.payload["remove"] == ["- Has a cat"]
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.memory.memory_tool.approved_card_in_chat",
        lambda *_args: card.payload,
    )
    if changed_during_wait:
        # Another chat adds a fact while the delete waits for approval.
        _append(user, "- Has a dog", None, path="pets.md")
    invocation = ToolInvocation(
        call_id="call",
        arguments={"command": "delete", "path": "pets.md"},
        cancellation=MagicMock(),
        update=MagicMock(),
    )
    result = tool._run(invocation, ToolContext())
    assert result.is_error is changed_during_wait
    remaining = memory_content(user.id, "pets.md", db_session)
    assert remaining == ("- Has a cat\n- Has a dog" if changed_during_wait else None)


@pytest.mark.parametrize("read_last_turn", [True, False])
def test_a_new_turn_can_write_a_file_its_chat_read_in_an_earlier_turn(
    user: User, db_session: Session, read_last_turn: bool
) -> None:
    """Each turn builds a new agent. The earlier read is in the model's view,
    so the first write of the new turn is not refused."""
    write_memory_file(user.id, "music.md", "- Plays cello", None, db_session)

    def turn(**arguments: str) -> tuple[bool, ToolResultMessage]:
        tool = MemoryTool(
            tool_id=0,
            user_id=user.id,
            chat_session_id=None,
            removals="allow",
            tool_family=ToolFamily.CLAUDE,
        )
        invocation = ToolInvocation(
            call_id="call",
            arguments={"path": "/memories/music.md", **arguments},
            cancellation=MagicMock(),
            update=MagicMock(),
            messages=history,
        )
        result = tool._run(invocation, ToolContext())
        recorded = ToolResultMessage(
            content=result.content,
            details=result.details,
            is_error=result.is_error,
            tool_call_id="call",
            tool_name="memory",
        )
        return result.is_error, recorded

    history: list[ToolResultMessage | UserMessage] = [UserMessage(content="Hi")]
    if read_last_turn:
        _, read = turn(command="view")
        history.append(read)
    failed, _ = turn(command="insert", insert_line="1", insert_text="- Likes Bach")
    assert failed is not read_last_turn


def test_a_new_turn_can_write_after_a_save_newer_than_its_cached_prompt(
    user: User, db_session: Session
) -> None:
    """A chat keeps the MEMORY.md its first turn loaded. After it saves, the
    next turn's prompt shows the older text and the history the newer; the
    model saw both, so its first write is not refused."""
    write_memory_file(user.id, "MEMORY.md", "- Likes tea", None, db_session)
    prompt_hash = memory_hash("- Likes tea")

    def turn(history: list[ToolResultMessage | UserMessage], line: str) -> ToolResult:
        tool = MemoryTool(
            tool_id=0,
            user_id=user.id,
            chat_session_id=None,
            removals="allow",
            tool_family=ToolFamily.OPENAI,
        )
        context = ToolContext(
            memory_seen=MemorySeen(by_path={"MEMORY.md": {prompt_hash}})
        )
        invocation = ToolInvocation(
            call_id="call",
            arguments={"command": "append", "path": "MEMORY.md", "content": line},
            cancellation=MagicMock(),
            update=MagicMock(),
            messages=history,
        )
        return tool._run(invocation, context)

    history: list[ToolResultMessage | UserMessage] = [UserMessage(content="Hi")]
    first = turn(history, "- Has a cat")
    assert not first.is_error
    history.append(
        ToolResultMessage(
            content=first.content,
            details=first.details,
            tool_call_id="call",
            tool_name="memory",
        )
    )
    assert not turn(history, "- Has a dog").is_error
    assert (
        memory_content(user.id, "MEMORY.md", db_session)
        == "- Likes tea\n- Has a cat\n- Has a dog"
    )
