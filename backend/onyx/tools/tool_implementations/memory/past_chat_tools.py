"""The tools that read the user's earlier chats, the only tools that read
them, in the shape of each tool family (PAST_CHAT_TOOLS). A signed-in user's
turn has them while their Search Past Chats preference is on; they have no
tool row, like the skill and browser tools. In code mode each is a deferred
function of its family's namespace, called by its own name. Each call reads
through the `postgres_query` read guard
(`onyx.db.postgres_tool.tool_transaction`): one snapshot, under its statement
timeout."""

import re
import string
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import ClassVar
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, JsonValue
from sqlalchemy.orm import Session
from typing_extensions import override

from onyx.agents.tools import ToolInvocation
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.chat import get_chat_sessions_by_user
from onyx.db.chat_search import read_chat_turns, search_past_messages
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.memory import list_memory_files
from onyx.db.postgres_tool import PostgresToolQueryTimeoutError, tool_transaction
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.natural_language_processing.english_stopwords import strip_stopwords
from onyx.prompts.tool_prompts import (
    CONVERSATION_SEARCH_DESCRIPTION,
    PERSONAL_CONTEXT_SEARCH_DESCRIPTION,
    READ_CONVERSATION_DESCRIPTION,
    RECENT_CHATS_DESCRIPTION,
)
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    DIRECT_CALL,
    PAST_CHAT_SEARCH_RESULTS,
    CallToolResultBuilder,
    CodeModeExposure,
    CodeModeResultKind,
    CodeModeResultSpec,
    ConversationSearchArguments,
    MemoryResult,
    MemoryStepCommand,
    PersonalContextSearchArguments,
    ReadConversationArguments,
    RecentChatsArguments,
    ToolCallException,
    ToolCallStyle,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.memory.models import (
    ConversationMessage,
    ConversationPage,
    ConversationSearchHit,
    ConversationSearchResults,
    PersonalContext,
    PersonalContextMessage,
    RecentChat,
    RecentChats,
)

# read_conversation's conversation_id for the chat that the call is in.
CURRENT_CHAT = "current"
# Memory lines that personal_context_search returns at most.
MEMORY_SEARCH_RESULTS = 10
# read_conversation cuts each message to this many characters, and ends the
# page after the turn that passes the page's limit.
READ_MESSAGE_CHARS = 4_000
READ_PAGE_CHARS = 30_000
_UNTITLED = "Untitled chat"
# A page_token: a message id; read_conversation's tokens add the last message
# of the page's branch, and a previous page's token the first message of the
# page after it, which ends it. 18 digits fit a database id.
_PAGE_TOKEN = re.compile(
    r"(?P<message>\d{1,18})(?:\.(?P<branch>\d{1,18})(?:\.(?P<end>\d{1,18}))?)?"
)


def _chat_url(chat_session_id: UUID) -> str:
    return f"{WEB_DOMAIN}/app?chatId={chat_session_id}"


@contextmanager
def _guarded_read() -> Iterator[Session]:
    """A session whose reads run as a `postgres_query` read does. Raises
    PostgresToolQueryTimeoutError."""
    with (
        get_session_with_current_tenant() as db_session,
        tool_transaction(db_session),
    ):
        yield db_session


def search_memory(
    query: str, files: Iterable[tuple[str, str]], limit: int
) -> list[tuple[str, str]]:
    """The (path, line) pairs of the memory files' lines that hold a word of
    the query, the lines with more of its words first. `files` are (path,
    text) pairs. A word matches inside a longer one, so "trip" finds
    "trips"."""
    words = {
        word.strip(string.punctuation).lower() for word in strip_stopwords(query)
    } - {""}
    scored = [
        (score, path, line.strip())
        for path, text in files
        for line in text.splitlines()
        if (score := sum(word in line.lower() for word in words))
    ]
    scored.sort(key=lambda match: -match[0])
    return [(path, line) for _, path, line in scored[:limit]]


class _PastChatTool(Tool):
    """What the tools over the user's earlier chats share."""

    id = None
    rank = ToolRank.MEMORY
    code_mode_exposure = CodeModeExposure.DEFERRED
    NAME: ClassVar[str]
    # A template: {recent}, {read} and {search} name the other tools.
    DESCRIPTION: ClassVar[str]
    ARGUMENTS: ClassVar[type[BaseModel]]
    # The memory step that a call shows (chat/renderer.py), with the call's
    # `query` when it has one.
    STEP_COMMAND: ClassVar[MemoryStepCommand]
    STRICT: ClassVar[bool] = False

    def __init__(
        self,
        user_id: UUID,
        chat_session_id: UUID,
        current_response_id: int,
        timezone: str,
    ) -> None:
        self._user_id = user_id
        self._chat_session_id = chat_session_id
        # The response that this turn writes: "current" reads the turns before it.
        self._current_response_id = current_response_id
        # The user's time zone, as the prompt's clock has it: times without a
        # zone are read in it, and results show their times in it.
        self._zone = ZoneInfo(timezone)

    @property
    def name(self) -> str:
        return self.NAME

    @property
    def description(self) -> str:
        return self.describe(DIRECT_CALL)

    @override
    def describe(self, call: ToolCallStyle) -> str:
        return self.DESCRIPTION.format(
            recent=call.called_name(RecentChatsTool.NAME),
            read=call.called_name(ReadConversationTool.NAME),
            search=call.called_name(ConversationSearchTool.NAME),
        )

    @override
    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.ARGUMENTS, strict=self.STRICT
        )

    def _error(self, message: str) -> ToolResult:
        return ToolResult(content=f"Error: {message}", is_error=True)

    def _step(self, query: str | None) -> MemoryResult:
        """The details of a call that succeeded: its memory step, which reads
        chats and never changes memory."""
        return MemoryResult(
            command=self.STEP_COMMAND, path=None, query=query, changed=False
        )

    def _read(
        self, arguments: dict[str, JsonValue], context: ToolContext
    ) -> ToolResult:
        raise NotImplementedError

    @override
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:
        try:
            return self._read(invocation.arguments, context)
        except PostgresToolQueryTimeoutError:
            return self._error(
                "Reading past chats took too long. Use fewer or more specific "
                "words, or fewer turns."
            )


class _ClaudePastChatTool(_PastChatTool):
    code_mode_namespace = "past_chats"
    code_mode_namespace_description = (
        "Search, list and read the user's earlier chats with you, for anything "
        "about their past that memory does not hold."
    )


class ConversationSearchTool(_ClaudePastChatTool):
    NAME = "conversation_search"
    STEP_COMMAND = "search_past_chats"
    DESCRIPTION = CONVERSATION_SEARCH_DESCRIPTION
    ARGUMENTS = ConversationSearchArguments
    display_name = "Search Past Chats"

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(
            kind=CodeModeResultKind.JSON_OBJECT, model=ConversationSearchResults
        )

    def _read(
        self,
        arguments: dict[str, JsonValue],
        context: ToolContext,  # noqa: ARG002
    ) -> ToolResult:
        args = parse_tool_arguments(ConversationSearchArguments, arguments)
        if not args.query.strip():
            return self._error("Give a `query` with the words to look for.")
        with _guarded_read() as db_session:
            matches = search_past_messages(
                self._user_id,
                args.query,
                db_session,
                self._chat_session_id,
                args.max_results,
                within_chat_session_id=args.within_conversation_id,
            )
        results = ConversationSearchResults(
            results=[
                ConversationSearchHit(
                    conversation_id=match.chat_session_id,
                    title=match.chat_title or _UNTITLED,
                    url=_chat_url(match.chat_session_id),
                    date=match.sent_at.astimezone(self._zone).date(),
                    role=match.message_type.value,
                    excerpt=match.text,
                    page_token=str(match.message_id),
                )
                for match in matches
            ]
        )
        return ToolResult(
            content=results.model_dump_json(),
            details=self._step(args.query),
        )


class RecentChatsTool(_ClaudePastChatTool):
    NAME = "recent_chats"
    STEP_COMMAND = "recent_chats"
    DESCRIPTION = RECENT_CHATS_DESCRIPTION
    ARGUMENTS = RecentChatsArguments
    display_name = "Recent Chats"

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(
            kind=CodeModeResultKind.JSON_OBJECT, model=RecentChats
        )

    def _read(
        self,
        arguments: dict[str, JsonValue],
        context: ToolContext,  # noqa: ARG002
    ) -> ToolResult:
        args = parse_tool_arguments(RecentChatsArguments, arguments)
        after, before = (
            None
            if value is None
            else value
            if value.tzinfo is not None
            else value.replace(tzinfo=self._zone)
            for value in (args.after, args.before)
        )
        with _guarded_read() as db_session:
            sessions = get_chat_sessions_by_user(
                self._user_id,
                deleted=False,
                db_session=db_session,
                # One more, for this chat.
                limit=args.n + 1,
                before=before,
                after=after,
                exclude_incognito=True,
                include_scheduled_runs=True,
                for_model=True,
            )
            chats = RecentChats(
                chats=[
                    RecentChat(
                        conversation_id=session.id,
                        title=session.description or _UNTITLED,
                        url=_chat_url(session.id),
                        created_at=session.time_created.astimezone(self._zone),
                        updated_at=session.time_updated.astimezone(self._zone),
                    )
                    for session in sessions
                    if session.id != self._chat_session_id
                ][: args.n]
            )
        return ToolResult(
            content=chats.model_dump_json(),
            details=self._step(None),
        )


class ReadConversationTool(_ClaudePastChatTool):
    NAME = "read_conversation"
    STEP_COMMAND = "read_chat"
    DESCRIPTION = READ_CONVERSATION_DESCRIPTION
    ARGUMENTS = ReadConversationArguments
    display_name = "Read Past Chat"

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return CodeModeResultSpec(
            kind=CodeModeResultKind.JSON_OBJECT, model=ConversationPage
        )

    def _read(
        self,
        arguments: dict[str, JsonValue],
        context: ToolContext,  # noqa: ARG002
    ) -> ToolResult:
        args = parse_tool_arguments(ReadConversationArguments, arguments)
        try:
            chat_session_id = (
                self._chat_session_id
                if args.conversation_id.strip().lower() == CURRENT_CHAT
                else UUID(args.conversation_id)
            )
        except ValueError:
            return self._error(
                f"`{args.conversation_id}` is not a chat UUID. Pass the "
                'conversation_id of a tool result, or "current" for this chat.'
            )
        current = chat_session_id == self._chat_session_id
        token = (
            None if args.page_token is None else _PAGE_TOKEN.fullmatch(args.page_token)
        )
        if args.page_token is not None and token is None:
            return self._error(
                f"`{args.page_token}` is not a page_token. Pass one from "
                "conversation_search or read_conversation, or omit it."
            )
        at, branch, end = (
            (None, None, None)
            if token is None
            else (
                None if part is None else int(part)
                for part in token.group("message", "branch", "end")
            )
        )
        with _guarded_read() as db_session:
            page = read_chat_turns(
                self._user_id,
                chat_session_id,
                at,
                args.max_turns,
                db_session,
                max_message_chars=READ_MESSAGE_CHARS,
                max_chars=READ_PAGE_CHARS,
                current_response_id=self._current_response_id if current else None,
                branch_message_id=branch,
                end_message_id=end,
            )
        if page is None:
            return self._error(
                "This chat is incognito and keeps no text of its turns."
                if current and args.page_token is None
                else "The user has no chat with this conversation_id."
                if args.page_token is None
                else "This page_token is not a message of that chat."
            )

        def page_token(message_id: int) -> str:
            # The branch keeps a read at this token on this page's branch.
            return f"{message_id}.{page.branch_message_id}"

        result = ConversationPage(
            conversation_id=page.chat_session_id,
            title=page.chat_title or _UNTITLED,
            url=_chat_url(page.chat_session_id),
            messages=[
                ConversationMessage(
                    role=message.message_type.value,
                    sent_at=message.sent_at.astimezone(self._zone),
                    text=message.text,
                    page_token=page_token(message.message_id),
                )
                for message in page.messages
            ],
            # The previous page ends before this page's first message.
            prev_page_token=None
            if page.previous_message_id is None
            else f"{page_token(page.previous_message_id)}.{page.first_message_id}",
            next_page_token=None
            if page.next_message_id is None
            else page_token(page.next_message_id),
        )
        return ToolResult(
            content=result.model_dump_json(),
            details=self._step(None),
        )


class PersonalContextSearchTool(_PastChatTool):
    """Memory lines and past-chat messages for one query. Memory lines come
    only while the user lets the assistant read memories."""

    NAME = "personal_context_search"
    STEP_COMMAND = "search_personal_context"
    DESCRIPTION = PERSONAL_CONTEXT_SEARCH_DESCRIPTION
    ARGUMENTS = PersonalContextSearchArguments
    code_mode_namespace = "personal_context"
    code_mode_namespace_description = "Search the user's memories and earlier chats."
    STRICT = True
    display_name = "Search Personal Context"

    RESULT = CallToolResultBuilder(
        PersonalContext,
        returns="A CallToolResult: `structuredContent` holds `messages`, each "
        "with its `author_role` and `content`, and `error` when the search "
        "failed (then `isError` is true); `content` holds the same as JSON "
        "text.",
    )

    @property
    def code_mode_result(self) -> CodeModeResultSpec:
        return self.RESULT.spec

    @override
    def _error(self, message: str) -> ToolResult:
        # The error is in the structured content too, as the function's
        # result type has it.
        return self.RESULT.result(
            PersonalContext(error=message, messages=[]), is_error=True
        )

    def _read(
        self, arguments: dict[str, JsonValue], context: ToolContext
    ) -> ToolResult:
        # Invalid arguments get the structured error too.
        try:
            args = parse_tool_arguments(PersonalContextSearchArguments, arguments)
        except ToolCallException as error:
            return self._error(error.llm_facing_message)
        if not args.query.strip():
            return self._error("Give a `query` with the words to look for.")
        with _guarded_read() as db_session:
            files = (
                [
                    (file.path, file.memory_text)
                    for file in list_memory_files(self._user_id, db_session)
                ]
                if context.inject_memories_in_prompt
                else []
            )
            matches = search_past_messages(
                self._user_id,
                args.query,
                db_session,
                self._chat_session_id,
                PAST_CHAT_SEARCH_RESULTS,
            )
        found = PersonalContext(
            messages=[
                *(
                    PersonalContextMessage(
                        author_role="memory", content=f"{path}: {line}"
                    )
                    for path, line in search_memory(
                        args.query, files, MEMORY_SEARCH_RESULTS
                    )
                ),
                *(
                    PersonalContextMessage(
                        author_role=match.message_type.value,
                        content=f'{match.sent_at.astimezone(self._zone):%Y-%m-%d} · "{match.chat_title or _UNTITLED}": '
                        f"{match.text}",
                    )
                    for match in matches
                ),
            ]
        )
        return self.RESULT.result(found, details=self._step(args.query))


# The past-chat tools of each tool family. Each takes the user, the chat, the
# response that this turn writes and the user's time zone.
PAST_CHAT_TOOLS: Mapping[ToolFamily, tuple[type[_PastChatTool], ...]] = {
    ToolFamily.CLAUDE: (ConversationSearchTool, RecentChatsTool, ReadConversationTool),
    ToolFamily.OPENAI: (PersonalContextSearchTool,),
}
