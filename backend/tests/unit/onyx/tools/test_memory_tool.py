"""MemoryTool approval cards, refusals, and outcomes that are final before
serialization."""

from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.models import (
    ExecutionStatus,
    RunState,
    RunStatus,
    StepRecord,
    ToolExecutionRecord,
)
from onyx.agents.tools import ToolInvocation, ToolResult
from onyx.chat.presentation import project_response
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import AssistantMessage, ToolCall, ToolResultMessage
from onyx.tools.models import MemoryRequest, MemoryResult, ToolContext
from onyx.tools.tool_implementations.memory.memory_tool import (
    MEMORY_REMOVE_APPROVAL,
    MemoryRemovals,
    MemoryTool,
    MemoryToolError,
    saved_memory_request,
)

MODULE = "onyx.tools.tool_implementations.memory.memory_tool"

KEEPS: list[dict[str, JsonValue]] = [
    {"command": "create", "path": "MEMORY.md", "content": "- a"},
    {"command": "append", "path": "MEMORY.md", "content": "- a"},
    {"command": "view", "path": "MEMORY.md"},
    # An update replaces one entry with one entry.
    {
        "command": "str_replace",
        "path": "MEMORY.md",
        "old_str": "- On payments",
        "new_str": "- On growth",
    },
    # Unreadable arguments ask nothing.
    {"command": "rename"},
]
REMOVES: list[tuple[dict[str, JsonValue], dict[str, JsonValue]]] = [
    (
        {"command": "delete", "path": "projects/billing.md"},
        # The card lists the entries the delete removes.
        {"delete file": "projects/billing.md", "remove": ["- Ships Fridays"]},
    ),
    (
        {
            "command": "str_replace",
            "path": "MEMORY.md",
            "old_str": "- a",
            "new_str": "",
        },
        {"file": "MEMORY.md", "remove": ["- a"]},
    ),
    # Seven entries replaced by one, as a model did to make room.
    (
        {
            "command": "str_replace",
            "path": "MEMORY.md",
            "old_str": "\n".join(f"- fact {i}" for i in range(7)),
            "new_str": "- Prefers metric units",
        },
        {
            "file": "MEMORY.md",
            "remove": [f"- fact {i}" for i in range(7)],
            "replace with": ["- Prefers metric units"],
        },
    ),
]


def _tool(
    removals: MemoryRemovals = "ask",
    user_id: UUID | None = None,
    chat_session_id: UUID | None = None,
    tool_family: ToolFamily = ToolFamily.OPENAI,
) -> MemoryTool:
    return MemoryTool(
        tool_id=1,
        user_id=user_id or uuid4(),
        chat_session_id=chat_session_id,
        removals=removals,
        tool_family=tool_family,
    )


def _invoke(
    tool: MemoryTool,
    arguments: dict[str, JsonValue],
    context: ToolContext | None = None,
) -> ToolResult:
    result = tool.run(
        invocation=ToolInvocation(
            call_id="memory",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        context=context or ToolContext(),
    )
    assert isinstance(result, ToolResult)
    return result


@pytest.fixture()
def run_command(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    run_command = MagicMock()
    monkeypatch.setattr(f"{MODULE}.run_memory_command", run_command)
    return run_command


@pytest.mark.parametrize("arguments", KEEPS)
def test_adds_and_updates_need_no_approval(arguments: dict[str, JsonValue]) -> None:
    assert _tool().approval_details(arguments) is None


@pytest.mark.parametrize("arguments, payload", REMOVES)
def test_removals_ask_for_approval(
    arguments: dict[str, JsonValue],
    payload: dict[str, JsonValue],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        MemoryTool, "_entries_of", lambda _self, _path: ["- Ships Fridays"]
    )
    tool = _tool()
    assert tool.approval == MEMORY_REMOVE_APPROVAL
    details = tool.approval_details(arguments)
    assert details is not None
    assert details.display_name == "Remove from memory"
    assert details.payload == payload


def test_turn_without_asking_runs_removals_without_a_gate() -> None:
    assert _tool("allow").approval is None


@pytest.mark.parametrize("arguments", [row[0] for row in REMOVES])
def test_turn_with_nobody_to_ask_refuses_removals(
    run_command: MagicMock, arguments: dict[str, JsonValue]
) -> None:
    tool = _tool("refuse")
    assert tool.approval is None
    assert _invoke(tool, arguments).is_error
    run_command.assert_not_called()


def test_view_is_refused_when_memories_are_not_read(run_command: MagicMock) -> None:
    result = _invoke(
        _tool("allow"),
        {"command": "view", "path": "MEMORY.md"},
        ToolContext(inject_memories_in_prompt=False),
    )
    assert result.is_error
    run_command.assert_not_called()


_SAVED = MemoryResult(command="append", path="MEMORY.md", added="- Prefers tea")
_VIEWED = MemoryResult(command="view", path="MEMORY.md")


@pytest.mark.parametrize(
    "outcome", ["saved", "incognito", "incognito_view", "rejected", "failed"]
)
def test_memory_outcome_is_final_before_serialization(
    outcome: str, run_command: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    view = outcome == "incognito_view"
    run_command.return_value = (
        ("- Prefers tea", _VIEWED) if view else ("Saved MEMORY.md.", _SAVED)
    )
    if outcome == "rejected":
        run_command.side_effect = MemoryToolError("MEMORY.md is too long.")
    elif outcome == "failed":
        run_command.side_effect = RuntimeError("storage unavailable")
    monkeypatch.setattr(
        f"{MODULE}.get_current_incognito_record_mode",
        lambda: "incognito" if outcome.startswith("incognito") else None,
    )
    user_id, chat_session_id = uuid4(), uuid4()
    tool = _tool("allow", user_id, chat_session_id)
    arguments: dict[str, JsonValue] = (
        {"command": "view", "path": "MEMORY.md"}
        if view
        else {"command": "append", "path": "MEMORY.md", "content": "- Prefers tea"}
    )
    result = _invoke(tool, arguments)
    # An incognito chat can still view memory.
    assert result.is_error is (outcome not in ("saved", "incognito_view"))
    if outcome == "saved":
        assert result.details == _SAVED
        args = run_command.call_args.args
        assert args[0].command == "append"
        assert args[1:3] == (user_id, chat_session_id)
    elif view:
        assert result.text == "- Prefers tea"
    elif outcome == "failed":
        assert result.text == "Tool failed with error: storage unavailable"
    else:
        assert result.text.startswith("Error:")
    committed = ToolResultMessage(
        tool_call_id="memory-1",
        tool_name="memory",
        content=result.content,
        details=result.details,
        is_error=result.is_error,
    )
    snapshot = RunState(
        run_id="memory-run",
        status=RunStatus.COMPLETE,
        steps=[
            StepRecord(
                message=AssistantMessage(
                    id="memory-run:0",
                    content=[ToolCall(id="memory-1", name="memory", arguments={})],
                ),
                generation_status=ExecutionStatus.COMPLETE,
                tools={
                    "memory-1": ToolExecutionRecord(
                        status=ExecutionStatus.ERROR
                        if result.is_error
                        else ExecutionStatus.COMPLETE,
                        result=committed,
                    )
                },
            )
        ],
    )
    projected = project_response(snapshot, tool_ids={"memory": 1})
    assert projected.tool_calls[0].tool_call_response == result.text
    assert projected.response is not None
    saved_result = projected.response.steps[0].tools["memory-1"].result
    assert saved_result is not None
    assert saved_result.details == result.details
    assert run_command.call_count == (0 if outcome == "incognito" else 1)


def test_claude_models_get_anthropics_memory_tool_schema() -> None:
    definition = _tool(tool_family=ToolFamily.CLAUDE).tool_definition()
    assert definition.name == "memory"
    assert not definition.strict
    assert "/memories/MEMORY.md" in definition.description
    parameters = definition.parameters
    assert parameters["required"] == ["command"]
    properties = parameters["properties"]
    assert isinstance(properties, dict)
    assert properties["command"] == {
        "type": "string",
        "enum": ["view", "create", "str_replace", "insert", "delete", "rename"],
        "description": "The operation to run.",
    }
    # Plain types, as in Anthropic's tool: no null and no defaults.
    for name, kind in {
        "path": "string",
        "file_text": "string",
        "old_str": "string",
        "new_str": "string",
        "insert_line": "integer",
        "insert_text": "string",
        "old_path": "string",
        "new_path": "string",
        "view_range": "array",
    }.items():
        field = properties[name]
        assert isinstance(field, dict)
        assert field["type"] == kind
        assert "default" not in field and "anyOf" not in field


@pytest.mark.parametrize(
    "tool_family, arguments, expected",
    [
        (
            ToolFamily.OPENAI,
            {"command": "create", "path": "MEMORY.md", "content": "- a"},
            MemoryRequest(command="create", path="MEMORY.md", content="- a"),
        ),
        (
            ToolFamily.OPENAI,
            {"command": "append", "path": "MEMORY.md", "content": "- a"},
            MemoryRequest(command="append", path="MEMORY.md", content="- a"),
        ),
        (
            ToolFamily.CLAUDE,
            {"command": "view", "path": "/memories/MEMORY.md", "view_range": [2, -1]},
            MemoryRequest(
                command="view",
                path="/memories/MEMORY.md",
                view_range=(2, -1),
                line_numbers=True,
            ),
        ),
        (
            ToolFamily.CLAUDE,
            {"command": "create", "path": "/memories/a.md", "file_text": "- a"},
            MemoryRequest(command="create", path="/memories/a.md", content="- a"),
        ),
        (
            ToolFamily.CLAUDE,
            {
                "command": "str_replace",
                "path": "/memories/a.md",
                "old_str": "- a",
                "new_str": "- b",
            },
            MemoryRequest(
                command="str_replace",
                path="/memories/a.md",
                old_str="- a",
                new_str="- b",
            ),
        ),
        (
            ToolFamily.CLAUDE,
            {
                "command": "insert",
                "path": "/memories/a.md",
                "insert_line": 0,
                "insert_text": "- b",
            },
            MemoryRequest(
                command="insert", path="/memories/a.md", insert_line=0, content="- b"
            ),
        ),
        (
            ToolFamily.CLAUDE,
            {"command": "delete", "path": "/memories/a.md"},
            MemoryRequest(command="delete", path="/memories/a.md"),
        ),
        (
            ToolFamily.CLAUDE,
            {
                "command": "rename",
                "old_path": "/memories/a.md",
                "new_path": "/memories/b.md",
            },
            MemoryRequest(
                command="rename", path="/memories/a.md", new_path="/memories/b.md"
            ),
        ),
    ],
)
def test_each_shape_gives_one_request(
    tool_family: ToolFamily,
    arguments: dict[str, JsonValue],
    expected: MemoryRequest,
    run_command: MagicMock,
) -> None:
    run_command.return_value = ("Saved.", MemoryResult(command="view", path=None))
    _invoke(_tool("allow", tool_family=tool_family), arguments)
    assert run_command.call_args.args[0] == expected


@pytest.mark.parametrize(
    "arguments",
    [
        {
            "command": "insert",
            "path": "/memories/a.md",
            "insert_line": 1,
            "insert_text": "- b",
        },
        {
            "command": "rename",
            "old_path": "/memories/a.md",
            "new_path": "/memories/b.md",
        },
        {"command": "create", "path": "/memories/a.md", "file_text": "- a"},
    ],
)
def test_claude_inserts_and_renames_need_no_approval(
    arguments: dict[str, JsonValue],
) -> None:
    assert _tool(tool_family=ToolFamily.CLAUDE).approval_details(arguments) is None


def test_claude_removals_ask_for_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        MemoryTool, "_entries_of", lambda _self, _path: ["- Ships Fridays"]
    )
    tool = _tool(tool_family=ToolFamily.CLAUDE)
    deleted = tool.approval_details({"command": "delete", "path": "/memories/a.md"})
    assert deleted is not None
    assert deleted.payload == {
        "delete file": "/memories/a.md",
        "remove": ["- Ships Fridays"],
    }
    # Claude leaves `new_str` out to delete the text.
    replaced = tool.approval_details(
        {"command": "str_replace", "path": "/memories/a.md", "old_str": "- a"}
    )
    assert replaced is not None
    assert replaced.payload == {"file": "/memories/a.md", "remove": ["- a"]}


@pytest.mark.parametrize(
    "arguments, expected",
    [
        (
            {"command": "create", "path": "a.md", "content": "- a"},
            MemoryRequest(command="create", path="a.md", content="- a"),
        ),
        (
            {"command": "create", "path": "/memories/a.md", "file_text": "- a"},
            MemoryRequest(command="create", path="a.md", content="- a"),
        ),
        (
            {"command": "view", "path": "/memories"},
            MemoryRequest(command="view", path=None),
        ),
        (
            {"command": "rename", "old_path": "/memories/a.md", "new_path": "b.md"},
            MemoryRequest(command="rename", path="a.md", new_path="b.md"),
        ),
        ({"command": "move"}, None),
    ],
)
def test_saved_calls_of_either_shape_read_back(
    arguments: dict[str, JsonValue], expected: MemoryRequest | None
) -> None:
    assert saved_memory_request(arguments) == expected
