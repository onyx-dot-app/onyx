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
from uuid import UUID

from pydantic import BaseModel, JsonValue
from sqlalchemy.orm import Session
from typing_extensions import override

from onyx.agents.tools import ToolInvocation, ToolProgress
from onyx.chat.connections import card_agent
from onyx.chat.delegation import MAX_DELEGATED_NAME_CHARS
from onyx.db.chat import get_chat_session_by_id, lock_agent
from onyx.db.chat_connections import list_offers, offer_apps__no_commit
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.integrations.chat_tools import chat_apps
from onyx.integrations.directory import directory_entries, rank_entries
from onyx.integrations.models import (
    INTEGRATION_ENTRY_ID_PREFIX,
    DirectoryEntry,
    DirectoryState,
)
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.prompts.connector_tools import (
    CLAUDE_AUTH_NOTE,
    CONNECT_ASKED_BY_AGENT_NOTE,
    OPENAI_AUTH_NOTE,
    PLUGINS_NAMESPACE_DESCRIPTION,
    REQUEST_CONNECTOR_AUTH_DESCRIPTION,
    SEARCH_MCP_REGISTRY_DESCRIPTION,
    SEARCH_PLUGINS_DESCRIPTION,
    SUGGEST_CONNECTORS_DESCRIPTION,
    SUGGEST_PLUGINS_DESCRIPTION,
)
from onyx.tools.constants import SEARCH_PLUGINS_TOOL_NAME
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
from onyx.tools.tool_implementations.question.models import ConnectTarget
from onyx.utils.text_processing import shorten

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


class ConnectorTurn:
    """The connector directory of one turn: the user, the chat that its
    offers' connect cards belong to, and the integrations that this turn
    offered unprompted. `agent_id`: the agent that Onyx called, whose links
    pick the integrations that its cards can connect; None for the chat's
    agent."""

    def __init__(
        self, user: User, chat_session_id: UUID, agent_id: int | None = None
    ) -> None:
        self.user = user
        self.chat_session_id = chat_session_id
        self.agent_id = agent_id
        self.offered_unprompted: set[int] = set()

    def entries(self) -> list[DirectoryEntry]:
        """The directory as the user sees it now in this chat."""
        with get_session_with_current_tenant() as db_session:
            chat_session = get_chat_session_by_id(
                self.chat_session_id, self.user.id, db_session
            )
            return directory_entries(
                self.user,
                db_session,
                apps=chat_apps(db_session, self.user, chat_session, self.agent_id),
                suggested_unprompted={
                    offer.target.integration_id
                    for offer in list_offers(db_session, chat_session.id)
                    if offer.target.proactive
                }
                | self.offered_unprompted,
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
    """Open a connect card on the response of the run that made the call for
    each entry that needs an action from the user, not one that is enabled
    in this chat (db/chat_connections.py:offer_apps__no_commit).
    The call does not wait for them; its progress reports them, so that their
    cards show at once. None when no entry needs a card; a call outside a run
    opens no cards."""
    carded = [entry for entry in entries if not entry.enabled_in_chat]
    if not carded:
        return None
    if invocation.run_id is None:
        return ConnectionOffer(apps=carded, scopes=list(scopes))
    # A program's call shows its cards on the program's call, as replay does
    # by the call's index.
    tool_call_id = (
        invocation.call_id.rpartition(":")[0]
        if invocation.in_program
        else invocation.call_id
    )
    with get_session_with_current_tenant() as db_session:
        # Under the chat's lock, so that no other agent's card opens between
        # this check and the offer, which would cancel it.
        lock_agent(db_session, str(turn.chat_session_id))
        asked_by = _asked_by_other_agents(db_session, turn, carded)
        carded = [entry for entry in carded if entry.id not in asked_by]
        if not carded:
            return ConnectionOffer(
                apps=[], scopes=list(scopes), asked_by=asked_by or None
            )
        cards, superseded = offer_apps__no_commit(
            db_session,
            chat_session_id=turn.chat_session_id,
            # In a chat, a run's ID is its response's ID.
            response_id=int(invocation.run_id),
            tool_call_id=tool_call_id,
            targets=[
                ConnectTarget(
                    integration_id=entry.integration_id,
                    name=entry.name,
                    needs_admin=entry.state is DirectoryState.NOT_AVAILABLE,
                    scopes=list(scopes),
                    proactive=proactive,
                    agent_id=turn.agent_id,
                )
                for entry in carded
            ],
        )
        db_session.commit()
    invocation.update(
        ToolProgress(
            details=OpenedConnectRequests(
                tool_call_id=tool_call_id, requests=cards, superseded=superseded
            )
        )
    )
    return ConnectionOffer(
        apps=carded,
        scopes=list(scopes),
        question_request_ids=list(cards),
        asked_by=asked_by or None,
    )


def _asked_by_other_agents(
    db_session: Session, turn: ConnectorTurn, entries: Sequence[DirectoryEntry]
) -> dict[str, str]:
    """For the chat's agent: the entries whose app an open card of another
    agent (one that the user named or that Onyx called) asks for, with that
    agent's name. That agent goes on after the user connects, so the chat's
    agent must not replace its card or do its task. A card whose agent the
    user can no longer use, or whose links no longer give the app, cannot be
    connected, so it holds nothing."""
    if turn.agent_id is not None:
        return {}
    held = {
        offer.target.integration_id: offer.target.agent_id
        for offer in list_offers(db_session, turn.chat_session_id)
        if offer.outcome is None and offer.target.agent_id is not None
    }
    wanted = {
        entry.id: (entry.integration_id, held[entry.integration_id])
        for entry in entries
        if entry.integration_id in held
    }
    if not wanted:
        return {}
    chat_session = get_chat_session_by_id(
        turn.chat_session_id, turn.user.id, db_session
    )
    names: dict[str, str] = {}
    for entry_id, (integration_id, agent_id) in wanted.items():
        agent = (
            card_agent(db_session, turn.user, chat_session, agent_id)
            if agent_id is not None
            else None
        )
        if (
            agent is not None
            and integration_id
            in chat_apps(db_session, turn.user, chat_session, agent_id).loaded
        ):
            names[entry_id] = shorten(
                agent.name, MAX_DELEGATED_NAME_CHARS, one_line=True
            )
    return names


def asked_by_note(
    asked_by: Mapping[str, str], entries: Sequence[DirectoryEntry]
) -> str:
    """What the chat's agent reads for apps that another agent asked for."""
    return " ".join(
        CONNECT_ASKED_BY_AGENT_NOTE.format(
            app=shorten(entry.name, MAX_DELEGATED_NAME_CHARS, one_line=True),
            agent=asked_by[entry.id],
        )
        for entry in entries
        if entry.id in asked_by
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
            self.turn.offered_unprompted.update(
                entry.integration_id for entry in offered
            )
        offer = _open_offer(self.turn, invocation, offered, scopes, proactive=proactive)
        shown = offer.apps if offer is not None else []
        asked_by = (offer.asked_by if offer is not None else None) or {}
        value = PluginOfferResult(
            shown=[entry.id for entry in shown],
            enabled_in_chat=[
                entry.id
                for entry in offered
                if entry not in shown and entry.id not in asked_by
            ],
            message=" ".join(
                part
                for part in (
                    "The user sees a card for each shown plugin in the "
                    "conversation. Continue with independent work; you are "
                    "informed when the user connects."
                    if shown
                    else "",
                    asked_by_note(asked_by, offered),
                )
                if part
            )
            or None,
        )
        return _PLUGIN_OFFER_RESULT.result(
            value, details=_summary(self.name, value, offer)
        )


class SearchPluginsTool(ConnectorTool):
    read_only = True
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
    read_only = True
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
        offer = _open_offer(self.turn, invocation, offered, ())
        value: dict[str, JsonValue] = {
            "connectors": [_registry_entry(entry) for entry in offered]
        }
        if offer is not None and offer.asked_by:
            value["note"] = asked_by_note(offer.asked_by, offered)
        return _registry_result(self.name, value, offer=offer)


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
