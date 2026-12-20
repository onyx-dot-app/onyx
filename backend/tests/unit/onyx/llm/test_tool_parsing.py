from onyx.llm.models import ToolDefinition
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
