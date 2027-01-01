"""The descriptions of the connector directory functions, in each model
family's shape (tools/tool_implementations/connectors/connector_tools.py)."""

PLUGINS_NAMESPACE_DESCRIPTION = (
    "Search the plugin directory, suggest useful plugins to the user, and "
    "manage connections."
)

SEARCH_PLUGINS_DESCRIPTION = """Search the plugin directory for information about plugins instead of using generic web search.
Read the `plugin-management` skill before using this tool.
Each result has its exact `id`, `name`, `description`, sample `tool_names`, its `state` for the user (connected, not_connected or not_available), `enabled_in_chat` (it is connected and this chat uses it), `available_in_chat` (this chat loads it once the user connects it) and `can_proactively_suggest`."""

SEARCH_PLUGINS_QUERY_DESCRIPTION = (
    "Relevant provider names, product names, or capability keywords. You can "
    "combine terms. Results can match any term, and plugins matching more "
    "terms rank higher."
)

SEARCH_PLUGINS_LIMIT_DESCRIPTION = (
    "Maximum number of results, from 1 to 50. Usually request 5-10, or more "
    "for broader discovery. Defaults to 50."
)

SUGGEST_PLUGINS_DESCRIPTION = """Show the user an install button directly in the conversation.
Read the `plugin-management` skill before using this tool.
The card shows Connect for a plugin that the user can connect and that this chat loads (available_in_chat), and Ask your admin, or Manage for an admin, for one that only an admin can make available; a plugin that is connected and enabled in this chat gets no card. The conversation continues while the card shows; you are informed when the user connects."""

SUGGEST_PLUGINS_INTENT_DESCRIPTION = (
    'For "proactive", search_plugins must return can_proactively_suggest: '
    "true for the plugin, and the call names one plugin, once in a turn."
)

SUGGEST_PLUGINS_IDS_DESCRIPTION = "Up to three exact plugin IDs from search_plugins."

REQUEST_CONNECTOR_AUTH_DESCRIPTION = """Request authentication from the user for an available connector tool upon an authentication issue.
Continue independent work while setup is pending.
The agent is informed after the user reconnects."""

REQUEST_CONNECTOR_AUTH_CONNECTOR_DESCRIPTION = (
    "Exact connector_id from the connector authentication error."
)

REQUEST_CONNECTOR_AUTH_LINK_DESCRIPTION = (
    "Exact link_id from the connector authentication error."
)

REQUEST_CONNECTOR_AUTH_SCOPES_DESCRIPTION = (
    "Exact list of missing scopes from the tool error."
)

OPENAI_AUTH_NOTE = (
    'Connector authentication error: connector_id "{connector_id}", link_id '
    '"{link_id}", missing scopes {scopes}. {request_auth}(connector_id=..., '
    "target_link_id=..., requested_scopes=...) with these exact values shows "
    "the user a sign-in card for {name}."
)

SEARCH_MCP_REGISTRY_DESCRIPTION = """Search the MCP connector registry by keyword. Call this when connecting to an MCP server might help complete the task — whether or not the user named a specific product.

Named-product examples:
- "check my Asana tasks" → keywords ["asana", "tasks", "todo"]
- "find issues in Jira" → keywords ["jira", "issues"]

Intent-based examples (no product named):
- "help me manage my tasks" → keywords ["tasks", "todo", "project management"]
- "pull up the design mockups" → keywords ["design", "figma", "mockup"]

Returns a ranked list with directoryUuid, name, description, sample tool names, installState (organization-level: connected, not_connected or not_available), enabledInChat (connected and used in this session), and availableInChat (this session loads the connector once the user connects it). Results include the organization's custom connectors (ones the organization configured that are not in the public directory) when they match the keywords. enabledInChat: false means the connector is not connected or this session does not use it; the field does not say why. SuggestConnectors takes a result's directoryUuid whatever its installState is, not only that of a connector that is not installed. The user can also check a connector, and its tool permissions, in their connector settings. Do not name a setting for this chat alone; there may be none. SearchMcpRegistry does not itself connect anything."""

SEARCH_MCP_REGISTRY_KEYWORDS_DESCRIPTION = (
    "Keyword phrases describing the user's intent or a named product."
)

SUGGEST_CONNECTORS_DESCRIPTION = """Resolve full connector payloads for a set of directoryUuid values returned by SearchMcpRegistry, and show the user a connect card for them in the conversation. Call this only with directoryUuid values from a SearchMcpRegistry result, or with the server_id values of installed connectors that your context or a connector authentication error lists; pass no guessed UUIDs or connector names.

Returns name, description, sample tool names, installState, enabledInChat, and availableInChat for each connector. installState reflects organization-level auth, not whether this session uses the connector — check enabledInChat before claiming a connector is usable here. The card shows Connect for a connector that the user can connect and that this session loads (availableInChat), and Ask your admin, or Manage for an admin, for one that only an admin can make available; a connector that is connected and enabled in this chat gets no card. The conversation continues while the card shows; you are informed when the user connects."""

SUGGEST_CONNECTORS_UUIDS_DESCRIPTION = "directoryUuid or server_id values to resolve."

CLAUDE_AUTH_NOTE = (
    'server_id: "{server_id}". {suggest}(uuids=["{server_id}"]) shows the user '
    "a connect card for {name}."
)

# The input that tells a chat's agent of an integration that the user
# connected from a connect card.
CONNECTED_NOTICE = "{name} is connected."
# The input that tells the chat's agent of an integration that the user
# connected from the card of an agent that Onyx called. It starts with
# CONNECTED_NOTICE, which the transcript reads the app's name from.
CONNECTED_FOR_AGENT_NOTICE = (
    CONNECTED_NOTICE
    + " The agent {agent} asked for it. Call {agent} again if its task is"
    " not done."
)
# For an agent that the user named with `@`: its chat goes on, so it keeps
# what it did.
CONNECTED_FOR_NAMED_AGENT_NOTICE = (
    CONNECTED_NOTICE
    + " {agent}, which the user named, asked for it and does this task. Call"
    " send_message with target {path} now, so that {agent} goes on. Do not use"
    " {name} for this task yourself."
)
# For the chat's agent, when another agent's open card already asks for the
# app: that agent goes on after the user connects.
CONNECT_ASKED_BY_AGENT_NOTE = (
    "{agent} already asked the user to connect {app} and waits for that, so"
    " this shows no new card. Do not offer {app} again and do not do {agent}'s"
    " task yourself; you are informed when the user connects."
)
