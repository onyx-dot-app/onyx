"""Saved memory calls replay as the change they made."""

import pytest
from pydantic import JsonValue, TypeAdapter

from onyx.db.models import StoredToolResult, ToolCall
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.session_loading import (
    _saved_memory_delta,
    create_memory_packets,
)
from onyx.server.query_and_chat.streaming_models import (
    MemoryToolDelta,
    MemoryToolStart,
    SectionEnd,
)
from onyx.tools.models import LegacyMemoryResult, MemoryResult
from onyx.tools.tool_implementations.code_mode.models import CodeModeCallDetails


def _call(arguments: dict[str, JsonValue], response: str) -> ToolCall:
    return ToolCall(tool_call_arguments=arguments, legacy_response=response)


@pytest.mark.parametrize(
    "arguments, expected",
    [
        (
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Likes coffee",
                "new_str": "- Likes tea",
            },
            MemoryToolDelta(
                command="str_replace",
                path="MEMORY.md",
                removed="- Likes coffee",
                added="- Likes tea",
            ),
        ),
        (
            {"command": "str_replace", "path": "MEMORY.md", "old_str": "- Old"},
            MemoryToolDelta(command="str_replace", path="MEMORY.md", removed="- Old"),
        ),
        (
            {"command": "append", "path": "notes.md", "content": "- Keeps bees"},
            MemoryToolDelta(command="append", path="notes.md", added="- Keeps bees"),
        ),
        ({"command": "view", "path": None}, MemoryToolDelta(command="view")),
        (
            {"memory": "Keeps bees"},
            MemoryToolDelta(command="append", path="MEMORY.md", added="Keeps bees"),
        ),
        ({"command": "move", "path": "MEMORY.md"}, None),
        # Calls in the Claude shape, with /memories paths.
        (
            {"command": "create", "path": "/memories/a.md", "file_text": "- a"},
            MemoryToolDelta(command="create", path="a.md", added="- a"),
        ),
        (
            {
                "command": "insert",
                "path": "/memories/a.md",
                "insert_line": 0,
                "insert_text": "- b",
            },
            MemoryToolDelta(command="insert", path="a.md", added="- b"),
        ),
        (
            {
                "command": "rename",
                "old_path": "/memories/a.md",
                "new_path": "/memories/b.md",
            },
            MemoryToolDelta(command="rename", path="b.md"),
        ),
    ],
)
def test_saved_arguments_rebuild_the_delta(
    arguments: dict[str, JsonValue], expected: MemoryToolDelta | None
) -> None:
    assert _saved_memory_delta(_call(arguments, "Saved MEMORY.md.")) == expected


@pytest.mark.parametrize(
    "response, delta",
    [
        ("Error: MEMORY.md would be 4,100 characters; the limit is 4,000.", None),
        (
            "Saved MEMORY.md.",
            MemoryToolDelta(command="append", path="MEMORY.md", added="- x"),
        ),
    ],
)
def test_delta_packet_sits_between_start_and_end(
    response: str, delta: MemoryToolDelta | None
) -> None:
    call = _call({"command": "append", "path": "MEMORY.md", "content": "- x"}, response)
    assert _saved_memory_delta(call) == delta
    packets = create_memory_packets(delta, turn_index=3, tab_index=1)
    objects = [packet.obj for packet in packets]
    assert isinstance(objects[0], MemoryToolStart)
    assert isinstance(objects[-1], SectionEnd)
    assert objects[1:-1] == ([] if delta is None else [delta])
    assert all(
        packet.placement == Placement(turn_index=3, tab_index=1) for packet in packets
    )


def test_saved_details_replay_a_deleted_files_text() -> None:
    """A delete's arguments name no text; the saved result keeps it."""
    call = _call({"command": "delete", "path": "pets.md"}, "Deleted pets.md.")
    call.result = StoredToolResult(
        tool_call_id="call-1",
        tool_name="memory",
        content="Deleted pets.md.",
        details=MemoryResult(command="delete", path="pets.md", removed="- Has a cat"),
    )
    assert _saved_memory_delta(call) == MemoryToolDelta(
        command="delete", path="pets.md", removed="- Has a cat"
    )


def test_a_saved_program_with_a_call_of_the_earlier_memory_tool_loads() -> None:
    saved = {"type": "memory_result", "memory_text": "Likes tea", "operation": "add"}
    assert isinstance(
        TypeAdapter(CodeModeCallDetails).validate_python(saved), LegacyMemoryResult
    )


def test_a_call_of_the_earlier_tool_replays_what_it_saved() -> None:
    call = _call(
        {"memory": "likes tea"},
        '{"memory_text": "Prefers tea", "operation": "update", "memory_id": 3}',
    )
    assert _saved_memory_delta(call) == MemoryToolDelta(
        command="str_replace", path="MEMORY.md", added="Prefers tea"
    )


def test_a_saved_result_of_the_earlier_tool_replays_what_it_saved() -> None:
    call = _call({"memory": "likes tea"}, "")
    call.result = StoredToolResult.model_validate(
        {
            "tool_call_id": "call-1",
            "tool_name": "add_memory",
            "content": "",
            "details": {
                "type": "memory_result",
                "memory_text": "Prefers tea",
                "operation": "add",
                "memory_id": 3,
                "index": None,
            },
        }
    )
    assert _saved_memory_delta(call) == MemoryToolDelta(
        command="append", path="MEMORY.md", added="Prefers tea"
    )
