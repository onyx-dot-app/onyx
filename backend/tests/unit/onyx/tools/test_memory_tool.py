"""The memory functions of each tool family: names, exposure, schemas and
refusals that need no database."""

from datetime import datetime, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import JsonValue
from pydantic_monty import Monty

from onyx.agents.tools import ToolInvocation, ToolResult
from onyx.db.enums import IncognitoRecordMode
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.utils import check_number_of_tokens
from onyx.secondary_llm_flows.memory_dreaming import memory_prompt_text
from onyx.server.query_and_chat.streaming_models import MemoryToolDelta
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CodeModeExposure,
    MemoryCommand,
    MemoryRequest,
    MemoryResult,
    MemoryStepCommand,
    ToolContext,
)
from onyx.tools.ordering import tool_order
from onyx.tools.tool_implementations.code_mode.models import DeferredNamespace
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from onyx.tools.tool_implementations.code_mode.stubs import build_tool_stubs
from onyx.tools.tool_implementations.memory.bio_tool import MEMORY_TOOLS, BioTool
from onyx.tools.tool_implementations.memory.memory_tool import (
    READING_OFF_CHANGE_MESSAGE,
    MemoryAppendTool,
    MemoryDeleteTool,
    MemoryListTool,
    MemoryReadTool,
    MemoryStrReplaceTool,
    MemoryTool,
    MemoryToolError,
    MemoryWriteTool,
    check_memory_change,
    memory_step,
)
from tests.unit.onyx.agents.fakes import FakeModelClient

MODULE = "onyx.tools.tool_implementations.memory"


def _claude_tools(can_read: bool = True) -> list[Tool]:
    user_id = uuid4()
    return [
        tool(1, user_id, None, can_read, MagicMock())
        for tool in MEMORY_TOOLS[ToolFamily.CLAUDE]
    ]


def _bio(llm: FakeModelClient | MagicMock | None = None) -> BioTool:
    return BioTool(1, uuid4(), None, True, llm or MagicMock())


def _invoke(tool: Tool, arguments: dict[str, JsonValue]) -> ToolResult:
    result = tool.run(
        invocation=ToolInvocation(
            call_id="memory",
            arguments=arguments,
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
    # A change to existing text needs its version; an addition needs none.
    assert parameters["memory_write"]["required"] == ["path", "content"]
    assert parameters["memory_str_replace"]["required"] == [
        "path",
        "old_str",
        "new_str",
        "if_version",
    ]
    assert parameters["memory_append"]["required"] == ["path", "content"]
    assert parameters["memory_delete"]["required"] == ["path", "if_version"]


def test_no_memory_function_waits_for_approval() -> None:
    assert all(tool.approval is None for tool in [*_claude_tools(), _bio()])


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
    result = _invoke(tool(1, uuid4(), None, False, MagicMock()), arguments)
    assert result.is_error
    assert "turned off reading memories" in result.text
    # Appending needs no version with reading off, and the model learns how.
    assert "memory_append" in result.text
    assert "needs no if_version" in result.text


def test_bio_with_reading_off_says_why_nothing_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A forget request with reading off plans nothing; the model must not
    tell the user that the memory did not exist."""
    monkeypatch.setattr(
        f"{MODULE}.bio_tool.plan_memory_changes", MagicMock(return_value=[])
    )
    monkeypatch.setattr(f"{MODULE}.bio_tool.list_memory_files", lambda *_: [])
    monkeypatch.setattr(
        f"{MODULE}.bio_tool.get_session_with_current_tenant", MagicMock()
    )
    bio = BioTool(1, uuid4(), None, False, MagicMock())
    result = _invoke(bio, {"new_information": "Forget that I live in Portland"})
    assert result.is_error
    assert READING_OFF_CHANGE_MESSAGE in result.text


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
    result = _invoke(tool(1, uuid4(), None, True, MagicMock()), arguments)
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
    result = _invoke(_bio(), {"new_information": "Forget my old phone"})
    assert result.is_error
    assert "incognito" in result.text
    planner.assert_not_called()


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


def _memory_file(path: str, text: str) -> MagicMock:
    return MagicMock(path=path, memory_text=text, updated_at=datetime.now(timezone.utc))


@pytest.mark.parametrize(
    "max_input_tokens, whole_file_shown", [(200_000, True), (8_000, False)]
)
def test_bio_plans_when_it_runs_with_memory_that_fits_the_model(
    monkeypatch: pytest.MonkeyPatch, max_input_tokens: int, whole_file_shown: bool
) -> None:
    """The plan is made in the run, so no approval step prepares it, and
    the planner reads only the memory that fits the model's input."""
    planner = MagicMock(return_value=[])
    monkeypatch.setattr(f"{MODULE}.bio_tool.plan_memory_changes", planner)
    topic = "\n".join(f"- Fact {n} about the user's projects" for n in range(1_000))
    monkeypatch.setattr(
        f"{MODULE}.bio_tool.list_memory_files",
        lambda *_: [_memory_file("projects/all.md", topic)],
    )
    monkeypatch.setattr(
        f"{MODULE}.bio_tool.get_session_with_current_tenant", MagicMock()
    )
    llm = MagicMock()
    llm.config.max_input_tokens = max_input_tokens
    bio = _bio(llm)
    assert not bio.prepares_arguments
    result = _invoke(bio, {"new_information": "The user keeps bees"})
    assert not result.is_error
    planner.assert_called_once()
    memory = planner.call_args.args[1]
    assert (topic in memory) is whole_file_shown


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


def test_a_program_passes_the_version_it_read_to_each_change() -> None:
    """The versions that memory_read and memory_write return are str, so
    the programs that pass them on type-check."""
    stubs = build_tool_stubs(CODE_MODE_SHAPES[ToolFamily.CLAUDE], _claude_tools())
    code = (
        "memory = await tools.memory_read(path='/MEMORY.md')\n"
        "version = memory['files'][0]['version']\n"
        "saved = await tools.memory_append(path='/MEMORY.md', content='- a', "
        "if_version=version)\n"
        "saved = await tools.memory_write(path='/MEMORY.md', content='- b', "
        "if_version=saved['version'])\n"
        "await tools.memory_str_replace(path='/MEMORY.md', old_str='- b', "
        "new_str='- c', if_version=saved['version'])\n"
        "await tools.memory_delete(path='/MEMORY.md', if_version=version)\n"
    )
    with (
        Monty(min_processes=1, max_processes=1) as pool,
        pool.checkout(
            type_check=True,
            type_check_stubs=stubs.program_text(code),
            type_check_format="concise",
        ) as session,
    ):
        assert session.feed_start(code) is not None


def test_a_bio_call_that_changes_nothing_reports_no_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        f"{MODULE}.bio_tool.plan_memory_changes", MagicMock(return_value=[])
    )
    monkeypatch.setattr(f"{MODULE}.bio_tool.list_memory_files", lambda *_: [])
    monkeypatch.setattr(
        f"{MODULE}.bio_tool.get_session_with_current_tenant", MagicMock()
    )
    llm = MagicMock()
    llm.config.max_input_tokens = 200_000
    result = _invoke(_bio(llm), {"new_information": "The user lives in Portland"})
    assert isinstance(result.details, MemoryResult)
    assert result.details.changed is False
    assert MemoryToolDelta.from_details(result.details).changed is False


def test_a_saved_memory_result_without_a_change_report_streams_none() -> None:
    """The web then counts it by its command, as before."""
    saved = MemoryResult.model_validate(
        {"type": "memory_file_result", "command": "write", "path": "a.md"}
    )
    assert MemoryToolDelta.from_details(saved).changed is None


_EXISTING = "- Lives in Berlin"


@pytest.mark.parametrize(
    "command, current, can_read, refusal",
    [
        # An addition overwrites nothing, so it needs no version.
        ("append", _EXISTING, True, None),
        ("write", None, True, None),
        ("create", None, True, None),
        # A change to existing text needs the version it was made against.
        ("write", _EXISTING, True, "needs if_version"),
        ("str_replace", _EXISTING, True, "needs if_version"),
        ("delete", _EXISTING, True, "needs if_version"),
        # With reading off the model has no versions: only additions pass.
        ("append", _EXISTING, False, None),
        ("write", None, False, None),
        ("write", _EXISTING, False, READING_OFF_CHANGE_MESSAGE),
        ("str_replace", _EXISTING, False, READING_OFF_CHANGE_MESSAGE),
        ("delete", _EXISTING, False, READING_OFF_CHANGE_MESSAGE),
    ],
)
def test_only_a_change_to_existing_text_needs_its_version(
    command: MemoryCommand, current: str | None, can_read: bool, refusal: str | None
) -> None:
    request = MemoryRequest(command=command, path="MEMORY.md")
    if refusal is None:
        check_memory_change(request, "MEMORY.md", current, can_read)
        return
    with pytest.raises(MemoryToolError, match=refusal):
        check_memory_change(request, "MEMORY.md", current, can_read)


# About one token per character, so the old estimate of four characters per
# token let this file into an 8K model's input.
_CJK_TOPIC = "\n".join("- 用户喜欢在周末去山里徒步和露营" for _ in range(400))


@pytest.mark.parametrize(
    "max_tokens, shown", [(20_000, True), (2_700, False)], ids=["fits", "overflows"]
)
def test_memory_for_a_planner_fits_its_token_room_in_any_language(
    max_tokens: int, shown: bool
) -> None:
    """bio and the daily memory pass both pick files with this."""
    assert len(_CJK_TOPIC) < max_tokens * 4
    files = [
        _memory_file("MEMORY.md", "- 喜欢喝茶"),
        _memory_file("hobbies/hiking.md", _CJK_TOPIC),
    ]
    memory, listed = memory_prompt_text(files, {}, max_tokens)
    assert (_CJK_TOPIC in memory) is shown
    assert listed == ([] if shown else ["hobbies/hiking.md"])
    assert check_number_of_tokens(memory) <= max_tokens
