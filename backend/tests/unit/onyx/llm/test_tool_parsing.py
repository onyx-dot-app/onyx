from onyx.llm.model_response import recover_tool_calls
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    TextContent,
    ThinkingContent,
    ToolDefinition,
)
from onyx.llm.tool_parsing import (
    extract_tool_calls_from_response_text,
    looks_like_named_tool_call_payload,
)

RUN_COMMAND = ToolDefinition(
    name="run-command",
    description="Run a command.",
    parameters={
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "profile": {"type": "string"},
        },
        "required": ["command"],
    },
)

ECHO = ToolDefinition(
    name="echo",
    description="Echo text.",
    parameters={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
)


def test_named_call_is_extracted_with_its_own_id() -> None:
    calls = extract_tool_calls_from_response_text(
        "[Tool Call] name=run-command id=model-id args="
        '{"command": "echo READY", "profile": "lan"}',
        [RUN_COMMAND],
    )

    assert len(calls) == 1
    assert calls[0].name == "run-command"
    assert calls[0].arguments == {"command": "echo READY", "profile": "lan"}
    assert calls[0].id.startswith("extracted_")
    assert calls[0].id != "model-id"


def test_named_call_without_id_is_extracted() -> None:
    calls = extract_tool_calls_from_response_text(
        '[Tool Call] name=echo args={"text": "hi"}', [ECHO]
    )

    assert [call.name for call in calls] == ["echo"]
    assert calls[0].arguments == {"text": "hi"}


def test_multiple_named_calls_are_extracted() -> None:
    calls = extract_tool_calls_from_response_text(
        '[Tool Call] name=run-command id=one args={"command": "first"}\n'
        '[Tool Call] name=echo id=two args={"text": "second"}',
        [RUN_COMMAND, ECHO],
    )

    assert [(call.name, call.arguments) for call in calls] == [
        ("run-command", {"command": "first"}),
        ("echo", {"text": "second"}),
    ]


def test_unknown_named_tool_is_not_matched_by_its_arguments() -> None:
    calls = extract_tool_calls_from_response_text(
        '[Tool Call] name=missing id=x args={"command": "echo READY"}',
        [RUN_COMMAND],
    )

    assert calls == []


def test_unparsable_named_arguments_are_not_matched_as_json() -> None:
    calls = extract_tool_calls_from_response_text(
        '[Tool Call] name=run-command id=x args={"command": ',
        [RUN_COMMAND],
    )

    assert calls == []


def test_json_fallback_still_matches_without_a_named_marker() -> None:
    calls = extract_tool_calls_from_response_text(
        '{"name": "echo", "arguments": {"text": "hi"}}', [ECHO]
    )

    assert [call.name for call in calls] == ["echo"]
    assert calls[0].arguments == {"text": "hi"}


def test_looks_like_named_tool_call_payload() -> None:
    assert looks_like_named_tool_call_payload(
        '[Tool Call] name=echo id=x args={"text": "hi"}'
    )
    assert not looks_like_named_tool_call_payload("an ordinary answer")
    assert not looks_like_named_tool_call_payload(None)


def test_named_marker_inside_arguments_stays_literal() -> None:
    calls = extract_tool_calls_from_response_text(
        '[Tool Call] name=echo args={"text":"[Tool Call] name=echo args={}"}',
        [ECHO],
    )
    assert [call.arguments for call in calls] == [
        {"text": "[Tool Call] name=echo args={}"}
    ]


def test_separate_calls_survive_an_unknown_named_call() -> None:
    calls = extract_tool_calls_from_response_text(
        '{"name":"echo","arguments":{"text":"before"}}\n'
        '[Tool Call] name=unknown args={"name":"echo","arguments":{"text":"nested"}}\n'
        '<function_calls><invoke name="echo">'
        '<parameter name="text">after</parameter></invoke></function_calls>',
        [ECHO],
    )
    assert [call.arguments for call in calls] == [{"text": "before"}, {"text": "after"}]


def test_deep_arguments_do_not_hide_the_next_call() -> None:
    calls = extract_tool_calls_from_response_text(
        '[Tool Call] name=echo args={"text":'
        + "[" * 2000
        + "]" * 2000
        + '}\n[Tool Call] name=echo args={"text":"ok"}',
        [ECHO],
    )
    assert [call.arguments for call in calls] == [{"text": "ok"}]


def test_missing_arguments_do_not_consume_the_next_call() -> None:
    calls = extract_tool_calls_from_response_text(
        '[Tool Call] name=echo args=\n[Tool Call] name=echo args={"text":"next"}',
        [ECHO],
    )
    assert [call.arguments for call in calls] == [{"text": "next"}]


def test_explicit_thinking_call_takes_priority_over_inferred_text() -> None:
    message = recover_tool_calls(
        AssistantMessage(
            content=[
                ThinkingContent(text='[Tool Call] name=echo args={"text":"hi"}'),
                TextContent(text='{"command":"other"}'),
            ]
        ),
        GenerationRequest(tools=[RUN_COMMAND, ECHO]),
    )
    assert [call.name for call in message.tool_calls] == ["echo"]


def test_inline_example_does_not_trigger_recovery() -> None:
    message = recover_tool_calls(
        AssistantMessage(
            content=[
                TextContent(text='Example: [Tool Call] name=echo args={"text":"hi"}')
            ]
        ),
        GenerationRequest(tools=[ECHO]),
    )
    assert message.tool_calls == []
