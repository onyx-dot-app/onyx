from collections.abc import Sequence

from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import (
    AssistantMessage,
    Message,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from onyx.tools.constants import READ_MESSAGE_CHARS
from onyx.tools.models import CodeModeExposure, ToolContext
from onyx.tools.tool_implementations.recall.recall_tool import (
    ReadEarlierMessagesTool,
)

LONG = "a" * READ_MESSAGE_CHARS + "tail"
REMOVED: list[Message] = [
    UserMessage(id="question", content="Which plan did Acme choose?"),
    AssistantMessage(
        id="call",
        content=[ToolCall(id="c1", name="search", arguments={"query": "Acme plan"})],
    ),
    ToolResultMessage(
        id="result",
        tool_call_id="c1",
        tool_name="search",
        content="Acme chose the Enterprise plan on 3 March.",
    ),
    AssistantMessage(id="long", content=[TextContent(text=LONG)]),
]


def _read(
    arguments: dict[str, JsonValue], removed: Sequence[Message] = REMOVED
) -> tuple[str, bool]:
    result = ReadEarlierMessagesTool()._run(
        ToolInvocation(
            call_id="recall",
            arguments=arguments,
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
            compacted_messages=removed,
        ),
        ToolContext(),
    )
    return result.content, result.is_error


def test_is_a_deferred_function() -> None:
    assert ReadEarlierMessagesTool.code_mode_exposure is CodeModeExposure.DEFERRED


def test_without_compaction_returns_an_error() -> None:
    content, is_error = _read({"message_ids": ["question"]}, removed=[])
    assert is_error
    assert "still in your context" in content


def test_reads_a_removed_tool_result_exactly() -> None:
    content, is_error = _read({"message_ids": ["result", "call"]})
    assert not is_error
    assert (
        "[result | result of search]\nAcme chose the Enterprise plan on 3 March."
        in content
    )
    assert '[call | assistant, calls search]\nsearch({"query": "Acme plan"})' in content
    assert content.startswith("Earlier messages of this conversation.")


def test_pages_a_long_message() -> None:
    first, _ = _read({"message_ids": ["long"]})
    assert "a" * READ_MESSAGE_CHARS in first
    assert "tail" not in first
    assert f"call again with text_offset={READ_MESSAGE_CHARS}" in first
    rest, _ = _read({"message_ids": ["long"], "text_offset": READ_MESSAGE_CHARS})
    assert rest.endswith("[long | assistant]\ntail")


def test_rejects_an_id_that_is_not_removed() -> None:
    content, is_error = _read({"message_ids": ["visible"]})
    assert not is_error
    assert "[visible] This is not a removed message." in content


def test_query_finds_messages_newest_first() -> None:
    content, _ = _read({"query": "ACME"})
    lines = content.splitlines()
    assert lines[2] == (
        "Removed messages that contain every word of 'ACME', newest first:"
    )
    assert [line.split(" | ")[0] for line in lines[3:]] == [
        "- result",
        "- call",
        "- question",
    ]


def test_query_matches_every_word_in_any_order() -> None:
    archive = ToolResultMessage(
        id="archive",
        tool_call_id="c2",
        tool_name="execute_code",
        content="\n".join(
            f"Archive record {i}: shipment {1000000 + i * 37}." for i in range(400)
        ),
    )
    content, _ = _read({"query": "archive records 217 shipment"}, removed=[archive])
    [match] = content.splitlines()[3:]
    assert match.startswith("- archive | result of execute_code | ")
    assert "Archive record 217: shipment 1008029." in match


def test_a_query_without_a_match_lists_the_removed_messages() -> None:
    content, _ = _read({"query": "Globex"})
    assert "No removed message contains every word of 'Globex'." in content
    assert content.splitlines()[-4:] == [
        f"- long | assistant | {len(LONG)} characters",
        "- result | result of search | 42 characters",
        "- call | assistant, calls search | 30 characters",
        "- question | user | 27 characters",
    ]


def test_needs_ids_or_a_query() -> None:
    content, is_error = _read({})
    assert is_error
    assert "Pass message_ids, query or both." in content
