from __future__ import annotations

import abc
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Callable, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from onyx.configs.constants import MessageType
from onyx.context.models import UserMemoryContext
from onyx.context.search.models import BaseFilters, PersonaSearchInfo, SearchDoc
from onyx.db.enums import IntegrationKind
from onyx.file_store.models import (
    SessionFile,
    install_lazy_content_loader,
    maybe_materialize_lazy_content,
)
from onyx.integrations.models import (
    BUILTIN_ACTION_PREFIX,
    ActionSettings,
    ApprovalMode,
)
from onyx.llm.models import ToolResult
from onyx.tools.constants import FILE_READER_MAX_CHARS
from onyx.tools.tool_implementations.sandbox.models import (
    PublishedFile,
    SearchFileOffer,
    SpilledOutput,
)
from onyx.tools.tool_implementations.search.models import SearchContext
from onyx.utils.pydantic_util import OMITTED_WHEN_NONE


class ToolArguments[R](BaseModel):
    """The arguments of one tool call as the model sends them. `request`
    converts them into the request that the tool serves. It does not fail:
    the fields hold all validation. Arguments beyond the fields are ignored."""

    model_config = ConfigDict(extra="ignore")

    @abc.abstractmethod
    def request(self) -> R: ...


# The response type of a generic card's call that failed without details.
CUSTOM_TOOL_ERROR_RESPONSE_TYPE = "error"
# The response type of a tool result that shows connect cards; its
# `tool_result` holds the offered apps (connectors/models.py:ConnectionOffer).
CONNECTION_OFFER_RESPONSE_TYPE = "connection_offer"


class CustomToolErrorInfo(BaseModel):
    is_unreachable: bool = False
    is_auth_error: bool = False
    status_code: int | None
    message: str


class GeneratedImage(BaseModel):
    file_id: str
    url: str
    revised_prompt: str
    shape: str | None = None


class FileReaderArguments(BaseModel):
    file_id: str = Field(description="The UUID of the file to read.")
    start_char: int = Field(
        default=0,
        description="Character offset to start reading from. Use null for the default of 0.",
    )
    num_chars: int = Field(
        default=FILE_READER_MAX_CHARS,
        description=(
            f"Number of characters to return (max {FILE_READER_MAX_CHARS}). "
            f"Use null for the default of {FILE_READER_MAX_CHARS}."
        ),
    )


class FileReadResult(BaseModel):
    type: Literal["file_read_result"] = "file_read_result"
    file_name: str
    file_id: str
    start_char: int
    end_char: int
    total_chars: int
    preview_start: str = ""
    preview_end: str = ""


# The changes of the memory functions, the remember planner and the daily
# memory pass.
MemoryCommand = Literal["create", "write", "str_replace", "append", "delete"]
# A memory step in the timeline: a memory function, a past-chat search, list
# or read, or what saved chats hold: a command of the single `memory` tool, or
# a search of the earlier `search_chats` tool.
MemoryStepCommand = Literal[
    "list",
    "read",
    "write",
    "create",
    "str_replace",
    "append",
    "delete",
    "remember",
    "search_chats",
    "search_past_chats",
    "search_personal_context",
    "recent_chats",
    "read_chat",
    "view",
    "insert",
    "rename",
]


class MemoryRequest(BaseModel):
    """One change to a memory file, which the memory functions, the remember
    planner and the daily memory pass apply."""

    command: MemoryCommand
    path: str | None = None
    # The text of create, write and append.
    content: str | None = None
    old_str: str | None = None
    new_str: str | None = None
    # The version token of the text the change was made against, or "new"
    # for a file that must not exist; None changes the file as it is.
    if_version: str | None = None


class MemoryFileInfo(BaseModel):
    """One memory file in a listing."""

    path: str
    # In characters.
    size: int
    updated_at: str
    preview: str | None = None


class MemoryListing(BaseModel):
    files: list[MemoryFileInfo]
    # Pass it as `cursor` to get the files after this page; None on the last
    # page.
    next_cursor: str | None = None


class MemoryFileText(BaseModel):
    """One memory file as `memory_read` returns it."""

    path: str
    content: str
    version: str
    updated_at: str


class MemoryReadError(BaseModel):
    """A path that `memory_read` could not read."""

    path: str
    error: str


class MemoryFiles(BaseModel):
    # Only files that exist, so each has its version for a change.
    files: list[MemoryFileText]
    errors: list[MemoryReadError] = []


class MemorySaved(BaseModel):
    """A memory change that was saved."""

    path: str
    # The file's new version token.
    version: str


class MemoryDeleted(BaseModel):
    """A memory file that was deleted."""

    path: str


# Past-chat matches a search returns unless the model asks for another count.
PAST_CHAT_SEARCH_RESULTS = 10
# Chats that recent_chats lists unless the model asks for another count.
RECENT_CHATS = 10
# Turns that read_conversation returns unless the model asks for another count.
READ_CHAT_TURNS = 10


class ConversationSearchArguments(BaseModel):
    query: str = Field(
        description=(
            "A short search query describing what to find, in the words the user "
            "would have used. Any word can match; put a phrase in quotes."
        ),
    )
    max_results: int = Field(
        default=PAST_CHAT_SEARCH_RESULTS,
        ge=1,
        le=10,
        description="The number of results to return, between 1-10",
    )
    within_conversation_id: UUID | None = Field(
        default=None,
        description=(
            "Optional chat UUID; restricts the search to that one chat. Use it to "
            "find a spot inside a chat you already have (a recent_chats entry, a "
            "pasted link, a summary hit), then read_conversation at the returned "
            "page_token."
        ),
    )


class RecentChatsArguments(BaseModel):
    n: int = Field(
        default=RECENT_CHATS,
        ge=1,
        le=20,
        description="The number of recent chats to return, between 1-20",
    )
    after: datetime | None = Field(
        default=None,
        description="Return chats updated after this ISO-8601 datetime",
    )
    before: datetime | None = Field(
        default=None,
        description="Return chats updated before this ISO-8601 datetime",
    )


class ReadConversationArguments(BaseModel):
    conversation_id: str = Field(
        description=(
            "The chat's UUID from a tool result url or a chat link or id the "
            'person gave, or "current" for this chat. Never guess one.'
        ),
    )
    page_token: str | None = Field(
        default=None,
        description=(
            "The hit's page_token (opens at the match with its lead-in question), "
            "or next_page_token / prev_page_token for adjacent turns only. Omit "
            "to read from the beginning."
        ),
    )
    max_turns: int = Field(
        default=READ_CHAT_TURNS, ge=1, le=50, description="Turns to return (max 50)."
    )


class PersonalContextSearchArguments(BaseModel):
    query: str = Field(
        description=(
            "What to find, in a short self-contained phrase with the words the "
            'user would have used, e.g. "restaurant booked for sister\'s birthday".'
        ),
    )


class KnowledgeGraphArguments(BaseModel):
    query: str = Field(description="What to search for")


class MemoryResult(BaseModel):
    # Saved results of the earlier single-entry tool used "memory_result"; they
    # load as unavailable results.
    type: Literal["memory_file_result"] = "memory_file_result"
    command: MemoryStepCommand
    path: str | None
    query: str | None = None
    # Whether the call changed memory. None only in results saved before
    # calls reported it.
    changed: bool | None = None


class LegacyMemoryResult(BaseModel):
    """A saved result of the earlier single-entry memory tool, alone or inside
    a code mode program, so saved chats still load and replay the step."""

    type: Literal["memory_result"] = "memory_result"


class ToolConfiguration(BaseModel):
    """A built-in tool of the agent. Integration actions come from
    ``integration_links``."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: int
    name: str
    description: str | None
    display_name: str | None
    in_code_tool_id: str | None
    enabled: bool


class ResolvedArgumentOverrides(BaseModel):
    """The arguments that an agent sets for one tool in one turn
    (onyx/tools/argument_overrides.py)."""

    model_config = ConfigDict(frozen=True)

    # Argument name to its rendered value.
    values: dict[str, str] = {}
    # Argument name to a header that the turn has no value for. A call of the
    # tool fails, so the model never chooses the argument.
    missing_headers: dict[str, str] = {}
    # Argument name to the sources that both set it (the agent, plugin preset
    # hooks). A call of the tool fails rather than pick one.
    conflicts: dict[str, list[str]] = {}
    # Argument name to the plugins whose preset hook names the tool by a
    # server name that more than one server has. A call of the tool fails.
    ambiguous_presets: dict[str, list[str]] = {}

    @property
    def argument_names(self) -> set[str]:
        return (
            set(self.values)
            | set(self.missing_headers)
            | set(self.conflicts)
            | set(self.ambiguous_presets)
        )


class IntegrationLinkConfiguration(BaseModel):
    """An integration that an agent or a task attaches, with its action
    settings."""

    model_config = ConfigDict(frozen=True)

    integration_id: int
    action_settings: ActionSettings


class IntegrationChatRequest(BaseModel):
    """The turn values that the tools of an integration need."""

    model_config = ConfigDict(frozen=True)

    persona_id: int
    integration_links: list[IntegrationLinkConfiguration]
    approval_mode: ApprovalMode
    chat_session_id: UUID | None = None
    message_id: int | None = None
    # The files of the chat that its agent can use.
    session_files: list[SessionFile] = []
    additional_headers: dict[str, str] = {}
    mcp_headers: dict[str, str] | None = None
    # Request header values for argument overrides, by lowercase name.
    argument_headers: dict[str, str] = {}
    # From the tool options: the integrations to use, each with the action
    # ids to keep (None keeps each). None uses each integration.
    allowed_integrations: dict[int, frozenset[int] | None] | None = None
    # From the tool options: the chat's approval mode is Auto.
    chat_auto: bool = False


class PersonaToolConfiguration(BaseModel):
    model_config = ConfigDict(frozen=True)

    persona_id: int
    persona_name: str
    tools: list[ToolConfiguration]
    search: PersonaSearchInfo
    # The persona__integration rows of the agent. For the default agent they
    # only give settings, such as the bot freeze, to the integrations that
    # are on for the user.
    integration_links: list[IntegrationLinkConfiguration] = []


class CapabilityEntry(BaseModel):
    """A built-in tool of the agent, by its tool row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["capability"] = "capability"
    tool_id: int

    def __str__(self) -> str:
        return f"tool {self.tool_id}"


class IntegrationEntry(BaseModel):
    """An integration of the agent. ``action_ids`` names the actions to
    keep; None keeps each action. ``actions`` is the deprecated name form,
    which the request boundary turns into ids (``resolve_action_names``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["integration"] = "integration"
    integration_id: int
    action_ids: list[int] | None = None
    actions: Annotated[list[str] | None, OMITTED_WHEN_NONE] = None


class ActionPreference(BaseModel):
    """One integration action, by its id; ``integration_id`` names its
    integration, so a client can drop a preference of an integration that is
    off. ``integration_id`` with ``action`` and no id is the deprecated name
    form, which the request boundary turns into the id
    (``resolve_action_names``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["action"] = "action"
    action_id: Annotated[int | None, OMITTED_WHEN_NONE] = None
    integration_id: Annotated[int | None, OMITTED_WHEN_NONE] = None
    action: Annotated[str | None, OMITTED_WHEN_NONE] = None

    @model_validator(mode="after")
    def _names_one_action(self) -> Self:
        if (self.action_id is None) == (self.action is None) or (
            self.action is not None and self.integration_id is None
        ):
            raise ValueError(
                "A preferred action needs action_id, or integration_id with action"
            )
        return self

    def __str__(self) -> str:
        return f"action {self.action_id if self.action_id is not None else self.action}"


class ChatApprovalMode(str, Enum):
    """How one chat decides the actions that need approval."""

    # Each action follows its policy.
    DEFAULT = "default"
    # The Auto Approve Model decides each action that would ask.
    AUTO = "auto"


ToolOptionsEntry = Annotated[
    CapabilityEntry | IntegrationEntry, Field(discriminator="type")
]
ToolPreference = Annotated[
    CapabilityEntry | ActionPreference, Field(discriminator="type")
]


class ToolOptions(BaseModel):
    """What a user or a caller picked for a turn. ``allowed`` None means
    each tool and each integration of the agent. The options only narrow: a
    Blocked action and the settings of the agent still win. ``preferred`` is
    a preference that the model can ignore."""

    model_config = ConfigDict(extra="forbid")

    allowed: list[ToolOptionsEntry] | None = None
    preferred: ToolPreference | None = None
    internal_search_filters: BaseFilters | None = None
    # None is DEFAULT.
    approval_mode: ChatApprovalMode | None = None

    @model_validator(mode="before")
    @classmethod
    def _read_plugin_entries(cls, data: Any) -> Any:
        """The released mobile app names an integration by a ``plugin``
        entry, with the integration id as text (``plugin_ids`` of the tool
        list). Read it as the integration entry. An entry with another id
        names no integration, so it goes."""
        if not isinstance(data, dict) or not isinstance(data.get("allowed"), list):
            return data
        allowed: list[Any] = []
        for entry in data["allowed"]:
            if not isinstance(entry, dict) or entry.get("type") != "plugin":
                allowed.append(entry)
                continue
            plugin_id = str(entry.get("plugin_id"))
            if plugin_id.isdecimal():
                allowed.append(
                    {
                        **{k: v for k, v in entry.items() if k != "plugin_id"},
                        "type": "integration",
                        "integration_id": int(plugin_id),
                    }
                )
        return {**data, "allowed": allowed}

    def allows_tool(self, tool_id: int) -> bool:
        return self.allowed is None or any(
            isinstance(entry, CapabilityEntry) and entry.tool_id == tool_id
            for entry in self.allowed
        )

    def chat_auto(self) -> bool:
        """The chat's approval mode is Auto."""
        return self.approval_mode is ChatApprovalMode.AUTO

    def allowed_integrations(self) -> dict[int, frozenset[int] | None] | None:
        """The allowed integrations, each with the action ids to keep (None
        keeps each); None allows each integration."""
        if self.allowed is None:
            return None
        integrations: dict[int, frozenset[int] | None] = {}
        for entry in self.allowed:
            if not isinstance(entry, IntegrationEntry):
                continue
            if entry.actions is not None:
                raise RuntimeError("Bug: tool options with unresolved action names")
            kept = integrations.get(entry.integration_id, frozenset())
            integrations[entry.integration_id] = (
                None
                if entry.action_ids is None or kept is None
                else kept | frozenset(entry.action_ids)
            )
        return integrations


class IntegrationActionRef(BaseModel):
    """The integration action that a chat tool calls. ``action_id`` is the
    identity that outlives the turn; ``key`` is the action's name, for
    model-facing names and plugin hook matchers."""

    model_config = ConfigDict(frozen=True)

    integration_id: int
    action_id: int
    key: str
    # The MCP server of an MCP tool, which plugin hooks name; None for
    # another action.
    mcp_server_id: int | None = None


class ToolCallException(Exception):
    """Exception raised for errors during tool calls."""

    def __init__(self, message: str, llm_facing_message: str):
        super().__init__(message)
        self.llm_facing_message = llm_facing_message


class ToolExecutionError(BaseModel):
    """A tool failure that must also be shown to the user."""

    type: Literal["tool_execution_error"] = "tool_execution_error"
    message: str


class ToolExecutionException(Exception):
    """Tool execution failed."""

    def __init__(self, message: str, emit_error_packet: bool = False) -> None:
        super().__init__(message)
        self.emit_error_packet = emit_error_packet


class SearchToolUsage(str, Enum):
    DISABLED = "disabled"
    ENABLED = "enabled"
    AUTO = "auto"


class CustomToolUserFileSnapshot(BaseModel):
    file_ids: list[str]  # References to saved images or CSVs


class ToolResultFile(BaseModel):
    """A file that a tool result saved in the chat file store, such as the
    image of an MCP result."""

    file_id: str
    name: str
    mime_type: str


class CustomToolCallSummary(BaseModel):
    type: Literal["custom_tool_result"] = "custom_tool_result"
    tool_name: str
    response_type: str  # e.g., 'json', 'image', 'csv', 'graph'
    # JSON field names alone cannot distinguish output from file references.
    tool_result: JsonValue | CustomToolUserFileSnapshot = Field(
        union_mode="left_to_right"
    )
    error: CustomToolErrorInfo | None = None
    # The HTTP status of an API integration's response. Live only: the admin
    # connection test reads it.
    status_code: int | None = Field(default=None, exclude=True)
    # The integration of an app tool, which has no tool row. The chat reads
    # it to open the sign-in of the integration after an auth error.
    integration_id: Annotated[int | None, OMITTED_WHEN_NONE] = None
    # The kind of that integration: the chat shows an MCP tool's payload
    # without its wrapper.
    integration_kind: Annotated[IntegrationKind | None, OMITTED_WHEN_NONE] = None
    # The MCP server's CallToolResult as the server sent it (`content`,
    # `structuredContent`, `isError`), which code mode programs receive in
    # place of `tool_result`. Live only: `tool_result` and `files` keep what
    # the chat shows after a reload.
    call_result: dict[str, JsonValue] | None = Field(default=None, exclude=True)
    files: Annotated[list[ToolResultFile] | None, OMITTED_WHEN_NONE] = None
    spilled: Annotated[SpilledOutput | None, OMITTED_WHEN_NONE] = None

    @property
    def copies_output(self) -> bool:
        """Whether `tool_result` holds the tool's output, not file references."""
        return not isinstance(self.tool_result, CustomToolUserFileSnapshot)

    @model_validator(mode="after")
    def restore_file_references(self) -> Self:
        if self.response_type in {"image", "csv"}:
            self.tool_result = CustomToolUserFileSnapshot.model_validate(
                self.tool_result
            )
        return self


class ChatMinimalTextMessage(BaseModel):
    message: str
    message_type: MessageType


class DynamicSchemaInfo(BaseModel):
    chat_session_id: UUID | None
    message_id: int | None
    user_id: UUID | None = None
    user_email: str | None = None


class ToolApprovalScope(BaseModel):
    """The gated action of a tool whose calls wait for the user's approval:
    an integration action (``integration_id`` and ``integration_action_id``)
    or a built-in Onyx action (``builtin_action``), which no action policy
    covers."""

    model_config = ConfigDict(frozen=True)

    integration_id: int | None = None
    integration_action_id: int | None = None
    # A key that starts with BUILTIN_ACTION_PREFIX.
    builtin_action: str | None = None
    # The policy is Auto: the Auto Approve Model decides each call first
    # (chat/auto_approval.py).
    auto: bool = False
    # The integration's read-only hint of the action, which the model gets as
    # untrusted data. None when unknown.
    read_only: bool | None = None

    @model_validator(mode="after")
    def names_one_action(self) -> Self:
        if self.builtin_action is not None:
            if (
                self.integration_id is not None
                or self.integration_action_id is not None
            ):
                raise ValueError("A built-in action has no integration")
            if not self.builtin_action.startswith(BUILTIN_ACTION_PREFIX):
                raise ValueError(
                    f"A built-in action needs a {BUILTIN_ACTION_PREFIX} key"
                )
        elif self.integration_id is None or self.integration_action_id is None:
            raise ValueError(
                "An approval scope names an integration action or a built-in action"
            )
        return self


# The saved card's key for `ToolApprovalDetails.bound`. The card that the
# client gets has no row of this key.
APPROVAL_BOUND_KEY = "__onyx_bound__"


class ToolApprovalDetails(BaseModel):
    """What the approval card of one call shows."""

    display_name: str
    payload: dict[str, JsonValue] | None = None
    # Values that the tool's check reads from the approved card, such as file
    # IDs, and that the card does not show.
    bound: dict[str, JsonValue] | None = None
    # The gated action of this call; None: the tool's `approval`.
    scope: ToolApprovalScope | None = None
    # Per-call built-in action key that replaces the scope's, e.g. one site.
    builtin_action: str | None = None
    # A PreToolUse plugin hook asked to confirm the call: the user decides
    # it, also when a session grant covers the action.
    ask_reason: str | None = None

    def saved_card(self, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """The rows that the request saves: the shown rows (`payload`, else
        `arguments`), and `bound` under APPROVAL_BOUND_KEY. A shown row of
        that key gets a new name, so no tool can hide an argument."""
        shown = arguments if self.payload is None else self.payload
        card = {
            (f"{key} (argument)" if key == APPROVAL_BOUND_KEY else key): value
            for key, value in shown.items()
        }
        if self.bound is not None:
            card[APPROVAL_BOUND_KEY] = self.bound
        return card


class PromptHookOutcome(BaseModel):
    """What the SessionStart or UserPromptSubmit hooks of a turn decided."""

    model_config = ConfigDict(frozen=True)

    block_reason: str | None = None
    # Text the model gets for this turn.
    context: list[str] = []


class PreToolUseOutcome(BaseModel):
    """What the PreToolUse plugin hooks of one call decided."""

    model_config = ConfigDict(frozen=True)

    deny_reason: str | None = None
    ask_reason: str | None = None
    updated_input: dict[str, JsonValue] | None = None


class ChatFile(BaseModel):
    """File from a chat session that can be passed to tools."""

    filename: str
    content: bytes
    file_id: str | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @classmethod
    def lazy_from_filename(
        cls,
        *,
        filename: str,
        loader: Callable[[], bytes],
        file_id: str | None = None,
    ) -> "ChatFile":
        """Construct a ChatFile whose ``content`` is loaded on first access.

        Existing eager construction (``ChatFile(filename=..., content=...)``)
        is unchanged. The first ``.content`` access triggers the loader and
        memoizes the result.
        """
        inst = cls(filename=filename, content=b"", file_id=file_id)
        install_lazy_content_loader(inst, loader)
        return inst

    def __getattribute__(self, name: str):
        if name == "content":
            maybe_materialize_lazy_content(self)
        return object.__getattribute__(self, name)


class ConnectorAuthFailure(BaseModel):
    """An integration call that failed to authenticate: the integration, the
    user's connection that the call used, and the scopes that a new sign-in
    asks for."""

    model_config = ConfigDict(frozen=True)

    integration_id: int
    integration_name: str
    connection_id: int | None
    missing_scopes: list[str] = []


class ToolCallStyle(BaseModel):
    """How the model calls the tools that a description names: by the name
    that `called_name` gives for a tool name, and, with `in_program`, as
    functions in code mode programs."""

    model_config = ConfigDict(frozen=True)

    called_name: Callable[[str], str] = Field(default=str, exclude=True)
    in_program: bool = False

    @property
    def this(self) -> str:
        """The words with which a description names its own tool."""
        return "this function" if self.in_program else "this tool"


DIRECT_CALL = ToolCallStyle()


class ToolContext(BaseModel):
    """Application data available to each tool in an agent step."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    user_memory_context: UserMemoryContext | None = None
    user_info: str | None = None
    citation_mapping: dict[int, str] = Field(default_factory=dict)
    next_citation_num: int = 1
    # On repeat searches, defer to the model's new queries instead of repeating
    # the expansion flow that may have produced poor results on the first pass.
    skip_search_query_expansion: bool = False
    search_context: SearchContext = Field(default_factory=SearchContext)
    chat_files: list[ChatFile] = Field(default_factory=list)
    url_snippet_map: dict[str, str] = Field(default_factory=dict)
    # When False, don't pass memory context to search tools for query expansion
    # (but still pass it to the memory tool for persistence)
    inject_memories_in_prompt: bool = True
    # A code mode program made the call: its full value stays in the program's
    # memory, so a tool with a large full value keeps less.
    program_call: bool = False
    sandbox_search_files: SearchFileOffer | None = None
    # A file at a path in the chat's VM, relative to the working directory or
    # absolute inside it, of at most the given bytes. Raises the errors of
    # HarnessSandbox.read_file.
    sandbox_read_file: Callable[[str, int], bytes] | None = Field(
        default=None, exclude=True
    )
    called_name: Callable[[str], str] = Field(default=str, exclude=True)
    # A client shows the call's progress as it streams, so an app request of
    # a VM command can wait for an approval card (sandbox/command_approvals.py).
    shows_command_approvals: bool = False
    # The text that an integration's authentication failure ends with, which
    # names the ids that the agent's connector functions take to show the user
    # a connect card. None for an agent without those functions.
    connector_auth_note: Callable[[ConnectorAuthFailure], str] | None = Field(
        default=None, exclude=True
    )


class ToolCallInfo(BaseModel):
    message_id: str
    parent_message_id: str | None = None
    parent_tool_call_id: str | None
    turn_index: int
    tab_index: int
    tool_name: str
    tool_call_id: str
    tool_id: int | None
    reasoning_tokens: str | None
    tool_call_arguments: dict[str, Any]
    tool_call_response: str
    search_docs: list[SearchDoc] | None = None
    generated_images: list[GeneratedImage] | None = None
    generated_files: list[PythonExecutionFile] | None = None
    # The files that the call's MCP results saved in the chat.
    tool_files: list[ToolResultFile] | None = None
    published_files: list[PublishedFile] | None = None

    @property
    def execution_key(self) -> tuple[str, str]:
        return self.message_id, self.tool_call_id

    @property
    def parent_execution_key(self) -> tuple[str, str] | None:
        if self.parent_tool_call_id is None:
            return None
        if self.parent_message_id is None:
            raise ValueError("Child tool has no parent message identity")
        return self.parent_message_id, self.parent_tool_call_id


CHAT_SESSION_ID_PLACEHOLDER = "CHAT_SESSION_ID"
MESSAGE_ID_PLACEHOLDER = "MESSAGE_ID"
USER_ID_PLACEHOLDER = "USER_ID"
USER_EMAIL_PLACEHOLDER = "USER_EMAIL"


class BaseCiteableToolResult(BaseModel):
    """Base class for tool results that can be cited."""

    document_citation_number: int
    unique_identifier_to_strip_away: str | None = None
    type: str


class LlmInternalSearchResult(BaseCiteableToolResult):
    """Result from an internal search query"""

    type: Literal["internal_search"] = "internal_search"
    title: str
    excerpt: str
    metadata: dict[str, Any]


class LlmWebSearchResult(BaseCiteableToolResult):
    """Result from a web search query"""

    type: Literal["web_search"] = "web_search"
    url: str
    title: str
    snippet: str


class LlmOpenUrlResult(BaseCiteableToolResult):
    """Result from opening/fetching a URL"""

    type: Literal["open_url"] = "open_url"
    content: str


class PythonArguments(BaseModel):
    code: str = Field(description="Python source code to execute")


class PythonExecutionFile(BaseModel):
    """File generated during Python execution"""

    filename: str
    file_link: str


class LlmPythonExecutionResult(BaseModel):
    """A saved result of the removed Python tool."""

    type: Literal["python_execution"] = "python_execution"

    stdout: str
    stderr: str
    exit_code: int | None
    timed_out: bool
    generated_files: list[PythonExecutionFile]
    error: str | None = None
    staging_notice: str | None = None


class SearchResult(BaseModel):
    """One document of a search-like tool result, as the model and code mode
    programs read it."""

    document: int = Field(description="Citation number. Cite it in the answer as [n].")
    title: str
    updated_at: Annotated[str | None, OMITTED_WHEN_NONE] = None
    authors: Annotated[list[str] | None, OMITTED_WHEN_NONE] = None
    source_type: Annotated[str | None, OMITTED_WHEN_NONE] = None
    url: Annotated[str | None, OMITTED_WHEN_NONE] = None
    document_identifier: Annotated[str | None, OMITTED_WHEN_NONE] = None
    file_name: Annotated[str | None, OMITTED_WHEN_NONE] = None
    content: str
    metadata: Annotated[str | None, OMITTED_WHEN_NONE] = Field(
        default=None, description="JSON-encoded metadata of the document."
    )


class SearchResults(BaseModel):
    """The content of internal search, web search, and open URL results."""

    results: list[SearchResult]
    note: Annotated[str | None, OMITTED_WHEN_NONE] = None
    message: Annotated[str | None, OMITTED_WHEN_NONE] = None


class CodeModeExposure(str, Enum):
    """How code mode offers a tool to the model.

    Only the code mode operations and the tools that suspend the turn for the
    user, control child agents, or render their arguments to the user as the
    model writes them are DIRECT; every other tool is an IMMEDIATE
    or DEFERRED function. Tool definitions open the cached prompt, so the
    DIRECT tools and the IMMEDIATE set stay the same for the whole chat, and a
    tool that can appear during a chat is DEFERRED. The rule: backend/AGENTS.md,
    "Tool exposure and the prompt cache"."""

    # Its own tool beside the code mode run tool, never a function inside programs. Tools
    # that wait for child runs must use this: a program cannot wait for them.
    DIRECT = "direct"
    IMMEDIATE = "immediate"
    # A function that programs can call but the description does not list; the
    # model finds it with the program search function.
    DEFERRED = "deferred"


class CodeModeFunctionName(BaseModel):
    """A tool's code mode function name before it becomes a Python identifier:
    `<namespace>__<name>`, or `name` without a namespace."""

    model_config = ConfigDict(frozen=True)

    name: str
    namespace: str | None = None
    # What the namespace's tools are for, from the group's owner, such as an
    # MCP integration's description. The run tool description lists
    # the first line beside each deferred namespace.
    namespace_description: str | None = None
    # The whole name when the tool has one of its own, such as the model name
    # of an integration's tool; the namespace then only groups.
    qualified_name: str | None = None
    # The id that the connector functions take for the namespace's
    # integration (`integration:<id>`); None for another namespace.
    namespace_server_id: str | None = None

    @property
    def qualified(self) -> str:
        if self.qualified_name is not None:
            return self.qualified_name
        return self.name if self.namespace is None else f"{self.namespace}__{self.name}"


class CodeModeResultKind(str, Enum):
    """How a code mode program receives a tool's result content."""

    # The content is a JSON object; anything else is raised as an error.
    JSON_OBJECT = "json_object"
    TEXT = "text"
    # JSON when the content parses, else the string.
    AUTO = "auto"
    # An MCP tool: the program gets the server's CallToolResult
    # (`CustomToolCallSummary.call_result`), also when it reports `isError`.
    MCP = "mcp"
    # An Onyx tool with an MCP-shaped result: the program gets a CallToolResult
    # of the tool's text, its `ToolResult.structured_content` and its error
    # flag, also for a failed call.
    CALL_TOOL_RESULT = "call_tool_result"
    # The program gets the result details as JSON, as `model` (a class of the
    # details) declares them; the content is for the model only.
    DETAILS = "details"


class CodeModeResultSpec(BaseModel):
    """The value a tool returns to a code mode program, and its stub type."""

    model_config = ConfigDict(frozen=True)

    kind: CodeModeResultKind
    # The stub's return annotation; the model's name when unset, else Any.
    annotation: str | None = None
    # The model of the value that the program gets. For DETAILS it is a class
    # of the result details; otherwise the content is its JSON. The stub module
    # declares it, and the models of its fields, as TypedDicts of the same names.
    model: type[BaseModel] | None = None
    output_schema: dict[str, JsonValue] | None = None
    returns: str | None = None
    usage: str | None = None
    # The tool numbers its results for citation and needs a citation block.
    cites: bool = False

    @model_validator(mode="after")
    def details_need_model(self) -> Self:
        if self.kind is CodeModeResultKind.DETAILS and self.model is None:
            raise ValueError("A DETAILS result needs the model of its details")
        return self

    @property
    def type_annotation(self) -> str:
        if self.annotation is not None:
            return self.annotation
        return self.model.__name__ if self.model is not None else "Any"


DEFAULT_CODE_MODE_RESULT = CodeModeResultSpec(kind=CodeModeResultKind.AUTO)

CALL_TOOL_RESULT_RETURNS = (
    "A CallToolResult: `structuredContent` holds the result, `content` holds "
    "the same as JSON text, and `isError` is true when the call failed."
)


class CallToolResultBuilder[M: BaseModel]:
    """The CallToolResult of an Onyx tool whose result is a `model`: its code
    mode result (CALL_TOOL_RESULT, with the model's schema) and the
    ToolResult of each call, which code mode/stubs.py:program_value turns
    into the program's CallToolResult."""

    def __init__(self, model: type[M], returns: str = CALL_TOOL_RESULT_RETURNS) -> None:
        self.spec = CodeModeResultSpec(
            kind=CodeModeResultKind.CALL_TOOL_RESULT,
            output_schema=model.model_json_schema(),
            returns=returns,
        )

    def result(
        self, value: M, *, is_error: bool = False, details: BaseModel | None = None
    ) -> ToolResult:
        """The model reads the value as JSON; a program gets it as
        `structuredContent`."""
        return ToolResult(
            content=value.model_dump_json(),
            structured_content=value.model_dump(mode="json"),
            is_error=is_error,
            details=details,
        )
