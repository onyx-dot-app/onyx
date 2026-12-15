"""Each tool family's past-chat functions: names, arguments, code mode
exposure, stubs and result types."""

import json
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.db.chat_search import _without_cut_markers
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.tools.models import (
    CALL_TOOL_RESULT_RETURNS,
    CallToolResultBuilder,
    CodeModeExposure,
    CodeModeResultKind,
)
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from onyx.tools.tool_implementations.code_mode.stubs import (
    build_tool_stubs,
    program_value,
)
from onyx.tools.tool_implementations.memory.models import (
    PersonalContext,
    PersonalContextMessage,
)
from onyx.tools.tool_implementations.memory.past_chat_tools import (
    PAST_CHAT_TOOLS,
    search_memory,
)


def _tools(family: ToolFamily) -> list:
    return [tool(uuid4(), uuid4(), 1, "UTC") for tool in PAST_CHAT_TOOLS[family]]


def _parameters(family: ToolFamily) -> dict[str, dict[str, JsonValue]]:
    return {tool.name: tool.tool_definition().parameters for tool in _tools(family)}


def test_claude_models_get_the_trained_past_chat_functions() -> None:
    parameters = _parameters(ToolFamily.CLAUDE)

    assert list(parameters) == [
        "conversation_search",
        "recent_chats",
        "read_conversation",
    ]
    search = parameters["conversation_search"]
    search_properties = search["properties"]
    assert isinstance(search_properties, dict)
    assert search["required"] == ["query"]
    assert set(search_properties) == {
        "query",
        "max_results",
        "within_conversation_id",
    }
    assert search_properties["max_results"] == {
        "default": 10,
        "description": "The number of results to return, between 1-10",
        "maximum": 10,
        "minimum": 1,
        "type": "integer",
    }
    recent = parameters["recent_chats"]
    recent_properties = recent["properties"]
    assert isinstance(recent_properties, dict)
    assert "required" not in recent
    assert set(recent_properties) == {"n", "after", "before"}
    n = recent_properties["n"]
    assert isinstance(n, dict)
    assert (n["minimum"], n["maximum"]) == (1, 20)
    read = parameters["read_conversation"]
    read_properties = read["properties"]
    assert isinstance(read_properties, dict)
    assert read["required"] == ["conversation_id"]
    assert set(read_properties) == {"conversation_id", "page_token", "max_turns"}
    max_turns = read_properties["max_turns"]
    assert isinstance(max_turns, dict)
    assert max_turns["maximum"] == 50


def test_openai_models_get_personal_context_search() -> None:
    [tool] = _tools(ToolFamily.OPENAI)
    definition = tool.tool_definition()

    assert definition.name == "personal_context_search"
    assert definition.strict
    assert definition.parameters["required"] == ["query"]
    properties = definition.parameters["properties"]
    assert isinstance(properties, dict)
    assert set(properties) == {"query"}


@pytest.mark.parametrize(
    "family, namespace",
    [(ToolFamily.CLAUDE, "past_chats"), (ToolFamily.OPENAI, "personal_context")],
)
def test_code_mode_defers_each_function_under_its_plain_name(
    family: ToolFamily, namespace: str
) -> None:
    tools = _tools(family)
    stubs = build_tool_stubs(CODE_MODE_SHAPES[family], tools)

    assert all(tool.code_mode_exposure is CodeModeExposure.DEFERRED for tool in tools)
    # A program calls each function by its own name; the namespace only
    # groups them in the namespace list.
    assert sorted(stubs.functions) == sorted(tool.name for tool in tools)
    assert all(function.deferred for function in stubs.functions.values())
    [group] = stubs.deferred_namespaces
    assert group.name == namespace
    assert group.description
    assert sorted(group.functions) == sorted(tool.name for tool in tools)
    for tool in tools:
        assert f"def {tool.name}(" not in stubs.listed_text


def test_claude_functions_name_each_other_by_their_called_names() -> None:
    tools = _tools(ToolFamily.CLAUDE)
    stubs = build_tool_stubs(CODE_MODE_SHAPES[ToolFamily.CLAUDE], tools)
    search = stubs.functions["conversation_search"]

    assert "tools.read_conversation at a page_token" in search.description
    assert "tools.recent_chats" in search.description
    assert "-> ConversationSearchResults" in search.stub
    assert any("page_token: str" in declaration for declaration in search.declarations)


def test_personal_context_search_returns_a_typed_call_tool_result() -> None:
    [tool] = _tools(ToolFamily.OPENAI)
    stubs = build_tool_stubs(CODE_MODE_SHAPES[ToolFamily.OPENAI], [tool])
    function = stubs.functions["personal_context_search"]
    declarations = "\n".join(function.declarations)

    assert "structuredContent: NotRequired[" in declarations
    assert "error: NotRequired[str | None]" in declarations
    # The stub types the top level of an output schema; `returns` names the
    # keys of each message.
    assert "messages: list[dict[str, Any]]" in declarations
    assert "author_role" in (function.result.returns or "")

    found = PersonalContext(
        messages=[PersonalContextMessage(author_role="memory", content="a: b")]
    )
    content = found.model_dump_json()
    structured = found.model_dump(mode="json")
    assert program_value(
        function, ToolResult(content=content, structured_content=structured)
    ) == {
        "content": [{"type": "text", "text": content}],
        "structuredContent": structured,
    }
    # A failed call returns its CallToolResult too, with isError set.
    failed = PersonalContext(error="Too slow", messages=[]).model_dump(mode="json")
    assert program_value(
        function,
        ToolResult(content="Too slow", structured_content=failed, is_error=True),
    ) == {
        "content": [{"type": "text", "text": "Too slow"}],
        "structuredContent": failed,
        "isError": True,
    }
    assert program_value(function, ToolResult(content="Boom", is_error=True)) == {
        "content": [{"type": "text", "text": "Boom"}],
        "isError": True,
    }


def test_search_memory_ranks_lines_by_matched_words() -> None:
    files = [
        ("MEMORY.md", "# Index\n- Keeps bees\n- Took two trips to Kyoto in 2025"),
        ("travel.md", "- Prefers window seats\n- Trip to Kyoto: stayed near Gion"),
    ]

    assert search_memory("the Kyoto trips", files, 10) == [
        ("MEMORY.md", "- Took two trips to Kyoto in 2025"),
        ("travel.md", "- Trip to Kyoto: stayed near Gion"),
    ]
    assert search_memory("kyoto gion trip", files, 1) == [
        ("travel.md", "- Trip to Kyoto: stayed near Gion")
    ]
    assert search_memory("the and of", files, 10) == []
    assert search_memory("kayak", files, 10) == []


@pytest.mark.parametrize(
    "fragment, message, cleaned",
    [
        # A cut left one marker of a pair: the closing one at the start, the
        # opening one at the end.
        (
            "Sparrow** by Mary Doria Russell",
            "Read **The Sparrow** by Mary Doria Russell",
            "Sparrow by Mary Doria Russell",
        ),
        (
            "I recommend **The Spar",
            "I recommend **The Sparrow**",
            "I recommend The Spar",
        ),
        (
            "Mary* by **Peter** Watts",
            "*Not Mary* by **Peter** Watts",
            "Mary by **Peter** Watts",
        ),
        ("ends with `cod", "ends with `code`", "ends with cod"),
        # Code, math, names and links stay verbatim.
        ("2**10 is big", "2**10 is big", "2**10 is big"),
        ("`__init__` and a * b", "`__init__` and a * b", "`__init__` and a * b"),
        ("x = my_var + 1", "x = my_var + 1", "x = my_var + 1"),
        (
            "[Sparrow](https://example.com/a_b)",
            "[Sparrow](https://example.com/a_b)",
            "[Sparrow](https://example.com/a_b)",
        ),
        (
            "**The Sparrow** by *Mary*",
            "**The Sparrow** by *Mary*",
            "**The Sparrow** by *Mary*",
        ),
        # A marker with no pair in the message is text, not a cut.
        (
            "def f(*args, **kwargs):",
            "Use `def f(*args, **kwargs):` here",
            "def f(*args, **kwargs):",
        ),
        (
            "`git restore -- *.py` resets them",
            "Run `git restore -- *.py` resets them",
            "`git restore -- *.py` resets them",
        ),
    ],
)
def test_an_excerpt_loses_only_the_markers_its_cut_left_unpaired(
    fragment: str, message: str, cleaned: str
) -> None:
    assert _without_cut_markers(fragment, message) == cleaned


def test_the_call_tool_result_builder_makes_the_spec_and_each_result() -> None:
    builder = CallToolResultBuilder(PersonalContext)
    value = PersonalContext(error="Too slow", messages=[])

    assert builder.spec.kind is CodeModeResultKind.CALL_TOOL_RESULT
    assert builder.spec.output_schema == PersonalContext.model_json_schema()
    assert builder.spec.returns == CALL_TOOL_RESULT_RETURNS
    result = builder.result(value, is_error=True)
    assert result.is_error
    assert json.loads(result.content) == value.model_dump(mode="json")
    assert result.structured_content == value.model_dump(mode="json")
