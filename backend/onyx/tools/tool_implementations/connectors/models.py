from typing import Annotated, Literal

from pydantic import BaseModel, Field

from onyx.integrations.models import DirectoryEntry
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
from onyx.tools.tool_implementations.question.models import ToolQuestion

MAX_SEARCH_PLUGINS_RESULTS = 50
MAX_SUGGESTED_PLUGINS = 3
MAX_SEARCH_MCP_REGISTRY_RESULTS = 20

_DirectoryKeyword = Annotated[str, Field(min_length=1, max_length=64)]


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
    requested_scopes: list[str] | None = Field(
        default=None, description=REQUEST_CONNECTOR_AUTH_SCOPES_DESCRIPTION
    )


class SearchMcpRegistryArguments(BaseModel):
    keywords: list[_DirectoryKeyword] = Field(
        min_length=1, max_length=8, description=SEARCH_MCP_REGISTRY_KEYWORDS_DESCRIPTION
    )


class SuggestConnectorsArguments(BaseModel):
    uuids: list[_DirectoryKeyword] = Field(
        min_length=1, max_length=32, description=SUGGEST_CONNECTORS_UUIDS_DESCRIPTION
    )


class ConnectionOffer(BaseModel):
    """The apps that an offer shows a connect card for, the scopes that a
    new sign-in asks for, and the connect request of each app
    (`question_request.id`), in the order of the apps."""

    apps: list[DirectoryEntry]
    scopes: list[str] = []
    question_request_ids: list[str] = []


class OpenedConnectRequests(BaseModel):
    """The connect requests that an offer opened, by request ID, which the
    call's progress reports, so that their cards show while the turn goes on.
    `tool_call_id` is the call that the requests belong to: a program's call
    for a call that the program made."""

    type: Literal["opened_connect_requests"] = "opened_connect_requests"
    tool_call_id: str
    requests: dict[str, ToolQuestion]
