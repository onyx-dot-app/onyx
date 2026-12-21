import ast
import inspect
import json
from collections.abc import Iterator
from typing import cast
from uuid import uuid4

import pytest
from pydantic import BaseModel, Field, JsonValue, create_model
from pydantic_monty import Monty, MontyTypingError

from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.prompts.tool_prompts import WEB_SEARCH_DESCRIPTION
from onyx.tools.constants import (
    CHAT_FILES_NAMESPACE,
    LIST_FILES_TOOL_NAME,
    SEND_MESSAGE_TOOL_NAME,
    SKILLS_LIST_TOOL_NAME,
    WEB_SEARCH_TOOL_NAME,
    WRITE_STDIN_TOOL_NAME,
)
from onyx.tools.interface import Tool, tool_definition_from_arguments
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeResultKind,
    CodeModeResultSpec,
)
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    openapi_to_method_specs,
)
from onyx.tools.tool_implementations.api_app.rest_tool import RestTool
from onyx.tools.tool_implementations.code_mode.sandbox import PRELUDE_STUBS
from onyx.tools.tool_implementations.code_mode.shapes import (
    CLAUDE_CODE_MODE,
    CODE_MODE_SHAPES,
    OPENAI_CODE_MODE,
    RUN_TOOL_NAMES,
    WAIT_TOOL_NAMES,
)
from onyx.tools.tool_implementations.code_mode.stubs import (
    MAX_STUB_CHARS,
    ToolStubs,
    build_tool_stubs,
    function_name,
    model_declarations,
    program_value,
    schema_type,
    tool_arguments,
)
from onyx.tools.tool_implementations.code_mode.tool_search import MAX_TOOL_SEARCH_LIMIT
from onyx.tools.tool_implementations.file_reader.file_reader_tool import FileReaderTool
from onyx.tools.tool_implementations.list_files.list_files_tool import ListFilesTool
from onyx.tools.tool_implementations.open_url.open_url_tool import (
    OPEN_URL_SHAPES,
    OPEN_URL_TOOL_NAMES,
)
from onyx.tools.tool_implementations.question.shapes import (
    QUESTION_SHAPES,
    QUESTION_TOOL_NAMES,
)
from onyx.tools.tool_implementations.sandbox.models import LibraryListArguments
from onyx.tools.tool_implementations.sandbox.sandbox_tools import ArtifactTool
from onyx.tools.tool_implementations.sandbox.shapes import (
    SHELL_SHAPES,
    SHELL_TOOL_NAMES,
)
from onyx.tools.tool_implementations.skills.skill_tools import (
    SKILL_READ_SHAPES,
    SKILLS_READ_TOOL_NAMES,
)
from onyx.tools.tool_implementations.subagents.shapes import (
    AGENT_SHAPES,
    SPAWN_TOOL_NAMES,
)
from onyx.tools.tool_implementations.subagents.subagent_tools import (
    InterruptAgentTool,
    ListAgentsTool,
)
from tests.unit.fakes import NO_CREDENTIALS
from tests.unit.onyx.tools.code_mode.fakes import (
    FakeImageGenerationTool,
    FakeMCPTool,
    FakeTool,
    FakeWebSearchTool,
)


def _unused(*_: object) -> ToolResult:
    return ToolResult(content="")


def _full_text(stubs: ToolStubs) -> str:
    """The stub module of a program that names every function."""
    return stubs.program_text(" ".join(stubs.functions))


def _with_deferred(count: int) -> ToolStubs:
    """A listed tool and `count` MCP tools, each with its own result type."""
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"value": {"type": "string"}},
    }
    return build_tool_stubs(
        OPENAI_CODE_MODE,
        [
            FakeTool("listed", _unused),
            *(
                FakeMCPTool(
                    f"remote_{index}",
                    _unused,
                    parameters,
                    output_schema={
                        "type": "object",
                        "properties": {f"field_{index}": {"type": "string"}},
                    },
                )
                for index in range(count)
            ),
        ],
    )


def test_a_program_type_checks_against_only_the_functions_it_names() -> None:
    code = "print(await mcp__acme__remote_3(value='x'))\n"
    stubs = _with_deferred(300)
    text = stubs.program_text(code)
    assert text == _with_deferred(10).program_text(code)
    assert "async def listed(" in text and "async def mcp__acme__remote_3(" in text
    assert "field_3: NotRequired[str]" in text
    assert "remote_4" not in text and "field_4" not in text
    assert PRELUDE_STUBS in text and PRELUDE_STUBS not in stubs.listed_text
    assert "def mcp__acme__remote_5(" in stubs.program_text(
        "await mcp__\uff41cme__remote_5()"
    )


@pytest.mark.parametrize(
    ("tool_name", "expected"),
    [
        ("mcp-server.get-issue", "mcp_server_get_issue"),
        ("3d_render", "tool_3d_render"),
        ("print", "print_tool"),
        ("class", "class_tool"),
        ("json", "json"),
        ("store", "store"),
        ("tool_search", "tool_search"),
        ("tools", "tools"),
        ("TypedDict", "TypedDict_tool"),
        ("SearchResults", "SearchResults"),
    ],
)
def test_function_names_avoid_invalid_and_reserved_names(
    tool_name: str, expected: str
) -> None:
    assert function_name(tool_name) == expected


def test_function_names_avoid_the_declared_result_types() -> None:
    tools = [
        FakeWebSearchTool(_unused),
        FakeTool("SearchResults", _unused),
        FakeTool("SearchResult", _unused),
    ]
    functions = build_tool_stubs(OPENAI_CODE_MODE, tools).functions
    assert functions["SearchResults_tool"].tool.name == "SearchResults"
    assert functions["SearchResult_tool"].tool.name == "SearchResult"


def test_function_names_are_unique_and_sorted() -> None:
    tools = [FakeTool(name, _unused) for name in ["b-tool", "b_tool", "a"]]
    functions = build_tool_stubs(OPENAI_CODE_MODE, tools).functions
    assert list(functions) == ["a", "b_tool", "b_tool_2"]
    assert functions["b_tool"].tool.name == "b-tool"


def test_built_in_like_search_tool_gets_typed_result() -> None:
    stubs = build_tool_stubs(OPENAI_CODE_MODE, [FakeWebSearchTool(_unused)])
    # The stub declares the JSON of the results model: keys it leaves out when
    # empty are NotRequired, and field descriptions become docstrings.
    assert "class SearchResult(TypedDict):" in _full_text(stubs)
    assert (
        '    document: int\n    """Citation number. Cite it in the answer as [n]."""'
        in _full_text(stubs)
    )
    assert "    url: NotRequired[str]\n" in _full_text(stubs)
    assert "class SearchResults(TypedDict):\n    results: list[SearchResult]" in (
        _full_text(stubs)
    )
    assert (
        "async def web_search(*, queries: list[str]) -> SearchResults:"
        in _full_text(stubs)
    )
    assert "Search the web for information." in _full_text(stubs)


class _BatchedSearchTool(FakeWebSearchTool):
    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return super().code_mode_result.model_copy(
            update={"usage": "Pass all queries in one call."}
        )


def test_usage_note_reaches_the_docstring() -> None:
    stubs = build_tool_stubs(OPENAI_CODE_MODE, [_BatchedSearchTool(_unused)])
    assert (
        f"{WEB_SEARCH_DESCRIPTION.splitlines()[-1]}\n\n"
        "        Pass all queries in one call.\n\n        Args:"
    ) in _full_text(stubs)


def test_mcp_like_schema_with_odd_names_and_refs() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "$defs": {
            "Label": {"type": "object", "properties": {"name": {"type": "string"}}},
            "Node": {
                "type": "object",
                "properties": {"child": {"$ref": "#/$defs/Node"}},
            },
        },
        "properties": {
            "repo-name": {"type": "string", "description": "Repository."},
            "state": {"enum": ["open", "closed"]},
            "labels": {"type": "array", "items": {"$ref": "#/$defs/Label"}},
            "limit": {"type": ["integer", "null"]},
            "node": {"$ref": "#/$defs/Node"},
            "filter": {"anyOf": [{"type": "string"}, {"type": "number"}]},
            "class": {"type": "boolean"},
        },
        "required": ["repo-name", "state"],
    }
    tool = FakeTool("mcp_github-list.issues", _unused, parameters=parameters)
    stubs = build_tool_stubs(OPENAI_CODE_MODE, [tool])
    function = stubs.functions["mcp_github_list_issues"]

    assert (
        "async def mcp_github_list_issues(*, repo_name: str, "
        "state: Literal['open', 'closed'], class_: bool | None = None, "
        "filter: str | float | None = None, "
        "labels: list[dict[str, Any]] | None = None, limit: int | None = None, "
        "node: dict[str, Any] | None = None) -> Any:"
    ) in function.stub
    assert (
        "Onyx tool name, not a function name: mcp_github-list.issues" in function.stub
    )
    assert "(tool argument `repo-name`) Repository." in function.stub
    assert function.argument_names["repo_name"] == "repo-name"
    assert function.argument_names["class_"] == "class"
    # An explicit None is sent for an argument that accepts null only.
    assert tool_arguments(
        function, {"repo_name": "onyx", "limit": None, "class_": None}
    ).value == {"repo-name": "onyx", "limit": None}
    with pytest.raises(TypeError, match=r"must be JSON data.* at \['limit'\]"):
        tool_arguments(function, {"repo_name": "onyx", "limit": float("nan")})


def test_tool_arguments_stop_at_their_byte_limit() -> None:
    function = build_tool_stubs(
        OPENAI_CODE_MODE, [FakeTool("echo", _unused)]
    ).functions["echo"]
    shared: list[object] = ["x" * 1024]
    for _ in range(40):
        shared = [shared, shared]
    with pytest.raises(ValueError, match="exceeds the limit of 262144 bytes"):
        tool_arguments(function, {"value": shared})


def test_openapi_like_schema_without_required_makes_every_argument_optional() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "properties": {
            "requestBody": {
                "type": "object",
                "properties": {"title": {"type": "string"}},
            },
            "id": {"type": "integer"},
        },
    }
    stubs = build_tool_stubs(
        OPENAI_CODE_MODE, [FakeTool("create_ticket", _unused, parameters=parameters)]
    )
    stub = stubs.functions["create_ticket"].stub
    assert (
        "async def create_ticket(*, id: int | None = None, "
        "requestBody: dict[str, Any] | None = None) -> Any:"
    ) in stub
    assert "requestBody: Keys: title?." in stub


def test_an_object_with_properties_and_a_combinator_lists_its_keys() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "properties": {
            "body": {
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
                "oneOf": [
                    {"required": ["title"]},
                    {"properties": {"draft": {"type": "boolean"}}},
                ],
            }
        },
    }
    stub = (
        build_tool_stubs(
            OPENAI_CODE_MODE,
            [FakeTool("create_ticket", _unused, parameters=parameters)],
        )
        .functions["create_ticket"]
        .stub
    )
    assert "body: Keys: title." in stub


def test_an_object_with_properties_and_a_ref_lists_its_own_keys() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "properties": {
            "body": {
                "$ref": "#/$defs/Base",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
            }
        },
        "$defs": {
            "Base": {"type": "object", "properties": {"draft": {"type": "boolean"}}}
        },
    }
    stub = (
        build_tool_stubs(
            OPENAI_CODE_MODE,
            [FakeTool("create_ticket", _unused, parameters=parameters)],
        )
        .functions["create_ticket"]
        .stub
    )
    assert "body: Keys: title." in stub


def test_a_required_object_that_admits_null_through_its_combinator_is_sent_as_null() -> (
    None
):
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "properties": {
            "x": {
                "properties": {"title": {"type": "string"}},
                "anyOf": [{"type": "object"}, {"type": "null"}],
            }
        },
        "required": ["x"],
    }
    function = build_tool_stubs(
        OPENAI_CODE_MODE, [FakeTool("create_ticket", _unused, parameters=parameters)]
    ).functions["create_ticket"]
    assert tool_arguments(function, {"x": None}).value == {"x": None}


def test_a_nested_model_argument_lists_the_keys_of_its_model() -> None:
    definition = tool_definition_from_arguments(
        "library_list", "List files.", LibraryListArguments
    )
    stub = (
        build_tool_stubs(
            OPENAI_CODE_MODE,
            [FakeTool(definition.name, _unused, parameters=definition.parameters)],
        )
        .functions["library_list"]
        .stub
    )
    assert (
        "filters: Keys: category?, created_after?, created_before?, "
        "exclude_file_types?, include_file_types?, modified_after?, "
        "modified_before?." in stub
    )


def test_strict_nullable_required_arguments_are_optional_and_sent_as_null() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "properties": {
            "file_id": {"type": "string"},
            "start_char": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
            "mode": {"type": ["string", "null"], "enum": ["a", "b", None]},
        },
        "required": ["file_id", "start_char", "mode"],
        "additionalProperties": False,
    }
    stubs = build_tool_stubs(
        OPENAI_CODE_MODE, [FakeTool("read", _unused, parameters=parameters)]
    )
    function = stubs.functions["read"]
    assert (
        "async def read(*, file_id: str, mode: Literal['a', 'b'] | None = None, "
        "start_char: int | None = None) -> Any:"
    ) in function.stub
    assert tool_arguments(function, {"file_id": "f", "start_char": 5}).value == {
        "file_id": "f",
        "start_char": 5,
        "mode": None,
    }


def test_null_admitted_through_enum_const_or_ref_is_sent() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "$defs": {"MaybeInt": {"anyOf": [{"type": "integer"}, {"type": "null"}]}},
        "properties": {
            "mode": {"enum": ["a", None]},
            "unset": {"const": None},
            "count": {"$ref": "#/$defs/MaybeInt"},
            "label": {"enum": ["x", "y"]},
        },
        "required": ["mode", "unset", "count"],
    }
    function = build_tool_stubs(
        OPENAI_CODE_MODE, [FakeTool("update", _unused, parameters=parameters)]
    ).functions["update"]
    assert function.nullable_arguments == {"mode", "unset", "count"}
    assert tool_arguments(function, {"mode": None, "label": None}).value == {
        "mode": None,
        "unset": None,
        "count": None,
    }


def test_a_long_ref_chain_builds_and_types_nullability_with_its_annotation() -> None:
    length = 1_200
    defs: dict[str, JsonValue] = {
        f"d{index}": {"$ref": f"#/$defs/d{index + 1}"} for index in range(length)
    }
    defs[f"d{length}"] = {"type": ["integer", "null"]}
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "$defs": defs,
        "properties": {
            "deep": {"$ref": "#/$defs/d0"},
            "near": {"$ref": f"#/$defs/d{length - 1}"},
        },
        "required": ["deep", "near"],
    }
    function = build_tool_stubs(
        OPENAI_CODE_MODE, [FakeTool("chain", _unused, parameters=parameters)]
    ).functions["chain"]
    # Past the depth bound the type is Any and null is not known to be
    # accepted; a short chain types both.
    assert "deep: Any" in function.stub
    assert "near: int | None = None" in function.stub
    assert function.nullable_arguments == {"near"}


def test_additional_properties_admit_other_keyword_arguments() -> None:
    open_map = FakeTool(
        "tag",
        _unused,
        parameters={"type": "object", "additionalProperties": {"type": "string"}},
    )
    mixed = FakeTool(
        "label",
        _unused,
        parameters={
            "type": "object",
            "properties": {"kwargs": {"type": "integer"}},
            "required": ["kwargs"],
            "additionalProperties": True,
        },
    )
    functions = build_tool_stubs(OPENAI_CODE_MODE, [open_map, mixed]).functions
    assert "async def tag(**kwargs: str) -> Any:" in functions["tag"].stub
    assert "async def label(*, kwargs: int, **kwargs_: Any) -> Any:" in (
        functions["label"].stub
    )
    assert tool_arguments(functions["tag"], {"team": "core"}).value == {"team": "core"}


def test_argument_names_are_python_identifiers_in_normal_form() -> None:
    parameters: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"version²": {"type": "string"}, "ﬁle": {"type": "string"}},
    }
    function = build_tool_stubs(
        OPENAI_CODE_MODE, [FakeTool("fetch", _unused, parameters=parameters)]
    ).functions["fetch"]
    assert function.argument_names == {"file": "ﬁle", "version2": "version²"}
    ast.parse(f"class tools:\n{function.stub}")


def test_required_entries_that_are_not_names_are_ignored() -> None:
    tool = FakeMCPTool(
        "list-tickets",
        _unused,
        {
            "type": "object",
            "properties": {"filter": {"type": "object", "required": [{}]}},
            "required": [[], "filter"],
        },
        output_schema={
            "type": "object",
            "properties": {"tickets": {"type": "array"}},
            "required": [[]],
        },
    )
    function = build_tool_stubs(OPENAI_CODE_MODE, [tool]).functions[
        "mcp__acme__list_tickets"
    ]
    assert function.required_arguments == {"filter"}
    assert "tickets: NotRequired[list[Any]]" in "\n".join(function.declarations)


def test_recursive_refs_are_bounded() -> None:
    root: dict[str, JsonValue] = {
        "$defs": {"Tree": {"type": "array", "items": {"$ref": "#/$defs/Tree"}}}
    }
    annotation = schema_type({"$ref": "#/$defs/Tree"}, root).annotation
    assert annotation == "list[list[Any]]"


def test_oversized_stub_falls_back_to_any() -> None:
    properties: dict[str, JsonValue] = {
        f"field_{index}": {"enum": [f"value_{index}_{n}" for n in range(60)]}
        for index in range(40)
    }
    tool = FakeTool(
        "big", _unused, parameters={"type": "object", "properties": properties}
    )
    stub = build_tool_stubs(OPENAI_CODE_MODE, [tool]).functions["big"].stub
    assert len(stub) <= MAX_STUB_CHARS
    assert "field_0: Any = None" in stub


def test_result_declarations_count_toward_the_stub_limit() -> None:
    tool = FakeMCPTool(
        "report",
        _unused,
        {"type": "object", "properties": {"id": {"type": "string"}}},
        output_schema={
            "type": "object",
            "properties": {
                **{f"field_{n}": {"type": "string"} for n in range(2_000)},
                "kind": {"enum": [f"kind_{n}" for n in range(3_000)]},
            },
        },
    )
    function = build_tool_stubs(OPENAI_CODE_MODE, [tool]).functions["mcp__acme__report"]
    assert function.declarations == ()
    assert (
        "async def mcp__acme__report(*, id: str | None = None) -> Any:" in function.stub
    )
    assert len(function.stub) <= MAX_STUB_CHARS


def test_a_tool_name_that_python_can_call_is_not_in_the_stub() -> None:
    """A model called `tools.<tool name>` when the stub showed a tool name
    that is a Python name next to the function's other name."""
    stubs = build_tool_stubs(
        OPENAI_CODE_MODE, [FakeTool("billing_refund", _unused, namespace="billing")]
    )
    [function] = stubs.functions.values()
    assert function.function_name != "billing_refund"
    assert "billing_refund" not in function.stub.replace(function.function_name, "")


def test_a_missing_function_hint_names_the_function_and_a_deferred_stub() -> None:
    stubs = build_tool_stubs(
        OPENAI_CODE_MODE,
        [
            FakeTool("billing_refund", _unused, namespace="billing"),
            FakeTool("archive_report", _unused, exposure=CodeModeExposure.DEFERRED),
        ],
    )
    # The tool's own name, and a name close to a function's.
    assert (
        stubs.missing_function_hint("billing_refund")
        == "Did you mean: tools.billing__billing_refund?"
    )
    assert (
        stubs.missing_function_hint("billing__refund")
        == "Did you mean: tools.billing__billing_refund?"
    )
    assert stubs.missing_function_hint("archive_reprot") == (
        "Did you mean: tools.archive_report? It is not in the Functions list: "
        'read its stub with `await tool_search("archive_report")` before you call it.'
    )
    assert stubs.missing_function_hint("weather") is None


def test_multi_member_all_of_is_any() -> None:
    root: dict[str, JsonValue] = {}
    assert (
        schema_type({"allOf": [{"type": "integer"}, {"minimum": 1}]}, root).annotation
        == "Any"
    )
    assert schema_type({"allOf": [{"type": "integer"}]}, root).annotation == "int"


def test_docstring_text_cannot_end_the_docstring() -> None:
    class _QuotedTool(FakeTool):
        @property
        def code_mode_result(self) -> CodeModeResultSpec:
            return super().code_mode_result.model_copy(
                update={"returns": 'The """ text \\'}
            )

    stubs = build_tool_stubs(
        OPENAI_CODE_MODE, [_QuotedTool('a"""b\\', _unused, description='Ends with """')]
    )
    ast.parse(_full_text(stubs))
    assert 'Onyx tool name, not a function name: a\\"""b\\\\' in _full_text(stubs)

    class _Quoted(BaseModel):
        name: str = Field(description='Ends with "a quote"')

    [declaration] = model_declarations(_Quoted)
    [class_def] = ast.parse(declaration).body
    assert isinstance(class_def, ast.ClassDef)
    assert [
        node.value.value
        for node in class_def.body
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    ] == ['Ends with "a quote"']


@pytest.fixture(scope="module")
def type_checker() -> Iterator[Monty]:
    with Monty(min_processes=1, max_processes=1) as pool:
        yield pool


@pytest.mark.parametrize("name", ["\x00", "a\rb", "\ud800"])
def test_control_characters_in_a_tool_name_keep_the_stubs_valid(
    name: str, type_checker: Monty
) -> None:
    stubs = build_tool_stubs(
        OPENAI_CODE_MODE, [FakeTool(name, _unused), FakeTool("plain", _unused)]
    )

    module = ast.parse(_full_text(stubs))

    [tools_class] = [
        node
        for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "tools"
    ]
    docstrings = [
        ast.get_docstring(node, clean=False)
        for node in tools_class.body
        if isinstance(node, ast.AsyncFunctionDef)
    ]
    assert any(
        f"Onyx tool name, not a function name: {name}\n" in (text or "")
        for text in docstrings
    )

    # The sandbox's type checker reads the same stubs: a wrong argument to the
    # ordinary tool is its only diagnostic.
    code = "await tools.plain(value=1)\n"
    with (
        type_checker.checkout(
            type_check=True,
            type_check_stubs=stubs.program_text(code),
            type_check_format="concise",
        ) as session,
        pytest.raises(MontyTypingError) as error,
    ):
        session.feed_run(code)
    assert str(error.value).strip().splitlines() == [
        "main.py:1:19: error[invalid-argument-type] Argument to function "
        "`tools.plain` is incorrect: Expected `str`, found `Literal[1]`"
    ]


def test_a_function_named_like_a_global_keeps_the_global(
    type_checker: Monty,
) -> None:
    stubs = build_tool_stubs(
        OPENAI_CODE_MODE, [FakeTool("json", _unused), FakeTool("store", _unused)]
    )
    code = (
        "await tools.json(value='a')\nawait tools.store(value='b')\n"
        "store('k', json.dumps(1))\n"
    )
    with type_checker.checkout(
        type_check=True,
        type_check_stubs=stubs.program_text(code),
        type_check_format="concise",
    ) as session:
        snapshot = session.feed_start(code)
    assert snapshot is not None


@pytest.mark.parametrize("description", ["\x00", "a\rb", "\ud800"])
def test_control_characters_in_a_field_description_keep_the_model_valid(
    description: str,
) -> None:
    model = create_model("Odd", value=(str, Field(description=description)))

    [declaration] = model_declarations(model)

    [class_def] = ast.parse(declaration).body
    assert isinstance(class_def, ast.ClassDef)
    assert [
        node.value.value
        for node in class_def.body
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    ] == [description]


def test_an_invalid_schema_type_renders_as_any_without_failing_other_tools() -> None:
    odd = FakeTool(
        "odd",
        _unused,
        parameters={"type": "object", "properties": {"value": {"type": {}}}},
    )
    functions = build_tool_stubs(
        OPENAI_CODE_MODE, [odd, FakeTool("plain", _unused)]
    ).functions
    assert "async def odd(*, value: Any = None) -> Any:" in functions["odd"].stub
    assert "plain" in functions


def test_stub_text_is_deterministic() -> None:
    tools = [
        FakeTool("zeta", _unused),
        FakeWebSearchTool(_unused),
        FakeTool("a", _unused),
    ]
    first = _full_text(build_tool_stubs(OPENAI_CODE_MODE, tools))
    second = _full_text(build_tool_stubs(OPENAI_CODE_MODE, list(reversed(tools))))
    assert first == second
    # By rank, then by name: the built-in tool before the other tools.
    assert (
        first.index("async def web_search(")
        < first.index("async def a(")
        < first.index("async def zeta(")
    )


def test_image_generation_returns_typed_images() -> None:
    stubs = build_tool_stubs(OPENAI_CODE_MODE, [FakeImageGenerationTool()])
    function = stubs.functions["generate_image"]
    assert (
        "class ImageResult(TypedDict):\n    file_id: str\n    revised_prompt: str"
    ) in _full_text(stubs)
    assert "async def generate_image(*, prompt: str, " in function.stub
    assert ") -> list[ImageResult]:" in function.stub
    assert "The images are shown to the user automatically." in function.stub

    images = [{"file_id": "f1", "revised_prompt": "a red fox"}]
    assert program_value(function, ToolResult(content=json.dumps(images))) == images
    with pytest.raises(RuntimeError, match="content policy"):
        program_value(
            function,
            ToolResult(content=json.dumps({"error": "content policy"}), is_error=True),
        )


def test_tool_search_ranks_name_matches_first_and_bounds_the_count() -> None:
    tools = [
        FakeTool(
            name, _unused, description=description, exposure=CodeModeExposure.DEFERRED
        )
        for name, description in [
            ("list_tickets", "List support tickets."),
            ("get_uptime", "Uptime of a service; tickets are not included."),
            ("send_email", "Send an email."),
        ]
    ]
    index = build_tool_stubs(OPENAI_CODE_MODE, tools).tool_index
    assert index is not None

    assert [match.name for match in index.search("tickets", 8)] == [
        "list_tickets",
        "get_uptime",
    ]
    stub = index.search("tickets", 1)[0].stub
    search = build_tool_stubs(CLAUDE_CODE_MODE, tools).async_functions["search_tools"]
    [match] = cast(list[dict[str, str]], search("tickets", max=1))
    assert match == {
        "name": "list_tickets",
        "description": "List support tickets.",
        "stub": stub,
    }
    assert search("weather") == []
    with pytest.raises(TypeError):
        search(1)

    # The Codex shape: `{"tools": [{name, description}]}`, each description
    # ending with the stub.
    stubs = build_tool_stubs(OPENAI_CODE_MODE, tools)
    search = stubs.async_functions["tool_search"]
    assert search("tickets", limit=1) == {
        "tools": [
            {"name": "list_tickets", "description": f"List support tickets.\n\n{stub}"}
        ]
    }
    assert search("weather") == {"tools": []}
    with pytest.raises(ValueError):
        search("tickets", limit=0)
    all_tools = cast(list[dict[str, str]], stubs.global_values["ALL_TOOLS"])
    assert [tool["name"] for tool in all_tools] == [
        "get_uptime",
        "list_tickets",
        "send_email",
    ]
    assert build_tool_stubs(CLAUDE_CODE_MODE, tools).global_values == {}

    many = [
        FakeTool(f"ticket_{n}", _unused, exposure=CodeModeExposure.DEFERRED)
        for n in range(MAX_TOOL_SEARCH_LIMIT + 5)
    ]
    # Each shape's search caps its own limit argument, which its stub and its
    # host function both name.
    for shape in CODE_MODE_SHAPES.values():
        limit = shape.search_limit_argument
        assert f"{limit}: int" in shape.search.stub
        search = build_tool_stubs(shape, many).async_functions[shape.search_name]
        assert list(inspect.signature(search).parameters) == ["query", limit]
        found = search("ticket", **{limit: 100})
        matches = (
            cast(dict[str, list[object]], found)["tools"]
            if shape.codex_discovery
            else cast(list[object], found)
        )
        assert len(matches) == MAX_TOOL_SEARCH_LIMIT
    with pytest.raises(ValueError, match="max must be at least 1"):
        build_tool_stubs(CLAUDE_CODE_MODE, many).async_functions["search_tools"](
            "ticket", max=0
        )


def test_each_shape_names_arguments_that_its_models_have() -> None:
    for shape in CODE_MODE_SHAPES.values():
        assert shape.run_yield_argument in shape.run_arguments.model_fields


def test_describe_tool_returns_the_match_of_one_listed_or_deferred_function() -> None:
    listed = FakeTool("echo", _unused, description="Echo a value.")
    deferred = FakeTool(
        "list_tickets",
        _unused,
        description="List support tickets.",
        exposure=CodeModeExposure.DEFERRED,
        namespace="billing",
    )
    stubs = build_tool_stubs(CLAUDE_CODE_MODE, [listed, deferred])
    describe = stubs.async_functions["describe_tool"]
    [found] = cast(
        list[dict[str, str]], stubs.async_functions["search_tools"]("tickets")
    )
    # A deferred function by its function name, after `tools.`, or by its
    # tool's name; the match is the search's.
    for name in (found["name"], f"tools.{found['name']}", deferred.name):
        assert describe(name) == found
    assert describe("echo") == {
        "name": "echo",
        "description": "Echo a value.",
        "stub": stubs.functions["echo"].full_stub,
    }
    with pytest.raises(ValueError, match="No tool function is named 'nope'"):
        describe("nope")
    with pytest.raises(TypeError):
        describe(1)
    assert (
        "describe_tool"
        not in build_tool_stubs(OPENAI_CODE_MODE, [listed, deferred]).async_functions
    )


def test_the_names_of_different_operations_never_overlap() -> None:
    """A name keys one operation in every family, so the name-keyed checks
    never confuse two operations."""
    operations = [
        RUN_TOOL_NAMES,
        WAIT_TOOL_NAMES,
        QUESTION_TOOL_NAMES,
        frozenset(shape.search.name for shape in CODE_MODE_SHAPES.values()),
        frozenset(
            shape.describe.name
            for shape in CODE_MODE_SHAPES.values()
            if shape.describe is not None
        ),
        SHELL_TOOL_NAMES,
        frozenset({WRITE_STDIN_TOOL_NAME}),
        SPAWN_TOOL_NAMES,
        frozenset({SEND_MESSAGE_TOOL_NAME}),
        frozenset(
            shape.wait_name
            for shape in AGENT_SHAPES.values()
            if shape.wait_name is not None
        ),
        frozenset({ListAgentsTool.name}),
        frozenset({InterruptAgentTool.name}),
        SKILLS_READ_TOOL_NAMES,
        frozenset({SKILLS_LIST_TOOL_NAME}),
        OPEN_URL_TOOL_NAMES,
        frozenset({WEB_SEARCH_TOOL_NAME}),
        frozenset({ArtifactTool.NAME}),
    ]
    names = [name for operation in operations for name in operation]
    assert len(names) == len(set(names))
    # Each family names each operation; outside code mode's shared run tool,
    # the families' names differ.
    for family in ToolFamily:
        shape = CODE_MODE_SHAPES[family]
        assert shape.run_name in RUN_TOOL_NAMES
        assert shape.wait_name in WAIT_TOOL_NAMES
        assert QUESTION_SHAPES[family].name in QUESTION_TOOL_NAMES
        assert SHELL_SHAPES[family].name in SHELL_TOOL_NAMES
        assert AGENT_SHAPES[family].spawn_name in SPAWN_TOOL_NAMES
        assert SKILL_READ_SHAPES[family].name in SKILLS_READ_TOOL_NAMES
        assert OPEN_URL_SHAPES[family].name in OPEN_URL_TOOL_NAMES
    for names_by_family in (
        [shape.name for shape in SHELL_SHAPES.values()],
        [shape.spawn_name for shape in AGENT_SHAPES.values()],
        [shape.name for shape in SKILL_READ_SHAPES.values()],
        [shape.name for shape in OPEN_URL_SHAPES.values()],
    ):
        assert len(set(names_by_family)) == len(ToolFamily)


def test_every_family_runs_programs_with_execute_code() -> None:
    """Every family names the run tool `execute_code`; the wait tool and the
    program functions keep each family's names."""
    assert {
        family: (
            shape.run_name,
            shape.wait_name,
            shape.search_name,
            shape.describe.name if shape.describe else None,
        )
        for family, shape in CODE_MODE_SHAPES.items()
    } == {
        ToolFamily.OPENAI: ("execute_code", "wait", "tool_search", None),
        ToolFamily.CLAUDE: (
            "execute_code",
            "poll",
            "search_tools",
            "describe_tool",
        ),
    }


def test_tool_search_matches_words_in_any_script() -> None:
    tools = [
        FakeTool(
            name, _unused, description=description, exposure=CodeModeExposure.DEFERRED
        )
        for name, description in [
            ("billing_lookup", "Rechnungen und Zahlungsstatus prüfen."),
            ("ticket_lookup", "Найти заявки в службе поддержки."),
        ]
    ]
    index = build_tool_stubs(OPENAI_CODE_MODE, tools).tool_index
    assert index is not None
    assert [match.name for match in index.search("заявки", 8)] == ["ticket_lookup"]
    assert [match.name for match in index.search("prüfen", 8)] == ["billing_lookup"]


def test_tool_search_matches_argument_names_and_nested_descriptions() -> None:
    tools = [
        FakeTool(
            "assign_ticket",
            _unused,
            description="Give a ticket to someone.",
            exposure=CodeModeExposure.DEFERRED,
            parameters={
                "type": "object",
                "properties": {
                    "assignee": {"type": "string"},
                    "labels": {
                        "type": "array",
                        "items": {
                            "anyOf": [
                                {
                                    "type": "object",
                                    "properties": {
                                        "color": {
                                            "type": "string",
                                            "description": "Hex swatch shown in the board.",
                                        }
                                    },
                                },
                                {"type": "null"},
                            ]
                        },
                    },
                },
            },
        ),
        FakeTool(
            "get_assignee",
            _unused,
            description="Look up the person a ticket is given to.",
            exposure=CodeModeExposure.DEFERRED,
        ),
        FakeTool("send_email", _unused, exposure=CodeModeExposure.DEFERRED),
    ]
    index = build_tool_stubs(OPENAI_CODE_MODE, tools).tool_index
    assert index is not None

    assert [match.name for match in index.search("swatch", 8)] == ["assign_ticket"]
    assert [match.name for match in index.search("assignee", 8)] == [
        "get_assignee",
        "assign_ticket",
    ]


def test_tool_search_ranks_a_name_match_with_a_large_schema_first() -> None:
    tools = [
        FakeTool(
            "get_issue",
            _unused,
            description="Read one record.",
            exposure=CodeModeExposure.DEFERRED,
            parameters={
                "type": "object",
                "properties": {
                    f"field_{index}": {
                        "type": "string",
                        "description": f"Filter value number {index} for the lookup.",
                    }
                    for index in range(50)
                },
            },
        ),
        FakeTool(
            "add_label",
            _unused,
            description="Tag a record.",
            exposure=CodeModeExposure.DEFERRED,
            parameters={
                "type": "object",
                "properties": {"issue_number": {"type": "integer"}},
            },
        ),
    ]
    index = build_tool_stubs(OPENAI_CODE_MODE, tools).tool_index
    assert index is not None

    assert [match.name for match in index.search("issue", 8)] == [
        "get_issue",
        "add_label",
    ]


def test_tool_search_ranks_a_full_parameter_match_above_a_filler_word_match() -> None:
    tools = [
        FakeTool(
            "open_page",
            _unused,
            description="Open the page.",
            exposure=CodeModeExposure.DEFERRED,
        ),
        FakeTool(
            "page_oncall",
            _unused,
            description="Notify someone on call.",
            exposure=CodeModeExposure.DEFERRED,
            parameters={
                "type": "object",
                "properties": {
                    "urgency": {"type": "string"},
                    "severity": {"type": "string"},
                },
            },
        ),
    ]
    index = build_tool_stubs(OPENAI_CODE_MODE, tools).tool_index
    assert index is not None

    assert [match.name for match in index.search("the urgency severity", 8)][0] == (
        "page_oncall"
    )


def test_tool_search_skips_schema_data() -> None:
    tools = [
        FakeTool(
            "set_animal",
            _unused,
            exposure=CodeModeExposure.DEFERRED,
            parameters={
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "object",
                        "default": {"description": "zebra"},
                        "examples": [{"description": "giraffe"}],
                        "enum": [{"properties": {"okapi": {}}}],
                    },
                    "default": {"type": "string", "description": "Fallback lemur."},
                },
            },
        ),
        FakeTool("archive", _unused, exposure=CodeModeExposure.DEFERRED),
    ]
    index = build_tool_stubs(OPENAI_CODE_MODE, tools).tool_index
    assert index is not None

    assert index.search("zebra giraffe okapi", 8) == []
    assert [match.name for match in index.search("lemur", 8)] == ["set_animal"]


def test_tool_search_matches_the_namespace_of_any_deferred_tool() -> None:
    tools = [
        FakeTool(
            "refund",
            _unused,
            exposure=CodeModeExposure.DEFERRED,
            namespace="billing",
        ),
        FakeTool("archive", _unused, exposure=CodeModeExposure.DEFERRED),
    ]
    index = build_tool_stubs(OPENAI_CODE_MODE, tools).tool_index
    assert index is not None

    assert [match.name for match in index.search("billing", 8)] == ["billing__refund"]


def test_tool_search_matches_openapi_query_parameter_descriptions() -> None:
    [method] = openapi_to_method_specs(
        {
            "openapi": "3.0.0",
            "info": {"title": "t", "description": "d", "version": "1.0.0"},
            "servers": [{"url": "http://x"}],
            "paths": {
                "/incidents": {
                    "get": {
                        "summary": "List incidents",
                        "operationId": "listIncidents",
                        "parameters": [
                            {
                                "name": "sev",
                                "in": "query",
                                "description": "Severity bucket of the outage.",
                                "schema": {"type": "string"},
                            }
                        ],
                    }
                }
            },
        }
    )
    tool = RestTool(
        integration_id=1,
        integration_name="Shop",
        method_spec=method,
        base_url="http://x",
        headers={},
        approval=None,
        action_id=1,
        action_key=method.raw_name,
        credentials=NO_CREDENTIALS,
    )
    stubs = build_tool_stubs(OPENAI_CODE_MODE, [tool])

    assert "sev: Severity bucket of the outage." in stubs.functions[tool.name].stub


def test_mcp_output_schema_types_the_result() -> None:
    tool = FakeMCPTool(
        "list-tickets",
        _unused,
        {
            "type": "object",
            "properties": {"service": {"type": "string"}},
            "required": ["service"],
        },
        output_schema={
            "type": "object",
            "properties": {
                "tickets": {"type": "array", "items": {"type": "object"}},
                "next_page": {"type": "string"},
            },
            "required": ["tickets"],
        },
    )
    function = build_tool_stubs(OPENAI_CODE_MODE, [tool]).functions[
        "mcp__acme__list_tickets"
    ]
    declarations = "\n".join(function.declarations)
    assert "class McpAcmeListTicketsResult(TypedDict):" in declarations
    assert "next_page: NotRequired[str]" in declarations
    assert "-> McpAcmeListTicketsResult:" in function.stub


def test_mcp_result_types_are_python_names_that_match_their_keys() -> None:
    def tool(output_schema: dict[str, JsonValue]) -> FakeMCPTool:
        return FakeMCPTool(
            "list_items",
            _unused,
            {"type": "object", "properties": {}},
            server="_3d",
            output_schema=output_schema,
        )

    items: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"items": {"type": "array"}},
    }
    stubs = build_tool_stubs(OPENAI_CODE_MODE, [tool(items)])
    [function] = stubs.functions.values()
    assert (
        "class Mcp3dListItemsStructuredContent(TypedDict):" in function.declarations[0]
    )
    ast.parse(_full_text(stubs))

    compatibility: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"ﬁle": {"type": "string"}},
    }
    [function] = build_tool_stubs(
        OPENAI_CODE_MODE, [tool(compatibility)]
    ).functions.values()
    # The structured content falls back to a dict; only the CallToolResult
    # wrapper is declared.
    [declaration] = function.declarations
    assert "structuredContent: NotRequired[dict[str, Any]]" in declaration
    assert ") -> Mcp3dListItemsResult:" in function.stub


def _titled_item() -> type[BaseModel]:
    class Item(BaseModel):
        title: str

    return Item


def _linked_item() -> type[BaseModel]:
    class Item(BaseModel):
        url: str

    return Item


def test_result_models_with_one_name_are_rejected() -> None:
    result = create_model(
        "Result", first=(_titled_item(), ...), second=(_linked_item(), ...)
    )

    class _ModelTool(FakeTool):
        @property
        def code_mode_result(self) -> CodeModeResultSpec:
            return CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT, model=result)

    # Both Item models are declared, so neither is dropped without notice.
    assert [d.splitlines()[0] for d in model_declarations(result)] == [
        "class Item(TypedDict):",
        "class Item(TypedDict):",
        "class Result(TypedDict):",
    ]
    with pytest.raises(ValueError, match="Two result models are named Item"):
        build_tool_stubs(OPENAI_CODE_MODE, [_ModelTool("fetch", _unused)])


def test_soft_keywords_keep_their_names_as_arguments_and_fields() -> None:
    schema: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"type": {"type": "string"}},
        "required": ["type"],
    }
    tool = FakeMCPTool("list_items", _unused, schema, output_schema=schema)
    function = build_tool_stubs(OPENAI_CODE_MODE, [tool]).functions[
        "mcp__acme__list_items"
    ]
    assert (
        "async def mcp__acme__list_items(*, type: str) -> McpAcmeListItemsResult:"
        in (function.stub)
    )
    assert (
        "class McpAcmeListItemsStructuredContent(TypedDict):\n    type: str"
        in (function.declarations[0])
    )
    assert function.argument_names == {"type": "type"}


class _Status(BaseModel):
    state: str = Field(alias="status")
    exit_code: int | None = None


class _LiveStatus(_Status):
    stream: str


class _StatusTool(FakeTool):
    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(kind=CodeModeResultKind.DETAILS, model=_Status)


def test_details_results_give_the_program_the_declared_details() -> None:
    """The program gets the details as the declared model has them, also from
    a subclass with an aliased field; the model reads the content."""
    function = build_tool_stubs(
        OPENAI_CODE_MODE, [_StatusTool("status", _unused)]
    ).functions["status"]
    assert ") -> _Status:" in function.stub

    details = _LiveStatus(status="ok", exit_code=0, stream="out")
    result = ToolResult(content="Process exited with code 0", details=details)
    assert program_value(function, result) == {"state": "ok", "exit_code": 0}
    with pytest.raises(RuntimeError, match="no details"):
        program_value(function, ToolResult(content=""))
    with pytest.raises(ValueError, match="needs the model"):
        CodeModeResultSpec(kind=CodeModeResultKind.DETAILS)


class _TextTool(FakeTool):
    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(kind=CodeModeResultKind.TEXT, annotation="str")


class _ResultsTool(FakeTool):
    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)


def test_a_program_gets_the_full_value_that_the_content_cuts() -> None:
    stubs = build_tool_stubs(
        OPENAI_CODE_MODE,
        [
            _StatusTool("status", _unused),
            _TextTool("text", _unused),
            _ResultsTool("results", _unused),
        ],
    ).functions

    details = ToolResult(
        content="cut",
        details=_Status(status="cut"),
        full_value=_Status(status="whole", exit_code=0),
    )
    assert program_value(stubs["status"], details) == {"state": "whole", "exit_code": 0}
    text = ToolResult(content="he…il", full_value="head and tail")
    assert program_value(stubs["text"], text) == "head and tail"
    results = ToolResult(
        content='{"status": "cut"}', full_value=_Status(status="whole")
    )
    assert program_value(stubs["results"], results) == {
        "state": "whole",
        "exit_code": None,
    }


def test_every_line_of_a_multi_line_description_is_indented() -> None:
    tool = FakeMCPTool("lookup", _unused, {"type": "object", "properties": {}})
    tool._description = 'First line.\n- a "quoted" item\n\nLast line ends with "'
    [function_stub] = build_tool_stubs(OPENAI_CODE_MODE, [tool]).functions.values()
    stub = function_stub.stub
    assert '\n        - a "quoted" item\n\n        Last line ends with \\"' in stub
    [tools_class] = ast.parse(f"class tools:\n{stub}").body
    assert isinstance(tools_class, ast.ClassDef)
    [function] = tools_class.body
    assert isinstance(function, ast.AsyncFunctionDef)
    docstring = ast.get_docstring(function)
    assert docstring is not None
    assert docstring.startswith(
        'First line.\n- a "quoted" item\n\nLast line ends with "\n'
    )


@pytest.mark.parametrize("family", list(ToolFamily))
def test_the_file_tools_are_deferred_functions_of_the_chat_files_group(
    family: ToolFamily,
) -> None:
    """A chat can get files after it starts, so the file tools are not in the
    run tool's list of functions; programs call them by their tool names."""
    tools: list[Tool] = [
        FileReaderTool(tool_id=1, user_file_ids=[], chat_file_ids=[]),
        ListFilesTool(uuid4(), []),
    ]
    stubs = build_tool_stubs(CODE_MODE_SHAPES[family], tools)

    assert {
        name: (function.deferred, function.tool.code_mode_function_name.namespace)
        for name, function in stubs.functions.items()
    } == {
        FileReaderTool.NAME: (True, CHAT_FILES_NAMESPACE),
        LIST_FILES_TOOL_NAME: (True, CHAT_FILES_NAMESPACE),
    }
    assert FileReaderTool.NAME not in stubs.listed_text
    assert LIST_FILES_TOOL_NAME not in stubs.listed_text
