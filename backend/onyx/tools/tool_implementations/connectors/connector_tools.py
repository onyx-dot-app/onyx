"""The connector directory functions of a chat agent, in each model family's
shape: search the directory, and show the user a connect card that does not
pause the turn. Each app that an offer shows gets a connect request
(`question_request` row) of the response of the run that made the call, which
the chat's requests dock shows until the user answers it. OpenAI models get
`search_plugins`, `suggest_plugins` and `request_connector_auth` (deferred,
in the `plugins` namespace); Claude models get `SearchMcpRegistry` and
`SuggestConnectors` (immediate). The directory is the same for both
(integrations/directory.py); a signed-in user's interactive turn has these
tools, like the skill tools, with no tool row."""

import json
from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple
from uuid import UUID, uuid4

from pydantic import BaseModel, JsonValue
from typing_extensions import override

from onyx.agents.tools import ToolInvocation, ToolProgress
from onyx.db.chat import get_chat_session_by_id
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import QuestionOutcome
from onyx.db.models import User
from onyx.db.question_request import (
    create_question_request__no_commit,
    list_connect_requests,
    resolve_question_requests__no_commit,
)
from onyx.integrations.chat_tools import chat_integration_ids
from onyx.integrations.directory import directory_entries, rank_entries
from onyx.integrations.models import (
    CATALOG_ENTRY_ID_PREFIX,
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
    CallToolResultBuilder,
    CodeModeExposure,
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
    PluginEntry,
    PluginOfferResult,
    RequestConnectorAuthArguments,
    SearchMcpRegistryArguments,
    SearchPluginsArguments,
    SearchPluginsResult,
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
PROACTIVE_INTENT = "proactive"
# The link id of an authentication failure whose call had no stored
# connection, such as a sign-in that only an admin sets up.
NO_CONNECTION_LINK_ID = "connection:none"

_SEARCH_PLUGINS_RESULT = CallToolResultBuilder(
    SearchPluginsResult,
    returns="A CallToolResult: `structuredContent` holds `plugins`, and "
    "`error` when the search failed (then `isError` is true); `content` holds "
    "the same as JSON text.",
)
_PLUGIN_OFFER_RESULT = CallToolResultBuilder(
    PluginOfferResult,
    returns="A CallToolResult: `structuredContent` holds `shown` (the plugins "
    "whose card the user sees), `enabled_in_chat` (the plugins that are ready "
    "in this chat), `message`, and `error` when the call showed no card (then "
    "`isError` is true); `content` holds the same as JSON text.",
)


def _entry_id(target: ConnectTarget) -> str:
    return (
        f"{INTEGRATION_ENTRY_ID_PREFIX}{target.integration_id}"
        if target.integration_id is not None
        else f"{CATALOG_ENTRY_ID_PREFIX}{target.catalog_key}"
    )


class ConnectorTurn:
    """The connector directory of one turn: the user, the chat that its
    offers' connect requests belong to, the turn's tools, and the entries
    that this turn offered unprompted. `tools` is the turn's shared tool
    list, so an integration connected during the turn counts as loaded."""

    def __init__(
        self,
        user: User,
        chat_session_id: UUID,
        tools: Sequence[Tool],
    ) -> None:
        self.user = user
        self.chat_session_id = chat_session_id
        self.tools = tools
        self.offered_unprompted: set[str] = set()

    @property
    def loaded_integration_ids(self) -> set[int]:
        """The integrations whose tools the turn has now."""
        return {
            tool.integration_action.integration_id
            for tool in self.tools
            if tool.integration_action is not None
        }

    def entries(self) -> list[DirectoryEntry]:
        """The directory as the user sees it now in this chat."""
        with get_session_with_current_tenant() as db_session:
            chat_session = get_chat_session_by_id(
                self.chat_session_id, self.user.id, db_session
            )
            suggested = {
                _entry_id(target)
                for request in list_connect_requests(db_session, chat_session.id)
                if (
                    target := ConnectTarget.model_validate(
                        request.questions[0]["connect"]
                    )
                ).proactive
            }
            return directory_entries(
                self.user,
                db_session,
                loaded_integration_ids=self.loaded_integration_ids,
                available_integration_ids=chat_integration_ids(
                    db_session, self.user, chat_session
                ),
                suggested_unprompted=suggested | self.offered_unprompted,
            )


def _summary(
    tool_name: str,
    value: BaseModel | dict[str, JsonValue],
    offer: ConnectionOffer | None,
) -> CustomToolCallSummary:
    """The call's step: the apps that it offered, or its result."""
    return CustomToolCallSummary(
        tool_name=tool_name,
        response_type=CONNECTION_OFFER_RESPONSE_TYPE if offer is not None else "json",
        tool_result=offer.model_dump(mode="json")
        if offer is not None
        else value.model_dump(mode="json")
        if isinstance(value, BaseModel)
        else value,
    )


def _offer(
    turn: ConnectorTurn,
    ids: Sequence[str],
    *,
    proactive: bool,
    search_name: str,
) -> list[DirectoryEntry] | str:
    """The entries of `ids`, or why the call shows no card: an id that no
    entry has, an app whose Connect this chat would refuse, or an unprompted
    offer of more than one entry, of a second one in the turn, or of one that
    may not be offered unprompted."""
    by_id = {entry.id: entry for entry in turn.entries()}
    unknown = [entry_id for entry_id in ids if entry_id not in by_id]
    if unknown:
        return (
            f"No app has the id {', '.join(unknown)}. Pass exact ids from "
            f"{search_name}."
        )
    offered = [by_id[entry_id] for entry_id in dict.fromkeys(ids)]
    unusable = [
        entry.name
        for entry in offered
        if entry.state in (DirectoryState.CONNECTED, DirectoryState.NOT_CONNECTED)
        and not entry.enabled_in_chat
        and not entry.available_in_chat
    ]
    if unusable:
        return (
            f"This chat does not load {', '.join(unusable)}, so a card cannot "
            "connect it here."
        )
    if not proactive:
        return offered
    if len(offered) > 1 or turn.offered_unprompted:
        return "Suggest one plugin proactively in a turn."
    refused = [entry.id for entry in offered if not entry.may_suggest_unprompted]
    if refused:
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
    *,
    proactive: bool = False,
) -> ConnectionOffer | None:
    """Open a connect request on the response of the run that made the call
    for each entry that needs an action from the user, not one that is
    connected and loaded in this chat. The new request replaces the chat's
    open requests of the same app, which end as CANCELLED, so the chat has at
    most one open card per app, the newest. A replaced card that the task
    needed keeps the new one needed (not proactive). The call does not wait
    for them; its progress reports them, so that their cards show at once.
    None when no entry needs a card; a call outside a run opens no
    requests."""
    carded = [
        entry
        for entry in entries
        if not (entry.state is DirectoryState.CONNECTED and entry.enabled_in_chat)
    ]
    if not carded:
        return None
    if invocation.run_id is None:
        return ConnectionOffer(apps=carded, scopes=list(scopes))
    # A program's call shows its requests on the program's call, as replay
    # does by the call's index.
    tool_call_id = (
        invocation.call_id.rpartition(":")[0]
        if invocation.in_program
        else invocation.call_id
    )
    carded_ids = {entry.id for entry in carded}
    with get_session_with_current_tenant() as db_session:
        replaced: dict[str, list[tuple[UUID, ConnectTarget]]] = {}
        for request in list_connect_requests(
            db_session, turn.chat_session_id, open_only=True
        ):
            target = ConnectTarget.model_validate(request.questions[0]["connect"])
            if (entry_id := _entry_id(target)) in carded_ids:
                replaced.setdefault(entry_id, []).append((request.id, target))
        if replaced:
            resolve_question_requests__no_commit(
                db_session,
                QuestionOutcome.CANCELLED,
                question_request_ids=[
                    request_id
                    for requests in replaced.values()
                    for request_id, _ in requests
                ],
            )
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
                    proactive=proactive
                    and all(
                        target.proactive for _, target in replaced.get(entry.id, [])
                    ),
                ),
            )
            for entry in carded
        }
        for request_id, question in requests.items():
            create_question_request__no_commit(
                db_session,
                question_request_id=UUID(request_id),
                chat_session_id=turn.chat_session_id,
                # In a chat, a run's ID is its response's ID.
                chat_message_id=int(invocation.run_id),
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
    ARGUMENTS: type[BaseModel]
    STRICT = False

    def __init__(self, turn: ConnectorTurn) -> None:
        self.turn = turn

    @override
    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.ARGUMENTS, strict=self.STRICT
        )


class _PluginOfferTool(ConnectorTool):
    """A deferred function of the `plugins` namespace (OpenAI models) that
    shows connect cards."""

    STRICT = True
    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = PLUGINS_NAMESPACE
    code_mode_namespace_description = PLUGINS_NAMESPACE_DESCRIPTION
    code_mode_result = _PLUGIN_OFFER_RESULT.spec

    def _shown(
        self,
        invocation: ToolInvocation,
        ids: Sequence[str],
        *,
        proactive: bool,
        scopes: Sequence[str] = (),
    ) -> ToolResult:
        offered = _offer(
            self.turn, ids, proactive=proactive, search_name=SEARCH_PLUGINS_TOOL_NAME
        )
        if isinstance(offered, str):
            refusal = PluginOfferResult(error=offered)
            return _PLUGIN_OFFER_RESULT.result(
                refusal, is_error=True, details=_summary(self.name, refusal, None)
            )
        if proactive:
            self.turn.offered_unprompted.update(entry.id for entry in offered)
        offer = _open_offer(self.turn, invocation, offered, scopes, proactive=proactive)
        shown = offer.apps if offer is not None else []
        value = PluginOfferResult(
            shown=[entry.id for entry in shown],
            enabled_in_chat=[entry.id for entry in offered if entry not in shown],
            message="The user sees a card for each shown plugin in the "
            "conversation. Continue with independent work; you are informed "
            "when the user connects.",
        )
        return _PLUGIN_OFFER_RESULT.result(
            value, details=_summary(self.name, value, offer)
        )


class SearchPluginsTool(ConnectorTool):
    rank = ToolRank.CONNECTOR_SEARCH
    name = SEARCH_PLUGINS_TOOL_NAME
    display_name = "Search plugins"
    description = SEARCH_PLUGINS_DESCRIPTION
    ARGUMENTS = SearchPluginsArguments
    STRICT = True
    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = PLUGINS_NAMESPACE
    code_mode_namespace_description = PLUGINS_NAMESPACE_DESCRIPTION
    code_mode_result = _SEARCH_PLUGINS_RESULT.spec

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(SearchPluginsArguments, invocation.arguments)
        value = SearchPluginsResult(
            plugins=[
                PluginEntry(
                    id=entry.id,
                    name=entry.name,
                    description=entry.description,
                    tool_names=list(entry.sample_tools),
                    state=entry.state,
                    enabled_in_chat=entry.enabled_in_chat,
                    available_in_chat=entry.available_in_chat,
                    can_proactively_suggest=entry.may_suggest_unprompted,
                )
                for entry in rank_entries(self.turn.entries(), args.query, args.limit)
            ]
        )
        return _SEARCH_PLUGINS_RESULT.result(
            value, details=_summary(self.name, value, None)
        )


class SuggestPluginsTool(_PluginOfferTool):
    rank = ToolRank.CONNECTOR_SUGGEST
    name = SUGGEST_PLUGINS_TOOL_NAME
    display_name = "Suggest plugins"
    description = SUGGEST_PLUGINS_DESCRIPTION
    ARGUMENTS = SuggestPluginsArguments

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(SuggestPluginsArguments, invocation.arguments)
        return self._shown(
            invocation, args.plugin_ids, proactive=args.intent == PROACTIVE_INTENT
        )


class RequestConnectorAuthTool(_PluginOfferTool):
    """Shows the card of an app whose call failed to authenticate. Only a
    server's refusal of a call changes the connection's state; this call
    shows the card."""

    rank = ToolRank.CONNECTOR_AUTH
    name = REQUEST_CONNECTOR_AUTH_TOOL_NAME
    display_name = "Request connector sign-in"
    description = REQUEST_CONNECTOR_AUTH_DESCRIPTION
    ARGUMENTS = RequestConnectorAuthArguments

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(RequestConnectorAuthArguments, invocation.arguments)
        return self._shown(
            invocation,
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
        "availableInChat": entry.available_in_chat,
    }


def _registry_result(
    tool_name: str,
    value: dict[str, JsonValue],
    *,
    offer: ConnectionOffer | None = None,
    is_error: bool = False,
) -> ToolResult:
    """A Claude-family result: `value` as a JSON object."""
    return ToolResult(
        content=json.dumps(value, ensure_ascii=False),
        is_error=is_error,
        details=_summary(tool_name, value, offer),
    )


class SearchMcpRegistryTool(ConnectorTool):
    rank = ToolRank.CONNECTOR_SEARCH
    name = SEARCH_MCP_REGISTRY_TOOL_NAME
    display_name = "Search connectors"
    description = SEARCH_MCP_REGISTRY_DESCRIPTION
    ARGUMENTS = SearchMcpRegistryArguments
    code_mode_exposure = CodeModeExposure.IMMEDIATE
    code_mode_result = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(SearchMcpRegistryArguments, invocation.arguments)
        entries = rank_entries(
            self.turn.entries(),
            " ".join(args.keywords),
            MAX_SEARCH_MCP_REGISTRY_RESULTS,
        )
        return _registry_result(
            self.name, {"results": [_registry_entry(entry) for entry in entries]}
        )


class SuggestConnectorsTool(ConnectorTool):
    rank = ToolRank.CONNECTOR_SUGGEST
    name = SUGGEST_CONNECTORS_TOOL_NAME
    display_name = "Suggest connectors"
    description = SUGGEST_CONNECTORS_DESCRIPTION
    ARGUMENTS = SuggestConnectorsArguments
    code_mode_exposure = CodeModeExposure.IMMEDIATE
    code_mode_result = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(SuggestConnectorsArguments, invocation.arguments)
        offered = _offer(
            self.turn,
            args.uuids,
            proactive=False,
            search_name=SEARCH_MCP_REGISTRY_TOOL_NAME,
        )
        if isinstance(offered, str):
            return _registry_result(self.name, {"error": offered}, is_error=True)
        return _registry_result(
            self.name,
            {"connectors": [_registry_entry(entry) for entry in offered]},
            offer=_open_offer(self.turn, invocation, offered, ()),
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
