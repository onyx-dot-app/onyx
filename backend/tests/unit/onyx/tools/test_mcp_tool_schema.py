"""Tests for MCPTool.tool_definition() schema normalization.

MCP servers may legally return `inputSchema` values that omit `properties`
(e.g. `{"type": "object"}` for zero-arg tools like AWS Knowledge MCP's
`aws___list_regions`). Azure OpenAI rejects such schemas with
"object schema missing properties", which breaks every chat request for
the persona as soon as one offending tool is registered.

These tests pin the contract that MCPTool.tool_definition() always returns
a JSON-Schema-valid `parameters` dict with a `properties` key.
"""

import hashlib
from unittest.mock import patch

import pytest
from mcp.types import TextContent

from onyx.agents.tools import ToolInvocation
from onyx.integrations.call_credentials import CallCredentials
from onyx.integrations.chat_tools import give_unique_model_names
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
from onyx.tools.tool_name import model_tool_name, model_tool_names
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
    action_id: int | None = None,
) -> MCPTool:
    return MCPTool(
        mcp_server_id=3,
        integration_id=server_id,
        integration_name=server_name,
        namespace_description=None,
        server_name=server_name,
        server_url="http://mcp.example",
        transport=None,
        action_id=action_id if action_id is not None else server_id,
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
    def test_a_tool_name_is_its_server_or_app_name_and_its_own_name(self) -> None:
        method = MethodSpec(
            name="shared",
            raw_name="shared",
            summary="Shared operation",
            path="/shared",
            method="get",
            spec={},
        )
        rest = RestTool(
            integration_id=1,
            integration_name="Shop",
            method_spec=method,
            base_url="https://example.com",
            headers={},
            approval=None,
            action_id=100,
            action_key=method.raw_name,
            credentials=NO_CREDENTIALS,
        )
        mcp = _make_tool({}, tool_name="list issues", server_name="Linear MCP")
        tools: list[Tool] = [_StaticTool("shared"), rest, mcp]
        names = [tool.name for tool in tools]
        assert names == ["shared", "mcp__Shop__shared", "mcp__Linear_MCP__list_issues"]
        assert [tool.tool_definition().name for tool in tools] == names
        stubs = build_tool_stubs(OPENAI_CODE_MODE, tools)
        assert set(stubs.functions) == set(names)

    def test_only_a_name_that_two_tools_of_a_turn_share_gets_a_hash(self) -> None:
        # Two integrations with a server named Gmail, and a name that only
        # the cleaning makes equal.
        pairs = [
            ("Gmail", "search"),
            ("Gmail", "search"),
            ("Gmail", "send"),
            ("a.b", "x"),
            ("a_b", "x"),
        ]
        identities = ["1:5:search", "2:9:search", "1:5:send", "3:x", "4:x"]
        names = model_tool_names(pairs, identities)
        assert names[2] == "mcp__Gmail__send"
        assert len(set(names)) == len(names)
        assert all(name.startswith("mcp__Gmail__search_") for name in names[:2])
        assert all(name.startswith("mcp__a_b__x_") for name in names[3:])
        # The hash comes from each tool's identity, so the order of a turn
        # changes no name.
        assert model_tool_names(pairs[::-1], identities[::-1]) == names[::-1]

    def test_a_hashed_name_never_takes_the_plain_name_of_another_tool(
        self,
    ) -> None:
        # The third tool's own name is the hashed name of the first.
        digest = hashlib.sha256(b"1:5:search").hexdigest()[:8]
        pairs = [
            ("Gmail", "search"),
            ("Gmail", "search"),
            ("Gmail", f"search_{digest}"),
        ]
        identities = ["1:5:search", "2:9:search", "3:7:search"]
        names = model_tool_names(pairs, identities)
        assert len(set(names)) == len(names)
        assert all(len(name) <= 64 for name in names)
        assert model_tool_names(pairs[::-1], identities[::-1]) == names[::-1]
        # Two pairs of one tool keep one name, and the rounds end.
        assert (
            model_tool_names(pairs[:1] * 2, identities[:1] * 2)
            == ["mcp__Gmail__search"] * 2
        )

    def test_a_long_server_name_is_shortened_not_refused(self) -> None:
        server = "Health pw-" + "0123456789abcdef" * 3
        name = model_tool_name(server, "check_service_health")
        # web/tests/e2e/mcp/mcpToolInvocation.ts pins the same case.
        assert name == "mcp__Health_pw-0123456789abcd_aff9e499__check_service_health"
        # Another server whose name starts the same gives another name.
        assert model_tool_name(server + "x", "check_service_health") != name
        assert len(model_tool_name(server, "t" * 80)) == 64

    @pytest.mark.parametrize(
        "server", ["Gmail", "x" * 33, "x" * 34, "Health pw-" + "0123456789abcdef" * 3]
    )
    @pytest.mark.parametrize("tool", ["", "a", "check_service_health", "t" * 80])
    def test_the_namespace_name_starts_each_tool_name_of_it(
        self, server: str, tool: str
    ) -> None:
        name = model_tool_name(server, tool)
        assert name.startswith(model_tool_name(server, ""))
        assert len(name) <= 64

    def test_code_mode_calls_each_tool_by_its_model_name(self) -> None:
        tools: list[Tool] = [
            _make_tool({}, tool_name="search", server_name="Gmail", server_id=1),
            _make_tool({}, tool_name="search", server_name="Gmail", server_id=2),
            _make_tool({}, tool_name="list_" + "x" * 70, server_name="Drive"),
        ]
        give_unique_model_names(tools)
        assert len({tool.name for tool in tools}) == 3
        assert all(len(tool.name) <= 64 for tool in tools)

        stubs = build_tool_stubs(OPENAI_CODE_MODE, tools)

        assert set(stubs.functions) == {tool.name for tool in tools}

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
                        integration_name="Shop",
                        method_spec=method,
                        base_url="https://example.com",
                        headers={},
                        approval=None,
                        action_id=100 + len(tools),
                        action_key=method.raw_name,
                        credentials=NO_CREDENTIALS,
                    ),
                    _make_tool(
                        {},
                        tool_name=name,
                        server_name="server" * 20,
                        action_id=200 + len(tools),
                    ),
                ]
            )
        give_unique_model_names(tools)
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
