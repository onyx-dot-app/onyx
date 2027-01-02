from typing import Annotated, Literal

from pydantic import BaseModel, Field

from onyx.integrations.models import DirectoryEntry, DirectoryState
from onyx.prompts.connector_tools import (
    REQUEST_CONNECTOR_AUTH_CONNECTOR_DESCRIPTION,
    REQUEST_CONNECTOR_AUTH_LINK_DESCRIPTION,
    REQUEST_CONNECTOR_AUTH_SCOPES_DESCRIPTION,
    SEARCH_MCP_REGISTRY_KEYWORDS_DESCRIPTION,
    SEARCH_PLUGINS_LIMIT_DESCRIPTION,
    SEARCH_PLUGINS_QUERY_DESCRIPTION,
    SUGGEST_CONNECTORS_UUIDS_DESCRIPTION,
    SUGGEST_PLUGINS_IDS_DESCRIPTION,
    SUGGEST_PLUGINS_INTENT_DESCRIPTION,
)
from onyx.tools.tool_implementations.question.models import (
    MAX_QUESTIONS_BYTES,
    ToolQuestion,
)
from onyx.utils.pydantic_util import OMITTED_WHEN_NONE

MAX_SEARCH_PLUGINS_RESULTS = 50
MAX_SUGGESTED_PLUGINS = 3
MAX_SEARCH_MCP_REGISTRY_RESULTS = 20
# The scopes that one sign-in card asks for: with at most this many of at
# most this many characters each, a card's scopes stay within the size of a
# question card (MAX_QUESTIONS_BYTES).
MAX_REQUESTED_SCOPES = 32
MAX_REQUESTED_SCOPE_CHARS = MAX_QUESTIONS_BYTES // MAX_REQUESTED_SCOPES

_DirectoryKeyword = Annotated[str, Field(min_length=1, max_length=64)]
_Scope = Annotated[str, Field(min_length=1, max_length=MAX_REQUESTED_SCOPE_CHARS)]


class SearchPluginsArguments(BaseModel):
    query: str = Field(description=SEARCH_PLUGINS_QUERY_DESCRIPTION)
    limit: int = Field(
        default=MAX_SEARCH_PLUGINS_RESULTS,
        ge=1,
        le=MAX_SEARCH_PLUGINS_RESULTS,
        description=SEARCH_PLUGINS_LIMIT_DESCRIPTION,
    )


class SuggestPluginsArguments(BaseModel):
    intent: Literal["required", "proactive"] = Field(
        description=SUGGEST_PLUGINS_INTENT_DESCRIPTION
    )
    plugin_ids: list[str] = Field(
        min_length=1,
        max_length=MAX_SUGGESTED_PLUGINS,
        description=SUGGEST_PLUGINS_IDS_DESCRIPTION,
    )


class RequestConnectorAuthArguments(BaseModel):
    connector_id: str = Field(description=REQUEST_CONNECTOR_AUTH_CONNECTOR_DESCRIPTION)
    target_link_id: str = Field(description=REQUEST_CONNECTOR_AUTH_LINK_DESCRIPTION)
    requested_scopes: list[_Scope] | None = Field(
        default=None,
        max_length=MAX_REQUESTED_SCOPES,
        description=REQUEST_CONNECTOR_AUTH_SCOPES_DESCRIPTION,
    )


class SearchMcpRegistryArguments(BaseModel):
    keywords: list[_DirectoryKeyword] = Field(
        min_length=1, max_length=8, description=SEARCH_MCP_REGISTRY_KEYWORDS_DESCRIPTION
    )


class SuggestConnectorsArguments(BaseModel):
    uuids: list[_DirectoryKeyword] = Field(
        min_length=1, max_length=32, description=SUGGEST_CONNECTORS_UUIDS_DESCRIPTION
    )


class PluginEntry(BaseModel):
    """A `search_plugins` result."""

    id: str
    name: str
    description: str
    tool_names: list[str]
    state: DirectoryState
    enabled_in_chat: bool
    available_in_chat: bool
    can_proactively_suggest: bool


class SearchPluginsResult(BaseModel):
    plugins: list[PluginEntry] = []
    error: str | None = None


class PluginOfferResult(BaseModel):
    """The result of `suggest_plugins` and `request_connector_auth`."""

    # The plugins whose card the user sees.
    shown: list[str] = []
    # The plugins that are connected and loaded in this chat: no card.
    enabled_in_chat: list[str] = []
    message: str | None = None
    error: str | None = None


class ConnectionOffer(BaseModel):
    """The apps that an offer shows a connect card for, the scopes that a
    new sign-in asks for, and the connect requests (`question_request.id`)
    that it opened. Each request replaces the chat's open card of its
    app."""

    apps: list[DirectoryEntry]
    scopes: list[str] = []
    question_request_ids: list[str] = []
    # For the chat's agent: the apps (entry ID) that another agent's open
    # card already asks for, with that agent's name. They get no new card.
    asked_by: Annotated[dict[str, str] | None, OMITTED_WHEN_NONE] = None


class OpenedConnectRequests(BaseModel):
    """The connect requests that an offer opened, by request ID, and the
    open ones of the same apps that they superseded, which the call's
    progress reports, so that the cards show and leave while the turn goes
    on. `tool_call_id` is the call that the requests belong to: a program's
    call for a call that the program made."""

    type: Literal["opened_connect_requests"] = "opened_connect_requests"
    tool_call_id: str
    requests: dict[str, ToolQuestion]
    superseded: list[str] = []
