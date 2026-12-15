"""The connector directory functions of each model family: their exposure in
code mode, their results, the connect card that does not pause the turn, the
refusal of an unprompted offer, and the ids of an authentication failure."""

import json
from collections.abc import Iterator, Sequence
from contextlib import nullcontext
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from typing_extensions import override

from onyx.agents.agent_coordination import AgentCoordinator
from onyx.agents.models import AgentInfo
from onyx.agents.runtime import Agent
from onyx.agents.tools import (
    AgentTool,
    ChildRunWait,
    PendingToolInput,
    ToolInvocation,
)
from onyx.chat.agent import TurnTools
from onyx.integrations.directory import rank_entries
from onyx.integrations.models import DirectoryEntry, DirectoryState
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import GenerationContext
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    Message,
    TextContent,
    ToolCall,
    ToolDefinition,
    ToolResult,
    ToolResultMessage,
)
from onyx.skills.built_in import BUILT_IN_SKILLS, PLUGIN_MANAGEMENT_SKILL_ID
from onyx.tools.constants import EXECUTE_CODE_TOOL_NAME
from onyx.tools.interface import parse_tool_arguments
from onyx.tools.models import (
    CONNECTION_OFFER_RESPONSE_TYPE,
    CodeModeExposure,
    ConnectorAuthFailure,
    CustomToolCallSummary,
    IntegrationActionRef,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import tool_order
from onyx.tools.tool_implementations.code_mode.cells import CodeCells
from onyx.tools.tool_implementations.code_mode.code_mode_tool import CodeModeTool
from onyx.tools.tool_implementations.code_mode.shapes import (
    CLAUDE_CODE_MODE,
    OPENAI_CODE_MODE,
)
from onyx.tools.tool_implementations.code_mode.stubs import (
    build_tool_stubs,
    program_value,
)
from onyx.tools.tool_implementations.connectors.connector_tools import (
    CONNECTOR_SHAPES,
    PLUGINS_NAMESPACE,
    ConnectorTurn,
    SearchMcpRegistryTool,
    SearchPluginsTool,
    SuggestConnectorsTool,
    SuggestPluginsTool,
    _open_offer,
)
from onyx.tools.tool_implementations.connectors.models import SuggestPluginsArguments
from onyx.tracing.flows import LLMFlow
from tests.unit.onyx.agents.fakes import FakeModelClient, FakeRunOwnership
from tests.unit.onyx.tools.code_mode.fakes import LIMITS

CONNECTOR_TOOLS = "onyx.tools.tool_implementations.connectors.connector_tools"


def _entry(
    entry_id: str,
    name: str,
    state: DirectoryState,
    *,
    description: str = "",
    sample_tools: list[str] | None = None,
    enabled: bool = False,
    available: bool = True,
    may_suggest: bool = False,
) -> DirectoryEntry:
    return DirectoryEntry(
        id=entry_id,
        name=name,
        description=description,
        sample_tools=sample_tools or [],
        state=state,
        enabled_in_chat=enabled,
        available_in_chat=available,
        may_suggest_unprompted=may_suggest,
        integration_id=int(entry_id.split(":")[1])
        if entry_id.startswith("integration:")
        else None,
        catalog_key=entry_id.split(":")[1] if entry_id.startswith("catalog:") else None,
    )


GITHUB = _entry(
    "integration:1",
    "GitHub",
    DirectoryState.NOT_CONNECTED,
    description="Issues and pull requests",
    sample_tools=["search_issues"],
    may_suggest=True,
)
LINEAR = _entry(
    "integration:2",
    "Linear",
    DirectoryState.CONNECTED,
    description="Issues and projects",
    enabled=True,
)
JIRA = _entry(
    "catalog:jira",
    "Jira",
    DirectoryState.NOT_SET_UP,
    available=False,
    may_suggest=True,
)
# The agent and the chat's tool options leave Asana out.
ASANA = _entry("integration:3", "Asana", DirectoryState.NOT_CONNECTED, available=False)
ENTRIES = [GITHUB, LINEAR, JIRA, ASANA]


def _invocation(arguments: dict) -> ToolInvocation:
    return ToolInvocation(
        call_id="call",
        arguments=arguments,
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )


@pytest.fixture
def turn() -> Iterator[ConnectorTurn]:
    # The calls run outside a run: the offers open no connect requests.
    directory = ConnectorTurn(MagicMock(), uuid4(), [])
    with patch.object(ConnectorTurn, "entries", return_value=ENTRIES):
        yield directory


def test_an_integration_connected_during_the_turn_counts_as_loaded() -> None:
    """The directory reads the turn's shared tools at each call, so an app
    whose tools joined the turn after a connection is enabled in the chat."""
    module = "onyx.tools.tool_implementations.connectors.connector_tools"
    tools = TurnTools()
    directory = ConnectorTurn(MagicMock(), uuid4(), tools)
    connected = MagicMock(
        integration_action=IntegrationActionRef(
            integration_id=7, action_id=1, key="list_issues"
        )
    )
    connected.name = "mcp__linear__list_issues"
    seen: list[set[int]] = []

    def entries(*_: object, loaded_integration_ids: set[int], **__: object) -> list:
        seen.append(set(loaded_integration_ids))
        return []

    with (
        patch(f"{module}.get_session_with_current_tenant", return_value=nullcontext()),
        patch(f"{module}.get_chat_session_by_id"),
        patch(f"{module}.list_connect_requests", return_value=[]),
        patch(f"{module}.chat_integration_ids", return_value=set()),
        patch(f"{module}.directory_entries", side_effect=entries),
    ):
        directory.entries()
        tools.add([connected])
        directory.entries()
    assert seen == [set(), {7}]


def test_a_new_offer_replaces_the_open_card_of_its_app() -> None:
    """The chat's open card of the app ends, and the new one stays needed
    when the old one was, although the new offer is unprompted."""
    module = "onyx.tools.tool_implementations.connectors.connector_tools"
    open_card = MagicMock(
        id=uuid4(),
        questions=[
            {"connect": {"integration_id": 1, "name": "GitHub", "proactive": False}}
        ],
    )
    created: list[dict] = []
    invocation = _invocation({})
    invocation.run_id = "10"
    with (
        patch(
            f"{module}.get_session_with_current_tenant",
            return_value=nullcontext(MagicMock()),
        ),
        patch(f"{module}.list_connect_requests", return_value=[open_card]),
        patch(f"{module}.resolve_question_requests__no_commit") as resolve,
        patch(
            f"{module}.create_question_request__no_commit",
            side_effect=lambda *_, questions, **__: created.extend(questions),
        ),
    ):
        _open_offer(
            ConnectorTurn(MagicMock(), uuid4(), []),
            invocation,
            [GITHUB],
            [],
            proactive=True,
        )
    assert resolve.call_args.kwargs["question_request_ids"] == [open_card.id]
    [card] = created
    assert card["connect"]["integration_id"] == 1
    assert card["connect"]["proactive"] is False


def _tools(family: ToolFamily, turn: ConnectorTurn) -> list:
    return [tool(turn) for tool in CONNECTOR_SHAPES[family].tools]


def test_openai_models_get_deferred_plugin_functions_by_plain_names(
    turn: ConnectorTurn,
) -> None:
    tools = _tools(ToolFamily.OPENAI, turn)
    assert [tool.name for tool in tools] == [
        "search_plugins",
        "suggest_plugins",
        "request_connector_auth",
    ]
    assert {tool.code_mode_exposure for tool in tools} == {CodeModeExposure.DEFERRED}
    stubs = build_tool_stubs(OPENAI_CODE_MODE, tools)
    assert sorted(stubs.functions) == [
        "request_connector_auth",
        "search_plugins",
        "suggest_plugins",
    ]
    [namespace] = stubs.deferred_namespaces
    assert (namespace.name, namespace.description) == (
        PLUGINS_NAMESPACE,
        "Search the plugin directory, suggest useful plugins to the user, and "
        "manage connections.",
    )
    parameters = tools[0].tool_definition().parameters["properties"]
    assert parameters["limit"]["anyOf"][0] == {
        "maximum": 50,
        "minimum": 1,
        "type": "integer",
    }
    assert (
        tools[1].tool_definition().parameters["properties"]["plugin_ids"]["maxItems"]
        == 3
    )


@pytest.mark.parametrize(
    ("family", "order"),
    [
        (
            ToolFamily.OPENAI,
            ["search_plugins", "suggest_plugins", "request_connector_auth"],
        ),
        (ToolFamily.CLAUDE, ["SearchMcpRegistry", "SuggestConnectors"]),
    ],
)
def test_the_model_reads_the_connector_functions_in_their_trained_order(
    turn: ConnectorTurn, family: ToolFamily, order: list[str]
) -> None:
    tools = _tools(family, turn)
    assert [tool.name for tool in sorted(tools, key=tool_order)] == order


def test_claude_models_get_immediate_registry_functions(turn: ConnectorTurn) -> None:
    tools = _tools(ToolFamily.CLAUDE, turn)
    assert [tool.name for tool in tools] == ["SearchMcpRegistry", "SuggestConnectors"]
    assert {tool.code_mode_exposure for tool in tools} == {CodeModeExposure.IMMEDIATE}
    stubs = build_tool_stubs(CLAUDE_CODE_MODE, tools)
    assert sorted(stubs.functions) == ["SearchMcpRegistry", "SuggestConnectors"]
    assert stubs.deferred_namespaces == ()
    keywords = tools[0].tool_definition().parameters["properties"]["keywords"]
    assert (keywords["minItems"], keywords["maxItems"]) == (1, 8)
    uuids = tools[1].tool_definition().parameters["properties"]["uuids"]
    assert (uuids["minItems"], uuids["maxItems"]) == (1, 32)


def test_a_search_ranks_entries_that_match_more_terms_first() -> None:
    assert rank_entries(ENTRIES, "issues projects", 10) == [LINEAR, GITHUB]
    assert rank_entries(ENTRIES, "github", 10) == [GITHUB]
    assert rank_entries(ENTRIES, "calendar", 10) == []
    assert rank_entries(ENTRIES, "issues", 1) == [GITHUB]


def test_search_plugins_gives_a_program_a_call_tool_result(
    turn: ConnectorTurn,
) -> None:
    tool = SearchPluginsTool(turn)
    result = tool.run(_invocation({"query": "github", "limit": None}), ToolContext())
    assert isinstance(result, ToolResult) and not result.is_error
    stubs = build_tool_stubs(OPENAI_CODE_MODE, [tool])
    value = program_value(stubs.functions["search_plugins"], result)
    assert value == {
        "content": [{"type": "text", "text": result.content}],
        "structuredContent": {
            "plugins": [
                {
                    "id": "integration:1",
                    "name": "GitHub",
                    "description": "Issues and pull requests",
                    "tool_names": ["search_issues"],
                    "state": "not_connected",
                    "enabled_in_chat": False,
                    "available_in_chat": True,
                    "can_proactively_suggest": True,
                }
            ],
            "error": None,
        },
    }


def test_search_mcp_registry_gives_the_registry_fields(turn: ConnectorTurn) -> None:
    result = SearchMcpRegistryTool(turn).run(
        _invocation({"keywords": ["linear", "projects"]}), ToolContext()
    )
    assert isinstance(result, ToolResult)
    assert json.loads(result.content) == {
        "results": [
            {
                "directoryUuid": "integration:2",
                "name": "Linear",
                "description": "Issues and projects",
                "toolNames": [],
                "installState": "connected",
                "enabledInChat": True,
                "availableInChat": True,
            }
        ]
    }


def test_an_offer_shows_a_card_and_does_not_pause_the_turn(
    turn: ConnectorTurn,
) -> None:
    for tool, arguments in (
        (
            SuggestPluginsTool(turn),
            {"intent": "required", "plugin_ids": ["integration:2", "catalog:jira"]},
        ),
        (SuggestConnectorsTool(turn), {"uuids": ["integration:2", "catalog:jira"]}),
    ):
        result = tool.run(_invocation(arguments), ToolContext())
        assert not isinstance(result, PendingToolInput)
        assert isinstance(result, ToolResult) and not result.is_error
        assert isinstance(result.details, CustomToolCallSummary)
        assert result.details.response_type == CONNECTION_OFFER_RESPONSE_TYPE
        # Linear is connected and loaded in this chat: no card for it.
        assert result.details.tool_result == {
            "apps": [JIRA.model_dump(mode="json")],
            "scopes": [],
            "question_request_ids": [],
        }


def test_an_offer_of_only_loaded_apps_shows_no_card(turn: ConnectorTurn) -> None:
    for tool, arguments in (
        (
            SuggestPluginsTool(turn),
            {"intent": "required", "plugin_ids": ["integration:2"]},
        ),
        (SuggestConnectorsTool(turn), {"uuids": ["integration:2"]}),
    ):
        result = tool.run(_invocation(arguments), ToolContext())
        assert isinstance(result, ToolResult) and not result.is_error
        assert isinstance(result.details, CustomToolCallSummary)
        assert result.details.response_type != CONNECTION_OFFER_RESPONSE_TYPE
        # The payload still resolves the connector.
        assert "integration:2" in result.content


def test_suggest_plugins_takes_one_to_three_ids_and_one_unprompted(
    turn: ConnectorTurn,
) -> None:
    tool = SuggestPluginsTool(turn)
    with pytest.raises(ToolCallException):
        parse_tool_arguments(
            SuggestPluginsArguments, {"intent": "required", "plugin_ids": []}
        )
    refused = tool.run(
        _invocation(
            {"intent": "proactive", "plugin_ids": ["integration:1", "catalog:jira"]}
        ),
        ToolContext(),
    )
    assert isinstance(refused, ToolResult) and refused.is_error
    assert turn.offered_unprompted == set()


def test_an_unprompted_offer_needs_an_entry_that_may_be_offered_unprompted(
    turn: ConnectorTurn,
) -> None:
    tool = SuggestPluginsTool(turn)
    refused = tool.run(
        _invocation({"intent": "proactive", "plugin_ids": ["integration:2"]}),
        ToolContext(),
    )
    assert isinstance(refused, ToolResult) and refused.is_error
    assert "can_proactively_suggest: false" in refused.content
    assert isinstance(refused.details, CustomToolCallSummary)
    assert refused.details.response_type != CONNECTION_OFFER_RESPONSE_TYPE

    shown = tool.run(
        _invocation({"intent": "proactive", "plugin_ids": ["integration:1"]}),
        ToolContext(),
    )
    assert isinstance(shown, ToolResult) and not shown.is_error
    # The turn remembers it, so the next search no longer offers it.
    assert turn.offered_unprompted == {"integration:1"}


def test_an_offer_refuses_an_id_that_the_directory_does_not_have(
    turn: ConnectorTurn,
) -> None:
    result = SuggestConnectorsTool(turn).run(
        _invocation({"uuids": ["integration:99"]}), ToolContext()
    )
    assert isinstance(result, ToolResult) and result.is_error
    assert "integration:99" in result.content


def test_request_connector_auth_shows_the_card_and_changes_no_connection(
    turn: ConnectorTurn,
) -> None:
    """Only a server's refusal of a call changes a connection: the call
    shows the card with the missing scopes and reads nothing else, so a
    member's chat cannot change a shared connection."""
    [_, _, request_auth] = _tools(ToolFamily.OPENAI, turn)
    result = request_auth.run(
        _invocation(
            {
                "connector_id": "integration:1",
                "target_link_id": "connection:7",
                "requested_scopes": ["repo"],
            }
        ),
        ToolContext(),
    )
    assert isinstance(result, ToolResult) and not result.is_error
    assert isinstance(result.details, CustomToolCallSummary)
    assert result.details.tool_result == {
        "apps": [GITHUB.model_dump(mode="json")],
        "scopes": ["repo"],
        "question_request_ids": [],
    }


def test_request_connector_auth_refuses_an_app_that_the_user_cannot_see(
    turn: ConnectorTurn,
) -> None:
    [_, _, request_auth] = _tools(ToolFamily.OPENAI, turn)
    result = request_auth.run(
        _invocation(
            {
                "connector_id": "integration:99",
                "target_link_id": "connection:7",
                "requested_scopes": ["repo"],
            }
        ),
        ToolContext(),
    )
    assert isinstance(result, ToolResult) and result.is_error
    assert isinstance(result.details, CustomToolCallSummary)
    assert result.details.response_type != CONNECTION_OFFER_RESPONSE_TYPE


def test_an_offer_refuses_an_app_that_this_chat_does_not_load(
    turn: ConnectorTurn,
) -> None:
    """The answer route refuses Connect for such an app, so no card shows."""
    for tool, arguments in (
        (
            SuggestPluginsTool(turn),
            {"intent": "required", "plugin_ids": ["integration:3"]},
        ),
        (SuggestConnectorsTool(turn), {"uuids": ["integration:3"]}),
    ):
        result = tool.run(_invocation(arguments), ToolContext())
        assert isinstance(result, ToolResult) and result.is_error
        assert "does not load Asana" in result.content
        assert isinstance(result.details, CustomToolCallSummary)
        assert result.details.response_type != CONNECTION_OFFER_RESPONSE_TYPE


def test_a_turn_suggests_one_plugin_proactively(turn: ConnectorTurn) -> None:
    tool = SuggestPluginsTool(turn)
    shown = tool.run(
        _invocation({"intent": "proactive", "plugin_ids": ["integration:1"]}),
        ToolContext(),
    )
    assert isinstance(shown, ToolResult) and not shown.is_error
    second = tool.run(
        _invocation({"intent": "proactive", "plugin_ids": ["catalog:jira"]}),
        ToolContext(),
    )
    assert isinstance(second, ToolResult) and second.is_error
    assert turn.offered_unprompted == {"integration:1"}


def test_an_auth_failure_names_the_ids_of_each_familys_functions() -> None:
    failure = ConnectorAuthFailure(
        integration_id=4,
        integration_name="GitHub",
        connection_id=7,
        missing_scopes=["repo"],
    )
    openai = CONNECTOR_SHAPES[ToolFamily.OPENAI].auth_note(failure, str)
    assert 'connector_id "integration:4"' in openai
    assert 'link_id "connection:7"' in openai
    assert '["repo"]' in openai
    assert "request_connector_auth(" in openai
    claude = CONNECTOR_SHAPES[ToolFamily.CLAUDE].auth_note(failure, str)
    assert 'server_id: "integration:4"' in claude
    assert 'SuggestConnectors(uuids=["integration:4"])' in claude


def test_the_plugin_management_skill_is_for_openai_models_only() -> None:
    assert BUILT_IN_SKILLS[PLUGIN_MANAGEMENT_SKILL_ID].tool_family is ToolFamily.OPENAI


class _ResponseIds(FakeRunOwnership):
    """Gives each run a response ID, as the chat's run store does: the root
    run 10, a child run 42."""

    @override
    def reserve_run_id(
        self,
        *,
        agent: AgentInfo,
        messages: Sequence[Message],
        previous_run_id: str | None,
        parent_run_id: str | None,
        parent_message_id: str | None,
        parent_tool_call_id: str | None,
    ) -> str:
        return "10" if parent_run_id is None else "42"


def test_a_subagents_program_saves_its_card_on_the_subagents_response() -> None:
    """Replay shows a card on the call of the run that saved it, so a card
    that a subagent's program shows belongs to the subagent's response."""
    turn = ConnectorTurn(MagicMock(), uuid4(), [])
    program = ToolCall(
        id="program",
        name=EXECUTE_CODE_TOOL_NAME,
        arguments={
            "code": "r = await tools.SuggestConnectors(uuids=['integration:1'])\n"
            "print(r['connectors'][0]['name'])"
        },
    )

    def child_reply(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        if any(isinstance(message, ToolResultMessage) for message in request.messages):
            return AssistantMessage(content=[TextContent(text="child done")])
        return AssistantMessage(content=[program])

    def delegate(invocation: ToolInvocation) -> ChildRunWait:
        child = Agent(
            FakeModelClient(child_reply, family=ToolFamily.CLAUDE),
            generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            tools=[
                CodeModeTool(
                    [SuggestConnectorsTool(turn)],
                    cells=CodeCells(CLAUDE_CODE_MODE),
                    limits=LIMITS,
                ).bind(ToolContext)
            ],
        )
        spawned = invocation.agents.spawn_agent(
            child, name="child", description="", messages=[], max_steps=2
        )
        return ChildRunWait(run_ids=[spawned.run_id])

    def parent_reply(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        if any(isinstance(message, ToolResultMessage) for message in request.messages):
            return AssistantMessage(content=[TextContent(text="answer")])
        return AssistantMessage(
            content=[ToolCall(id="delegate", name="delegate", arguments={})]
        )

    parent = Agent(
        FakeModelClient(parent_reply),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="delegate", description="", parameters={}
                ),
                execute=delegate,
                result_from_children=lambda *_: ToolResult(content="delegated"),
            )
        ],
    )
    coordinator = AgentCoordinator(ownership=_ResponseIds())
    with (
        patch.object(ConnectorTurn, "entries", return_value=ENTRIES),
        patch(
            f"{CONNECTOR_TOOLS}.get_session_with_current_tenant",
            lambda: nullcontext(MagicMock()),
        ),
        patch(f"{CONNECTOR_TOOLS}.list_connect_requests", return_value=[]),
        patch(f"{CONNECTOR_TOOLS}.create_question_request__no_commit") as create,
    ):
        run = parent.start(max_steps=3, coordinator=coordinator)
        assert run.result(timeout=10).output.text == "answer"
    assert coordinator.close(timeout=3)
    [call] = create.call_args_list
    assert call.kwargs["chat_message_id"] == 42
    assert call.kwargs["chat_session_id"] == turn.chat_session_id
    # The card shows on the program's call.
    assert call.kwargs["tool_call_id"] == "program"
