"""The memory functions of each tool family: names, exposure, schemas,
approval gates and refusals that need no database."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation, ToolResult
from onyx.db.enums import IncognitoRecordMode
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.secondary_llm_flows.models import MemoryPlanCommand, RememberPlan
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CodeModeExposure,
    MemoryStepCommand,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import tool_order
from onyx.tools.tool_implementations.code_mode.models import DeferredNamespace
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from onyx.tools.tool_implementations.code_mode.stubs import build_tool_stubs
from onyx.tools.tool_implementations.memory.bio_tool import MEMORY_TOOLS, BioTool
from onyx.tools.tool_implementations.memory.memory_tool import (
    MEMORY_REMOVE_APPROVAL,
    MemoryAppendTool,
    MemoryDeleteTool,
    MemoryListTool,
    MemoryReadTool,
    MemoryRemovals,
    MemoryStrReplaceTool,
    MemoryTool,
    MemoryWriteTool,
    memory_step,
)
from tests.unit.onyx.agents.fakes import FakeModelClient

MODULE = "onyx.tools.tool_implementations.memory"


def _claude_tools(
    removals: MemoryRemovals = "ask", can_read: bool = True
) -> list[Tool]:
    user_id = uuid4()
    return [
        tool(1, user_id, None, removals, can_read, MagicMock())
        for tool in MEMORY_TOOLS[ToolFamily.CLAUDE]
    ]


def _bio(
    removals: MemoryRemovals = "ask", llm: FakeModelClient | None = None
) -> BioTool:
    return BioTool(1, uuid4(), None, removals, True, llm or MagicMock())


def _invoke(tool: Tool, arguments: dict[str, JsonValue]) -> ToolResult:
    """Run a call whose arguments the approval step already prepared."""
    result = tool.run(
        invocation=ToolInvocation(
            call_id="memory",
            arguments=arguments,
            arguments_prepared=True,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        context=ToolContext(),
    )
    assert isinstance(result, ToolResult)
    return result


def test_claude_models_get_one_function_per_memory_operation() -> None:
    tools = _claude_tools()
    assert {
        tool.name: (tool.code_mode_exposure, tool.code_mode_function_name.qualified)
        for tool in tools
    } == {
        "memory_list": (CodeModeExposure.IMMEDIATE, "memory_list"),
        "memory_read": (CodeModeExposure.IMMEDIATE, "memory_read"),
        "memory_write": (CodeModeExposure.IMMEDIATE, "memory_write"),
        "memory_str_replace": (CodeModeExposure.IMMEDIATE, "memory_str_replace"),
        "memory_append": (CodeModeExposure.IMMEDIATE, "memory_append"),
        "memory_delete": (CodeModeExposure.DEFERRED, "memory_delete"),
    }
    stubs = build_tool_stubs(CODE_MODE_SHAPES[ToolFamily.CLAUDE], tools)
    assert stubs.called_names["memory_delete"].endswith("memory_delete")
    assert stubs.deferred_namespaces == (
        DeferredNamespace(
            name="memory",
            description="Delete the user's memory files.",
            functions=("memory_delete",),
        ),
    )
    for name in ("memory_list", "memory_read", "memory_append"):
        assert f"def {name}(" in stubs.listed_text
    assert "def memory_delete(" not in stubs.listed_text
    assert "mcp__" not in stubs.listed_text


def test_openai_models_get_bio_only() -> None:
    assert MEMORY_TOOLS[ToolFamily.OPENAI] == (BioTool,)
    bio = _bio()
    definition = bio.tool_definition()
    assert (bio.name, bio.code_mode_exposure) == ("bio", CodeModeExposure.IMMEDIATE)
    assert definition.strict
    assert definition.parameters["required"] == ["new_information"]
    stubs = build_tool_stubs(CODE_MODE_SHAPES[ToolFamily.OPENAI], [bio])
    assert "bio(" in stubs.listed_text
    assert stubs.deferred_namespaces == ()


def test_claude_schemas_follow_the_trained_shapes() -> None:
    parameters = {
        tool.name: tool.tool_definition().parameters for tool in _claude_tools()
    }
    assert "required" not in parameters["memory_list"]
    list_properties = parameters["memory_list"]["properties"]
    assert isinstance(list_properties, dict)
    assert set(list_properties) == {"path_prefix", "cursor", "include_preview"}
    read_properties = parameters["memory_read"]["properties"]
    assert isinstance(read_properties, dict)
    path = read_properties["path"]
    assert isinstance(path, dict)
    assert parameters["memory_read"]["required"] == ["path"]
    assert path["anyOf"] == [
        {"type": "string"},
        {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20},
    ]
    assert parameters["memory_write"]["required"] == ["path", "content", "if_version"]
    assert parameters["memory_str_replace"]["required"] == [
        "path",
        "old_str",
        "new_str",
        "if_version",
    ]
    assert parameters["memory_append"]["required"] == ["path", "content", "if_version"]
    assert parameters["memory_delete"]["required"] == ["path", "if_version"]


@pytest.mark.parametrize(
    "removals, gated",
    [
        ("ask", {"memory_write", "memory_str_replace", "memory_delete"}),
        ("allow", set()),
        ("refuse", set()),
    ],
)
def test_only_functions_that_can_remove_entries_wait_for_approval(
    removals: MemoryRemovals, gated: set[str]
) -> None:
    tools = [*_claude_tools(removals), _bio(removals)]
    assert {tool.name for tool in tools if tool.approval is not None} == (
        gated | {"bio"} if gated else set()
    )
    assert all(tool.approval in (None, MEMORY_REMOVE_APPROVAL) for tool in tools)


@pytest.mark.parametrize(
    "tool, arguments",
    [
        (MemoryListTool, {}),
        (MemoryReadTool, {"path": "MEMORY.md"}),
    ],
)
def test_reading_is_refused_when_memories_are_not_read(
    tool: type[MemoryTool], arguments: dict[str, JsonValue]
) -> None:
    result = _invoke(tool(1, uuid4(), None, "ask", False, MagicMock()), arguments)
    assert result.is_error
    assert "turned off reading memories" in result.text


@pytest.mark.parametrize(
    "tool, arguments",
    [
        (MemoryWriteTool, {"path": "a.md", "content": "- a", "if_version": "new"}),
        (
            MemoryStrReplaceTool,
            {"path": "a.md", "old_str": "- a", "new_str": "- b", "if_version": "x"},
        ),
        (MemoryAppendTool, {"path": "a.md", "content": "- a", "if_version": "new"}),
        (MemoryDeleteTool, {"path": "a.md", "if_version": "x"}),
    ],
)
def test_changes_are_refused_in_incognito(
    tool: type[MemoryTool],
    arguments: dict[str, JsonValue],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    change = MagicMock()
    monkeypatch.setattr(f"{MODULE}.memory_tool.change_memory", change)
    monkeypatch.setattr(
        f"{MODULE}.memory_tool.get_current_incognito_record_mode",
        lambda: IncognitoRecordMode.USAGE_ONLY,
    )
    result = _invoke(tool(1, uuid4(), None, "ask", True, MagicMock()), arguments)
    assert result.is_error
    assert "incognito" in result.text
    change.assert_not_called()


def test_bio_in_incognito_plans_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    planner = MagicMock()
    monkeypatch.setattr(f"{MODULE}.bio_tool.plan_memory_changes", planner)
    monkeypatch.setattr(
        f"{MODULE}.bio_tool.get_current_incognito_record_mode",
        lambda: IncognitoRecordMode.USAGE_ONLY,
    )
    with pytest.raises(ToolCallException, match="incognito"):
        _bio().prepare_arguments(
            "call-1",
            {"new_information": "The user keeps bees"},
            CancellationSignal(),
            run_id=None,
        )
    planner.assert_not_called()


def _planned(plan: RememberPlan) -> dict[str, JsonValue]:
    return {
        "new_information": "Forget my old phone",
        "plan": plan.model_dump(mode="json"),
    }


def test_bio_asks_only_for_a_plan_that_removes_entries() -> None:
    bio = _bio()
    adds = RememberPlan(
        commands=[MemoryPlanCommand(command="append", path="MEMORY.md", content="- a")]
    )
    assert bio.approval_details(_planned(adds)) is None
    removes = RememberPlan(
        commands=[
            MemoryPlanCommand(
                command="str_replace",
                path="MEMORY.md",
                old_str="- Phone 555-0100",
                new_str="",
            )
        ],
        removes=["- Phone 555-0100"],
    )
    details = bio.approval_details(_planned(removes))
    assert details is not None
    assert details.payload == {
        "remember": "Forget my old phone",
        "remove": ["Phone 555-0100"],
    }
    # Arguments without a plan, as the model sent them, ask nothing.
    assert bio.approval_details({"new_information": "x"}) is None


def test_bio_with_nobody_to_ask_refuses_a_plan_that_removes_entries() -> None:
    result = _invoke(
        _bio("refuse"),
        _planned(
            RememberPlan(
                commands=[
                    MemoryPlanCommand(command="delete", path="projects/phone.md")
                ],
                removes=["- Phone 555-0100"],
            )
        ),
    )
    assert result.is_error
    assert "Nobody can approve" in result.text


@pytest.mark.parametrize(
    "tool, arguments, step",
    [
        (MemoryListTool, {"path_prefix": "/projects"}, ("list", None)),
        (MemoryReadTool, {"path": "/projects/a.md"}, ("read", "projects/a.md")),
        (MemoryReadTool, {"path": ["a.md", "b.md"]}, ("read", None)),
        (MemoryWriteTool, {"path": "/a.md"}, ("write", "a.md")),
        (MemoryStrReplaceTool, {"path": "a.md"}, ("str_replace", "a.md")),
        (MemoryAppendTool, {"path": "MEMORY.md"}, ("append", "MEMORY.md")),
        (MemoryDeleteTool, {"path": "a.md"}, ("delete", "a.md")),
        (BioTool, {"new_information": "x"}, ("remember", None)),
    ],
)
def test_each_function_names_its_memory_step(
    tool: type[MemoryTool],
    arguments: dict[str, JsonValue],
    step: tuple[MemoryStepCommand, str | None],
) -> None:
    assert tool.step(arguments) == step


@pytest.mark.parametrize(
    "arguments, step",
    [
        ({"command": "view", "path": None}, ("view", None)),
        ({"command": "view", "path": "/memories"}, ("view", None)),
        ({"command": "insert", "path": "/memories/a.md"}, ("insert", "a.md")),
        (
            {"command": "rename", "old_path": "a.md", "new_path": "/memories/b.md"},
            ("rename", "b.md"),
        ),
        ({"command": "move"}, None),
    ],
)
def test_saved_calls_of_the_single_memory_tool_name_their_step(
    arguments: dict[str, JsonValue],
    step: tuple[MemoryStepCommand, str | None] | None,
) -> None:
    """Saved chats hold the single `memory` tool in either shape."""
    assert memory_step(arguments) == step


def test_a_plan_is_made_once_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """The arguments that the approval step sees carry the plan, and a call
    that runs with them plans nothing again."""
    planner = MagicMock(return_value=[])
    monkeypatch.setattr(f"{MODULE}.bio_tool.plan_memory_changes", planner)
    monkeypatch.setattr(f"{MODULE}.bio_tool.list_memory_files", lambda *_: [])
    monkeypatch.setattr(
        f"{MODULE}.bio_tool.get_session_with_current_tenant", MagicMock()
    )
    bio = _bio()
    prepared = bio.prepare_arguments(
        "call-1",
        {"new_information": "The user keeps bees"},
        CancellationSignal(),
        run_id=None,
    )
    assert planner.call_count == 1
    result = bio.run(
        ToolInvocation(
            call_id="call-1",
            arguments=prepared,
            arguments_prepared=True,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )
    assert isinstance(result, ToolResult) and not result.is_error
    assert planner.call_count == 1


def test_claude_memory_functions_keep_the_trained_order() -> None:
    """The model reads them in the order of the trained shape, whatever the
    order of their names."""
    tools = sorted(_claude_tools(), key=tool_order)
    assert [tool.name for tool in tools] == [
        "memory_list",
        "memory_read",
        "memory_write",
        "memory_str_replace",
        "memory_append",
        "memory_delete",
    ]
