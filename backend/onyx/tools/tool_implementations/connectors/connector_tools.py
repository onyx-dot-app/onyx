"""The connector directory functions of a chat agent, in each model family's
shape: search the directory, and show the user a connect card that does not
pause the turn. Each app that an offer shows gets a connect request
(`question_request` row) of the call's response, which the chat's requests
dock shows until the user answers it. OpenAI models get `search_plugins`, `suggest_plugins` and
`request_connector_auth` (deferred, in the `plugins` namespace); Claude
models get `SearchMcpRegistry` and `SuggestConnectors` (immediate). The
directory is the same for both (integrations/directory.py); a signed-in
user's interactive turn has these tools, like the skill tools, with no tool
row."""

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import NamedTuple
from uuid import UUID, uuid4

from pydantic import BaseModel, JsonValue
from typing_extensions import override

from onyx.agents.tools import ToolInvocation, ToolProgress
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.db.question_request import create_question_request__no_commit
from onyx.integrations.directory import (
    PROACTIVE_INTENT,
    directory_entries,
    rank_entries,
    request_scope_step_up,
    suggested_unprompted_ids,
)
from onyx.integrations.models import (
    INTEGRATION_ENTRY_ID_PREFIX,
    DirectoryEntry,
    DirectoryState,
)
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.prompts.connector_tools import (
    CLAUDE_AUTH_NOTE,
    OPENAI_AUTH_NOTE,
    PLUGINS_NAMESPACE_DESCRIPTION,
    REQUEST_CONNECTOR_AUTH_DESCRIPTION,
    SEARCH_MCP_REGISTRY_DESCRIPTION,
    SEARCH_PLUGINS_DESCRIPTION,
    SUGGEST_CONNECTORS_DESCRIPTION,
    SUGGEST_PLUGINS_DESCRIPTION,
)
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CONNECTION_OFFER_RESPONSE_TYPE,
    CodeModeExposure,
    CodeModeFunctionName,
    CodeModeResultKind,
    CodeModeResultSpec,
    ConnectorAuthFailure,
    CustomToolCallSummary,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.connectors.models import (
    MAX_SEARCH_MCP_REGISTRY_RESULTS,
    ConnectionOffer,
    OpenedConnectRequests,
    RequestConnectorAuthArguments,
    SearchMcpRegistryArguments,
    SearchPluginsArguments,
    SuggestConnectorsArguments,
    SuggestPluginsArguments,
)
from onyx.tools.tool_implementations.question.models import (
    CONNECT_QUESTION_ID,
    CONNECTED_LABEL,
    NOT_CONNECTED_LABEL,
    ConnectTarget,
    ToolQuestion,
    ToolQuestionOption,
)

SEARCH_PLUGINS_TOOL_NAME = "search_plugins"
SUGGEST_PLUGINS_TOOL_NAME = "suggest_plugins"
REQUEST_CONNECTOR_AUTH_TOOL_NAME = "request_connector_auth"
SEARCH_MCP_REGISTRY_TOOL_NAME = "SearchMcpRegistry"
SUGGEST_CONNECTORS_TOOL_NAME = "SuggestConnectors"
PLUGINS_NAMESPACE = "plugins"
# The link id of an authentication failure whose call had no stored
# connection, such as a sign-in that only an admin sets up.
NO_CONNECTION_LINK_ID = "connection:none"

_CALL_TOOL_RESULT = (
    "A CallToolResult: `structuredContent` holds the result, `content` the "
    "same as JSON text, and `isError: True` when the call failed. A failed call "
    "returns its result and does not raise, so check `isError`."
)


class ConnectorTurn:
    """The connector directory of one turn: the user, the chat and the
    response that its offers' connect requests belong to, the integrations
    whose tools the chat loads, and the entries that this turn offered
    unprompted, which no saved call holds yet."""

    def __init__(
        self,
        user: User,
        chat_session_id: UUID | None,
        response_id: int | None,
        loaded_integration_ids: Collection[int],
    ) -> None:
        self.user = user
        self.chat_session_id = chat_session_id
        self.response_id = response_id
        self.loaded_integration_ids = frozenset(loaded_integration_ids)
        self.offered_unprompted: set[str] = set()

    def entries(self, *, with_suggestions: bool) -> list[DirectoryEntry]:
        """The directory as the user sees it now. ``with_suggestions`` reads
        the chat's saved unprompted offers, which only decide
        `may_suggest_unprompted`."""
        with get_session_with_current_tenant() as db_session:
            saved = (
                suggested_unprompted_ids(
                    db_session,
                    self.chat_session_id,
                    SUGGEST_PLUGINS_TOOL_NAME,
                    "plugin_ids",
                )
                if with_suggestions and self.chat_session_id is not None
                else set()
            )
            return directory_entries(
                self.user,
                db_session,
                loaded_integration_ids=self.loaded_integration_ids,
                suggested_unprompted=saved | self.offered_unprompted,
            )


def _result(
    tool_name: str,
    value: dict[str, JsonValue],
    *,
    offer: ConnectionOffer | None = None,
    is_error: bool = False,
    call_tool_result: bool,
) -> ToolResult:
    """A result whose content is `value` as JSON. `offer`: the connect card
    that the call shows. `call_tool_result`: a program receives an MCP
    CallToolResult with `value` as its structured content."""
    text = json.dumps(value, ensure_ascii=False)
    return ToolResult(
        content=text,
        is_error=is_error,
        details=CustomToolCallSummary(
            tool_name=tool_name,
            response_type=CONNECTION_OFFER_RESPONSE_TYPE
            if offer is not None
            else "json",
            tool_result=offer.model_dump(mode="json") if offer is not None else value,
            call_result={
                "content": [{"type": "text", "text": text}],
                "structuredContent": value,
                "isError": is_error,
            }
            if call_tool_result
            else None,
        ),
    )


def _offer(
    entries: Sequence[DirectoryEntry],
    ids: Sequence[str],
    *,
    proactive: bool,
    search_name: str,
) -> list[DirectoryEntry] | str:
    """The entries of `ids`, or why the call shows no card: an id that no
    entry has, or an unprompted offer of more than one entry or of one that
    may not be offered unprompted."""
    by_id = {entry.id: entry for entry in entries}
    unknown = [entry_id for entry_id in ids if entry_id not in by_id]
    if unknown:
        return (
            f"No app has the id {', '.join(unknown)}. Pass exact ids from "
            f"{search_name}."
        )
    offered = [by_id[entry_id] for entry_id in dict.fromkeys(ids)]
    if proactive and len(offered) > 1:
        return "Suggest one plugin at a time proactively."
    refused = [entry.id for entry in offered if not entry.may_suggest_unprompted]
    if proactive and refused:
        return (
            f"{', '.join(refused)} cannot be suggested proactively: "
            f"{search_name} gives can_proactively_suggest: false for it. Suggest "
            'it with intent "required" when the user asks for what it does.'
        )
    return offered


def _open_offer(
    turn: ConnectorTurn,
    invocation: ToolInvocation,
    entries: Sequence[DirectoryEntry],
    scopes: Sequence[str],
) -> ConnectionOffer | None:
    """Open a connect request for each entry that needs an action from the
    user: not one that is connected and loaded in this chat. The call does
    not wait for them; its progress reports them, so that their cards show
    at once. None when no entry needs a card; a turn without a saved
    response opens no requests."""
    carded = [
        entry
        for entry in entries
        if not (entry.state is DirectoryState.CONNECTED and entry.enabled_in_chat)
    ]
    if not carded:
        return None
    if turn.chat_session_id is None or turn.response_id is None:
        return ConnectionOffer(apps=carded, scopes=list(scopes))
    requests = {
        str(uuid4()): ToolQuestion(
            id=CONNECT_QUESTION_ID,
            header="Connect",
            question=f"Connect {entry.name}?",
            options=[
                ToolQuestionOption(
                    label=CONNECTED_LABEL,
                    description=f"Use {entry.name} in this chat.",
                ),
                ToolQuestionOption(
                    label=NOT_CONNECTED_LABEL,
                    description="Continue without it.",
                ),
            ],
            connect=ConnectTarget(
                integration_id=entry.integration_id,
                catalog_key=entry.catalog_key,
                name=entry.name,
                needs_admin=entry.state is DirectoryState.NOT_AVAILABLE,
                scopes=list(scopes),
            ),
        )
        for entry in carded
    }
    # A program's call shows its requests on the program's call, as replay
    # does by the call's index.
    tool_call_id = (
        invocation.call_id.rpartition(":")[0]
        if invocation.in_program
        else invocation.call_id
    )
    # The run that made the call owns its requests, a subagent's included, so
    # replay shows each card on that run's call.
    response_id = (
        int(invocation.nested_calls.run_id)
        if invocation.nested_calls is not None
        else turn.response_id
    )
    with get_session_with_current_tenant() as db_session:
        for request_id, question in requests.items():
            create_question_request__no_commit(
                db_session,
                question_request_id=UUID(request_id),
                chat_session_id=turn.chat_session_id,
                chat_message_id=response_id,
                tool_call_id=tool_call_id,
                questions=[question.model_dump(mode="json")],
            )
        db_session.commit()
    invocation.update(
        ToolProgress(
            details=OpenedConnectRequests(tool_call_id=tool_call_id, requests=requests)
        )
    )
    return ConnectionOffer(
        apps=carded, scopes=list(scopes), question_request_ids=list(requests)
    )


class ConnectorTool(Tool):
    """A connector directory function of one model family."""

    id = None
    rank = ToolRank.CONNECTORS
    ARGUMENTS: type[BaseModel]
    STRICT = False

    def __init__(self, turn: ConnectorTurn) -> None:
        self.turn = turn

    @override
    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.ARGUMENTS, strict=self.STRICT
        )


class _PluginTool(ConnectorTool):
    """A deferred function of the `plugins` namespace (OpenAI models)."""

    STRICT = True
    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_result = CodeModeResultSpec(
        kind=CodeModeResultKind.MCP, returns=_CALL_TOOL_RESULT
    )

    @property
    @override
    def code_mode_function_name(self) -> CodeModeFunctionName:
        return CodeModeFunctionName(
            name=self.name,
            namespace=PLUGINS_NAMESPACE,
            namespace_description=PLUGINS_NAMESPACE_DESCRIPTION,
            qualified_name=self.name,
        )

    def _shown(
        self,
        invocation: ToolInvocation,
        entries: Sequence[DirectoryEntry],
        ids: Sequence[str],
        *,
        proactive: bool,
        scopes: Sequence[str] = (),
    ) -> ToolResult:
        offered = _offer(
            entries,
            ids,
            proactive=proactive,
            search_name=SEARCH_PLUGINS_TOOL_NAME,
        )
        if isinstance(offered, str):
            return _result(
                self.name, {"error": offered}, is_error=True, call_tool_result=True
            )
        if proactive:
            self.turn.offered_unprompted.update(entry.id for entry in offered)
        offer = _open_offer(self.turn, invocation, offered, scopes)
        shown = offer.apps if offer is not None else []
        return _result(
            self.name,
            {
                "shown": [entry.id for entry in shown],
                "enabled_in_chat": [
                    entry.id for entry in offered if entry not in shown
                ],
                "message": "The user sees a card for each shown plugin in the "
                "conversation. Continue with independent work; you are "
                "informed when the user connects.",
            },
            offer=offer,
            call_tool_result=True,
        )


class SearchPluginsTool(_PluginTool):
    name = SEARCH_PLUGINS_TOOL_NAME
    display_name = "Search plugins"
    description = SEARCH_PLUGINS_DESCRIPTION
    ARGUMENTS = SearchPluginsArguments

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(SearchPluginsArguments, invocation.arguments)
        entries = rank_entries(
            self.turn.entries(with_suggestions=True), args.query, args.limit
        )
        return _result(
            self.name,
            {
                "plugins": [
                    {
                        "id": entry.id,
                        "name": entry.name,
                        "description": entry.description,
                        "tool_names": list(entry.sample_tools),
                        "state": entry.state.value,
                        "enabled_in_chat": entry.enabled_in_chat,
                        "can_proactively_suggest": entry.may_suggest_unprompted,
                    }
                    for entry in entries
                ]
            },
            call_tool_result=True,
        )


class SuggestPluginsTool(_PluginTool):
    name = SUGGEST_PLUGINS_TOOL_NAME
    display_name = "Suggest plugins"
    description = SUGGEST_PLUGINS_DESCRIPTION
    ARGUMENTS = SuggestPluginsArguments

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(SuggestPluginsArguments, invocation.arguments)
        proactive = args.intent == PROACTIVE_INTENT
        return self._shown(
            invocation,
            self.turn.entries(with_suggestions=proactive),
            args.plugin_ids,
            proactive=proactive,
        )


class RequestConnectorAuthTool(_PluginTool):
    name = REQUEST_CONNECTOR_AUTH_TOOL_NAME
    display_name = "Request connector sign-in"
    description = REQUEST_CONNECTOR_AUTH_DESCRIPTION
    ARGUMENTS = RequestConnectorAuthArguments

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(RequestConnectorAuthArguments, invocation.arguments)
        integration_id = args.connector_id.removeprefix(INTEGRATION_ENTRY_ID_PREFIX)
        if not (
            args.connector_id.startswith(INTEGRATION_ENTRY_ID_PREFIX)
            and integration_id.isdigit()
        ):
            return _result(
                self.name,
                {
                    "error": f"{args.connector_id} is not a connector_id of a "
                    "connector authentication error."
                },
                is_error=True,
                call_tool_result=True,
            )
        if args.requested_scopes:
            # The next sign-in asks for the scopes that the connection lacks,
            # so the card offers Reconnect.
            request_scope_step_up(self.turn.user, int(integration_id))
        return self._shown(
            invocation,
            self.turn.entries(with_suggestions=False),
            [args.connector_id],
            proactive=False,
            scopes=args.requested_scopes or [],
        )


def _registry_entry(entry: DirectoryEntry) -> dict[str, JsonValue]:
    return {
        "directoryUuid": entry.id,
        "name": entry.name,
        "description": entry.description,
        "toolNames": list(entry.sample_tools),
        "installState": entry.state.value,
        "enabledInChat": entry.enabled_in_chat,
    }


class SearchMcpRegistryTool(ConnectorTool):
    name = SEARCH_MCP_REGISTRY_TOOL_NAME
    display_name = "Search connectors"
    description = SEARCH_MCP_REGISTRY_DESCRIPTION
    ARGUMENTS = SearchMcpRegistryArguments
    code_mode_exposure = CodeModeExposure.IMMEDIATE
    code_mode_result = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(SearchMcpRegistryArguments, invocation.arguments)
        entries = rank_entries(
            self.turn.entries(with_suggestions=False),
            " ".join(args.keywords),
            MAX_SEARCH_MCP_REGISTRY_RESULTS,
        )
        return _result(
            self.name,
            {"results": [_registry_entry(entry) for entry in entries]},
            call_tool_result=False,
        )


class SuggestConnectorsTool(ConnectorTool):
    name = SUGGEST_CONNECTORS_TOOL_NAME
    display_name = "Suggest connectors"
    description = SUGGEST_CONNECTORS_DESCRIPTION
    ARGUMENTS = SuggestConnectorsArguments
    code_mode_exposure = CodeModeExposure.IMMEDIATE
    code_mode_result = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(SuggestConnectorsArguments, invocation.arguments)
        offered = _offer(
            self.turn.entries(with_suggestions=False),
            args.uuids,
            proactive=False,
            search_name=SEARCH_MCP_REGISTRY_TOOL_NAME,
        )
        if isinstance(offered, str):
            return _result(
                self.name, {"error": offered}, is_error=True, call_tool_result=False
            )
        return _result(
            self.name,
            {"connectors": [_registry_entry(entry) for entry in offered]},
            offer=_open_offer(self.turn, invocation, offered, ()),
            call_tool_result=False,
        )


def _openai_auth_note(
    failure: ConnectorAuthFailure, called_name: Callable[[str], str]
) -> str:
    return OPENAI_AUTH_NOTE.format(
        connector_id=f"{INTEGRATION_ENTRY_ID_PREFIX}{failure.integration_id}",
        link_id=f"connection:{failure.connection_id}"
        if failure.connection_id is not None
        else NO_CONNECTION_LINK_ID,
        scopes=json.dumps(failure.missing_scopes),
        request_auth=called_name(REQUEST_CONNECTOR_AUTH_TOOL_NAME),
        name=failure.integration_name,
    )


def _claude_auth_note(
    failure: ConnectorAuthFailure, called_name: Callable[[str], str]
) -> str:
    return CLAUDE_AUTH_NOTE.format(
        server_id=f"{INTEGRATION_ENTRY_ID_PREFIX}{failure.integration_id}",
        suggest=called_name(SUGGEST_CONNECTORS_TOOL_NAME),
        name=failure.integration_name,
    )


class ConnectorShape(NamedTuple):
    """A family's connector functions, and the text that an integration's
    authentication failure ends with, which names the function that shows
    the connect card as the agent calls it (`called_name`)."""

    tools: tuple[type[ConnectorTool], ...]
    auth_note: Callable[[ConnectorAuthFailure, Callable[[str], str]], str]


CONNECTOR_SHAPES: Mapping[ToolFamily, ConnectorShape] = {
    ToolFamily.OPENAI: ConnectorShape(
        tools=(SearchPluginsTool, SuggestPluginsTool, RequestConnectorAuthTool),
        auth_note=_openai_auth_note,
    ),
    ToolFamily.CLAUDE: ConnectorShape(
        tools=(SearchMcpRegistryTool, SuggestConnectorsTool),
        auth_note=_claude_auth_note,
    ),
}
