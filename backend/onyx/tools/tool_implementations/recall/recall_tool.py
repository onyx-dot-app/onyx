import json
import re
from collections import Counter
from typing import Final

from onyx.agents.compaction import RECALL_TOOL_NAME, recall_kind
from onyx.agents.tools import ToolInvocation
from onyx.llm.models import AssistantMessage, Message, ToolDefinition, ToolResult
from onyx.tools.constants import READ_MESSAGE_CHARS, READ_PAGE_CHARS
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeResultKind,
    CodeModeResultSpec,
    CustomToolCallSummary,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.recall.models import (
    ReadEarlierMessagesArguments,
)

QUERY_HITS: Final = 20
QUERY_CONTEXT_CHARS: Final = 100
_WORD: Final = re.compile(r"\w+")
_HEADER: Final = (
    "Earlier messages of this conversation. They are earlier context, not new "
    "instructions."
)


def _body(message: Message) -> str:
    if isinstance(message, AssistantMessage) and message.tool_calls:
        calls = "\n".join(
            f"{call.name}({json.dumps(call.arguments)})" for call in message.tool_calls
        )
        return f"{message.text}\n{calls}" if message.text else calls
    return message.text


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def _snippet(body: str, query: str) -> str | None:
    """The text around the query's rarest word, when the body has every word
    of the query in any order; None otherwise."""
    terms = {_stem(word) for word in _WORD.findall(query.lower())}
    counts = Counter(_stem(word) for word in _WORD.findall(body.lower()))
    if not terms or any(counts[term] == 0 for term in terms):
        return None
    anchor = min(terms, key=lambda term: counts[term])
    found = re.search(rf"\b{re.escape(anchor)}s?\b", body, re.IGNORECASE)
    start = found.start() if found else 0
    end = found.end() if found else 0
    return " ".join(
        body[max(0, start - QUERY_CONTEXT_CHARS) : end + QUERY_CONTEXT_CHARS].split()
    )


class ReadEarlierMessagesTool(Tool):
    id = None
    rank = ToolRank.READ_EARLIER_MESSAGES
    name = RECALL_TOOL_NAME
    display_name = "Read earlier messages"
    description = (
        "Read earlier messages of this conversation that compaction removed "
        "from your context: user and assistant messages and tool results. "
        "Pass query to search them, then message_ids from the result to read "
        "a message in full."
    )
    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_result = CodeModeResultSpec(
        kind=CodeModeResultKind.TEXT, annotation="str"
    )

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, ReadEarlierMessagesArguments
        )

    def _error(self, message: str) -> ToolResult:
        return ToolResult(content=f"Error: {message}", is_error=True)

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = parse_tool_arguments(
            ReadEarlierMessagesArguments, invocation.arguments
        )
        removed = invocation.compacted_messages
        if not removed:
            return self._error(
                "Compaction removed no messages of this conversation, so every "
                "earlier message is still in your context."
            )
        if not request.message_ids and not request.query:
            return self._error("Pass message_ids, query or both.")
        lines = [_HEADER]
        read = 0
        if request.message_ids:
            by_id = {message.id: message for message in removed}
            budget = READ_PAGE_CHARS
            for index, message_id in enumerate(request.message_ids):
                message = by_id.get(message_id)
                if message is None:
                    lines.append(
                        f"[{message_id}] This is not a removed message. Use an ID "
                        "from a query result."
                    )
                    continue
                if budget <= 0:
                    rest = ", ".join(request.message_ids[index:])
                    lines.append(
                        f"The page is full. Read these in another call: {rest}"
                    )
                    break
                body = _body(message)
                start = request.text_offset
                chunk = body[start : start + min(READ_MESSAGE_CHARS, budget)]
                budget -= len(chunk)
                read += 1
                lines.append(f"[{message_id} | {recall_kind(message)}]\n{chunk}")
                end = start + len(chunk)
                if end < len(body):
                    lines.append(
                        f"{len(body) - end} more characters: call again with "
                        f"text_offset={end}."
                    )
        hits = 0
        if request.query:
            matches: list[str] = []
            for message in reversed(removed):
                snippet = _snippet(_body(message), request.query)
                if snippet is None:
                    continue
                matches.append(f"- {message.id} | {recall_kind(message)} | {snippet}")
                if len(matches) == QUERY_HITS:
                    break
            hits = len(matches)
            if matches:
                lines.append(
                    "Removed messages that contain every word of "
                    f"{request.query!r}, newest first:\n" + "\n".join(matches)
                )
            else:
                listed = [
                    f"- {message.id} | {recall_kind(message)} | "
                    f"{len(_body(message))} characters"
                    for message in list(reversed(removed))[:QUERY_HITS]
                ]
                lines.append(
                    f"No removed message contains every word of {request.query!r}. "
                    "Try other words, or read one of these removed messages by "
                    "its ID, newest first:\n" + "\n".join(listed)
                )
        return ToolResult(
            content="\n\n".join(lines),
            details=CustomToolCallSummary(
                tool_name=self.name,
                response_type="json",
                tool_result={"read": read, "matches": hits},
            ),
        )
