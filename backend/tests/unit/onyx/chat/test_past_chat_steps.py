"""Past-chat calls render as memory steps, live and from saved chats, also the
saved calls of the earlier search_chats tool."""

import pytest
from pydantic import JsonValue

from onyx.chat.renderer import ToolRenderer
from onyx.db.models import StoredToolResult
from onyx.llm.models import ToolCall as ModelToolCall
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    CustomToolDelta,
    MemoryToolDelta,
    MemoryToolStart,
    SectionEnd,
)
from onyx.tools.models import MemoryResult, MemoryStepCommand


@pytest.mark.parametrize(
    "name, arguments, command, query",
    [
        ("search_chats", {"query": "blazer"}, "search_chats", "blazer"),
        ("conversation_search", {"query": "blazer"}, "search_past_chats", "blazer"),
        (
            "personal_context_search",
            {"query": "blazer"},
            "search_personal_context",
            "blazer",
        ),
        ("recent_chats", {"n": 3}, "recent_chats", None),
        ("read_conversation", {"conversation_id": "current"}, "read_chat", None),
    ],
)
def test_a_saved_past_chat_call_replays_as_a_memory_step(
    name: str,
    arguments: dict[str, JsonValue],
    command: MemoryStepCommand,
    query: str | None,
) -> None:
    call = ModelToolCall(id="call", name=name, arguments=arguments)
    stored = StoredToolResult.model_validate(
        {
            "tool_call_id": "call",
            "tool_name": name,
            "content": '{"results": []}',
            "details": MemoryResult(
                command=command, path=None, query=query, changed=False
            ).model_dump(),
        }
    )
    renderer = ToolRenderer(call, Placement(turn_index=0))

    objects = [packet.obj for packet in renderer.start() + renderer.complete(stored)]

    assert objects[0] == MemoryToolStart(command=command, query=query)
    assert (
        MemoryToolDelta(command=command, path=None, query=query, changed=False)
        in objects
    )
    assert isinstance(objects[-1], SectionEnd)
    # The step shows no raw result.
    assert not any(isinstance(obj, CustomToolDelta) for obj in objects)
