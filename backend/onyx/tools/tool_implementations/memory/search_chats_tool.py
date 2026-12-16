"""Search of the user's earlier chats, the only tool that reads them. A
signed-in user's turn has it while their Search Past Chats preference is on;
it has no tool row, like the skill and browser tools. It reads through the
`postgres_query` read guard (`onyx.db.postgres_tool.tool_transaction`)."""

from uuid import UUID

from typing_extensions import override

from onyx.agents.tools import ToolInvocation
from onyx.db.chat_search import search_past_messages
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.postgres_tool import PostgresToolQueryTimeoutError, tool_transaction
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.prompts.tool_prompts import SEARCH_CHATS_DESCRIPTION
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    SEARCH_CHATS_DEFAULT_RESULTS,
    CodeModeExposure,
    MemoryResult,
    SearchChatsArguments,
    SearchChatsQueryArguments,
    ToolContext,
)
from onyx.tools.ordering import ToolRank


def search_chats(
    query: str, user_id: UUID, chat_session_id: UUID | None, max_results: int
) -> str:
    """The model's text: dated matches from the user's other chats. The read
    runs as a `postgres_query` read does: one snapshot, under its statement
    timeout. Raises PostgresToolQueryTimeoutError."""
    with (
        get_session_with_current_tenant() as db_session,
        tool_transaction(db_session),
    ):
        matches = search_past_messages(
            user_id, query, db_session, chat_session_id, max_results
        )
    if not matches:
        return f"No earlier chat matches `{query}`. Try other words."
    lines = [f"{len(matches)} best matches from the user's earlier chats:"]
    for match in matches:
        title = match.chat_title or "Untitled chat"
        lines.append(
            f'- {match.sent_at:%Y-%m-%d} · "{title}" · {match.message_type.value}: '
            f"{match.text}"
        )
    return "\n".join(lines)


class SearchChatsTool(Tool):
    NAME = "search_chats"
    id = None
    rank = ToolRank.MEMORY
    # Its own call, so each search shows as a step with its query.
    code_mode_exposure = CodeModeExposure.DIRECT
    name = NAME
    display_name = "Search Chats"
    description = SEARCH_CHATS_DESCRIPTION

    def __init__(
        self, user_id: UUID, chat_session_id: UUID | None, tool_family: ToolFamily
    ) -> None:
        self._user_id = user_id
        self._chat_session_id = chat_session_id
        self._openai = tool_family is ToolFamily.OPENAI
        self._arguments: type[SearchChatsQueryArguments | SearchChatsArguments] = (
            SearchChatsQueryArguments if self._openai else SearchChatsArguments
        )

    @override
    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self._arguments, strict=self._openai
        )

    @override
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(self._arguments, invocation.arguments)
        max_results = (
            args.max_results
            if isinstance(args, SearchChatsArguments)
            else SEARCH_CHATS_DEFAULT_RESULTS
        )
        if not args.query.strip():
            return ToolResult(
                content="Error: give a `query` with the words to look for.",
                is_error=True,
            )
        try:
            text = search_chats(
                args.query, self._user_id, self._chat_session_id, max_results
            )
        except PostgresToolQueryTimeoutError:
            return ToolResult(
                content="Error: the search took too long. Use fewer or more specific words.",
                is_error=True,
            )
        return ToolResult(
            content=text,
            details=MemoryResult(
                command="search_chats", path=None, query=args.query, changed=False
            ),
        )
