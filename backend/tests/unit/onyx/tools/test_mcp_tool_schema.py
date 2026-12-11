"""Tests for MCPTool.tool_definition() schema normalization.

MCP servers may legally return `inputSchema` values that omit `properties`
(e.g. `{"type": "object"}` for zero-arg tools like AWS Knowledge MCP's
`aws___list_regions`). Azure OpenAI rejects such schemas with
"object schema missing properties", which breaks every chat request for
the persona as soon as one offending tool is registered.

These tests pin the contract that MCPTool.tool_definition() always returns
a JSON-Schema-valid `parameters` dict with a `properties` key.
"""

from unittest.mock import patch

import pytest
from mcp.types import TextContent

from onyx.agents.tools import ToolInvocation
from onyx.integrations.call_credentials import CallCredentials
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.server.features.mcp.models import MCPCallResult
from onyx.tools.interface import Tool
from onyx.tools.models import CodeModeExposure, ToolContext
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.api_app.openapi_parsing import MethodSpec
from onyx.tools.tool_implementations.api_app.rest_tool import RestTool
from onyx.tools.tool_implementations.code_mode.shapes import OPENAI_CODE_MODE
from onyx.tools.tool_implementations.code_mode.stubs import build_tool_stubs
from onyx.tools.tool_implementations.mcp.mcp_tool import (
    MCPTool,
    _normalize_parameters_schema,
)
from tests.unit.fakes import NO_CREDENTIALS


@pytest.fixture(autouse=True)
def _server_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.mcp_server_problem",
        lambda *_args: None,
    )


class TestNormalizeParametersSchema:
    def test_empty_dict_gets_object_shell(self) -> None:
        assert _normalize_parameters_schema({}) == {
            "type": "object",
            "properties": {},
        }

    def test_none_gets_object_shell(self) -> None:
        assert _normalize_parameters_schema(None) == {
            "type": "object",
            "properties": {},
        }

    def test_object_without_properties_gets_seeded(self) -> None:
        assert _normalize_parameters_schema({"type": "object"}) == {
            "type": "object",
            "properties": {},
        }

    def test_object_with_properties_is_passed_through(self) -> None:
        schema = {
            "type": "object",
            "properties": {"region": {"type": "string"}},
            "required": ["region"],
        }
        assert _normalize_parameters_schema(schema) == schema

    def test_schema_without_type_treated_as_object(self) -> None:
        # Some MCP servers omit `type` entirely; JSON Schema defaults to
        # accepting anything, but OpenAI's validator expects an object.
        assert _normalize_parameters_schema({"description": "no args"}) == {
            "description": "no args",
            "type": "object",
            "properties": {},
        }

    def test_non_object_schema_is_left_alone(self) -> None:
        schema = {"type": "string"}
        assert _normalize_parameters_schema(schema) == schema

    def test_existing_empty_properties_preserved(self) -> None:
        schema = {"type": "object", "properties": {}}
        assert _normalize_parameters_schema(schema) == schema


class _StaticTool(Tool):
    rank = ToolRank.INTEGRATION

    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def id(self) -> int:
        return 2

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return "Static tool"

    @property
    def display_name(self) -> str:
        return self._name

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.IMMEDIATE

    def tool_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self._name,
            description=self.description,
            parameters={"type": "object", "properties": {}},
        )

    def emit_start(self, invocation: ToolInvocation) -> None:
        pass

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        raise NotImplementedError


def _make_tool(
    input_schema: dict,
    tool_name: str = "aws___list_regions",
    server_name: str = "aws-knowledge",
    server_id: int = 1,
) -> MCPTool:
    return MCPTool(
        mcp_server_id=3,
        integration_id=server_id,
        integration_name=server_name,
        namespace_description=None,
        server_url="http://mcp.example",
        transport=None,
        action_key=tool_name,
        tool_name=tool_name,
        tool_description="List AWS regions",
        tool_definition=input_schema,
        acting_user_id=None,
        credentials=CallCredentials(
            integration_id=server_id,
            auth_method=None,
            connection_id=None,
            connection_user_id=None,
            headers={},
        ),
    )


class TestMCPToolDefinition:
    def test_zero_arg_mcp_tool_emits_valid_openai_schema(self) -> None:
        # Regression: the AWS Knowledge MCP server returned
        # `{"type": "object"}` for aws___list_regions, which Azure OpenAI
        # rejected. The parameters field must always include `properties`.
        tool = _make_tool({"type": "object"})

        params = tool.tool_definition().parameters

        assert params == {"type": "object", "properties": {}}

    def test_empty_input_schema_emits_valid_openai_schema(self) -> None:
        tool = _make_tool({})

        params = tool.tool_definition().parameters

        assert params == {"type": "object", "properties": {}}

    def test_populated_schema_is_preserved(self) -> None:
        input_schema = {
            "type": "object",
            "properties": {"region": {"type": "string"}},
            "required": ["region"],
        }
        tool = _make_tool(input_schema)

        params = tool.tool_definition().parameters

        assert params == input_schema

    def test_normalization_does_not_mutate_stored_schema(self) -> None:
        # Azure-only normalization shouldn't corrupt the schema we kept for
        # display / future re-serialization.
        stored = {"type": "object"}
        tool = _make_tool(stored)

        tool.tool_definition()

        assert stored == {"type": "object"}


class TestMCPToolLLMNames:
    def test_external_names_are_stable_and_distinct(self) -> None:
        method = MethodSpec(
            name="shared",
            raw_name="shared",
            summary="Shared operation",
            path="/shared",
            method="get",
            spec={},
        )
        custom_tools = [
            RestTool(
                integration_id=id,
                method_spec=method,
                base_url="https://example.com",
                headers={},
                approval=None,
                action_key=method.raw_name,
                credentials=NO_CREDENTIALS,
            )
            for id in (1, 2)
        ]
        mcp_tools = [
            _make_tool({}, tool_name="shared", server_name="same name", server_id=id)
            for id in (1, 2)
        ]
        tools: list[Tool] = [_StaticTool("shared"), *custom_tools, *mcp_tools]
        names = [tool.name for tool in tools]
        assert names == [
            "shared",
            "custom__1__shared",
            "custom__2__shared",
            "mcp__1__same_name__shared",
            "mcp__2__same_name__shared",
        ]
        assert [tool.tool_definition().name for tool in tools] == names
        assert all(tool.display_name == "shared" for tool in tools)
        assert method.name == "shared"
        assert method.raw_name == "shared"
        stubs = build_tool_stubs(OPENAI_CODE_MODE, tools)
        assert set(stubs.functions) == set(names)
        assert all(
            function.tool.name == name for name, function in stubs.functions.items()
        )

    @pytest.mark.parametrize("names", [("a" * 58, "a" * 57 + "b"), ("a.b", "a_b")])
    def test_qualified_names_fit_provider_limits_without_collisions(
        self, names: tuple[str, str]
    ) -> None:
        tools: list[Tool] = []
        for name in names:
            method = MethodSpec(
                name=name.replace(".", "_"),
                raw_name=name,
                summary="Operation",
                path="/shared",
                method="get",
                spec={},
            )
            tools.extend(
                [
                    RestTool(
                        integration_id=1,
                        method_spec=method,
                        base_url="https://example.com",
                        headers={},
                        approval=None,
                        action_key=method.raw_name,
                        credentials=NO_CREDENTIALS,
                    ),
                    _make_tool({}, tool_name=name, server_name="server" * 20),
                ]
            )
        assert len({tool.name for tool in tools}) == len(tools)
        for tool in tools:
            assert len(tool.name) <= 64
            assert tool.tool_definition().name == tool.name
            assert tool.name.isascii()
            assert all(char.isalnum() or char in "_-" for char in tool.name)

    def test_disambiguated_mcp_tool_calls_server_with_original_name(self) -> None:
        mcp_tool = _make_tool({"type": "object"}, tool_name="shared")

        with (
            patch(
                "onyx.tools.tool_implementations.mcp.mcp_tool.call_mcp_tool",
                return_value=MCPCallResult(
                    content=[TextContent(type="text", text='{"ok": true}')]
                ),
            ) as mock_call_mcp_tool,
        ):
            mcp_tool.run(
                ToolInvocation(
                    call_id="test",
                    arguments={},
                    cancellation=CancellationSignal(),
                    update=lambda _progress: None,
                ),
                ToolContext(),
            )

        mock_call_mcp_tool.assert_called_once()
        assert mock_call_mcp_tool.call_args.args[1] == "shared"


if __name__ == "__main__":
    pytest.main([__file__, "-xv"])


def test_external_schema_keeps_open_objects_and_non_strict_default() -> None:
    schema = {
        "type": "object",
        "properties": {"metadata": {"type": "object", "properties": {}}},
    }
    definition = _make_tool(schema).tool_definition()
    assert not definition.strict
    assert definition.parameters == schema
