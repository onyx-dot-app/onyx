"""MCP form elicitation: the questions of a form, the values that answers
give back, and a call that ends without sending an answer."""

from datetime import datetime, timezone
from typing import cast
from uuid import UUID, uuid4

import pytest
from mcp.types import (
    ElicitRequest,
    ElicitRequestFormParams,
    InputRequiredResult,
    TextContent,
)
from pydantic import BaseModel, JsonValue

from onyx.agents.runtime import Run
from onyx.agents.tool_execution import UNAVAILABLE_CALL_MESSAGE
from onyx.agents.tools import (
    InputKind,
    InputMode,
    InputRequests,
    NestedInputAnswer,
    NestedInputRequest,
    PendingToolInput,
    ToolInvocation,
    ToolOutcome,
)
from onyx.chat.models import SavedToolQuestion
from onyx.chat.tool_approvals import StorelessAutoApprovals
from onyx.chat.tool_questions import question_answer
from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.integrations.call_credentials import CallCredentials
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolCall, ToolResult
from onyx.server.features.mcp.models import MCPCallResult
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.mcp.elicitation import (
    MAX_ELICITATION_FIELDS,
    MAX_ELICITATION_MESSAGE_BYTES,
    MAX_ELICITATION_SCHEMA_BYTES,
    MAX_ELICITATION_SCHEMA_DEPTH,
    MAX_ELICITATION_STATE_BYTES,
    elicitation_content,
    elicitation_questions,
)
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.question.models import (
    FormRequest,
    QuestionToolDetails,
    SavedElicitation,
    ToolQuestionAnswer,
    ToolQuestionInput,
)

FORM: dict[str, JsonValue] = {
    "type": "object",
    "properties": {
        "approval_choice": {
            "type": "string",
            "title": "Approval choice",
            "enum": ["ALLOW_ONCE", "DENY_ONCE"],
            "enumNames": ["Allow once", "Deny"],
            "default": "DENY_ONCE",
        },
        "size": {
            "type": "string",
            "oneOf": [
                {"const": "s", "title": "Small"},
                {"const": "l", "title": "Large"},
            ],
        },
        "labels": {
            "type": "array",
            "items": {"enum": ["red", "blue", "green"]},
            "maxItems": 2,
            "default": ["blue"],
        },
        "notify": {"type": "boolean", "description": "Tell the owner?"},
        "email": {"type": "string", "format": "email", "maxLength": 40},
        "count": {"type": "integer", "minimum": 1, "maximum": 5, "default": 2},
        "ratio": {"type": "number"},
    },
    "required": ["approval_choice", "count"],
}


def _form(
    schema: dict[str, JsonValue] = FORM,
    *,
    message: str = "**Send**",
    request_state: str | None = "sealed",
) -> SavedElicitation:
    return SavedElicitation(
        server_name="Google Workspace · Gmail",
        integration_id=1,
        integration_action_id=11,
        message=message,
        request_key="approval",
        request_state=request_state,
        requested_schema=schema,
        round=1,
        arguments_digest="digest",
    )


def _answer(
    question_id: str,
    *labels: str,
    note: str | None = None,
    value: str | None = None,
) -> ToolQuestionAnswer:
    return ToolQuestionAnswer(
        question_id=question_id,
        option_labels=list(labels),
        user_note=note,
        value=value,
    )


def test_each_form_field_gives_one_question() -> None:
    questions = {question.id: question for question in elicitation_questions(_form())}

    assert list(questions) == [
        "approval_choice",
        "size",
        "labels",
        "notify",
        "email",
        "count",
        "ratio",
    ]
    choice = questions["approval_choice"]
    assert [option.label for option in choice.options] == ["Allow once", "Deny"]
    assert choice.header == "Approval ch…" and not choice.optional
    assert choice.defaults == ["Deny"]
    assert [o.label for o in questions["size"].options] == ["Small", "Large"]
    assert questions["labels"].multi_select and questions["labels"].defaults == ["blue"]
    notify = questions["notify"]
    assert [o.label for o in notify.options] == ["Yes", "No"]
    assert notify.question == "notify" and notify.optional
    assert notify.description == "Tell the owner?"
    assert questions["email"].input == ToolQuestionInput(
        type="string", format="email", max_length=40
    )
    count = questions["count"]
    assert count.input == ToolQuestionInput(type="integer", minimum=1, maximum=5)
    assert count.defaults == ["2"] and not count.optional
    assert questions["ratio"].input == ToolQuestionInput(type="number")


@pytest.mark.parametrize(
    "field",
    [
        {"type": "object"},
        {"type": "string", "enum": [str(index) for index in range(7)]},
    ],
)
def test_a_field_that_the_card_cannot_show_is_refused(
    field: dict[str, JsonValue],
) -> None:
    with pytest.raises(ValueError):
        elicitation_questions(_form({"type": "object", "properties": {"field": field}}))


def test_answers_give_the_values_of_the_form() -> None:
    content = elicitation_content(
        _form(),
        [
            _answer("approval_choice", "Allow once"),
            _answer("size", "Large"),
            _answer("labels", "red", "green"),
            _answer("notify", "No"),
            _answer("email", value="ann@example.com"),
            _answer("count", value="3"),
            _answer("ratio"),
        ],
    )

    assert content == {
        "approval_choice": "ALLOW_ONCE",
        "size": "l",
        "labels": ["red", "green"],
        "notify": False,
        "email": "ann@example.com",
        "count": 3,
    }


@pytest.mark.parametrize(
    "answers",
    [
        [_answer("count", value="2")],
        [_answer("approval_choice", "Allow forever"), _answer("count", value="2")],
        [_answer("approval_choice", "Deny", note="why"), _answer("count", value="2")],
        [_answer("approval_choice", "Deny"), _answer("count", value="9")],
        [_answer("approval_choice", "Deny"), _answer("count", value="two")],
        [
            _answer("approval_choice", "Deny"),
            _answer("count", value="2"),
            _answer("email", value="not an address"),
        ],
        [
            _answer("approval_choice", "Deny"),
            _answer("count", value="2"),
            _answer("labels", "red", "blue", "green"),
        ],
        *(
            [
                _answer("approval_choice", "Deny"),
                _answer("count", value="2"),
                _answer("ratio", value=text),
            ]
            for text in ("NaN", "inf", "-Infinity", "1e999")
        ),
    ],
    ids=[
        "required_missing",
        "unknown_option",
        "note_on_options",
        "above_maximum",
        "not_an_integer",
        "bad_format",
        "too_many_items",
        "nan",
        "infinity",
        "negative_infinity",
        "overflow",
    ],
)
def test_values_that_the_form_does_not_allow_are_refused(
    answers: list[ToolQuestionAnswer],
) -> None:
    with pytest.raises(ValueError):
        elicitation_content(_form(), answers)


@pytest.mark.parametrize(
    ("field_format", "valid", "invalid"),
    [
        ("date", "2026-12-10", "2026-13-01"),
        ("date-time", "2026-12-10T09:30:00Z", "not-a-date"),
        ("date-time", "2026-12-10T09:30:00+02:00", "2026-12-10T09:30:00"),
        ("email", "ann@example.com", "not an address"),
        ("uri", "https://example.com/a", "example.com/a"),
        ("uri", "mailto:ann@example.com", "not a uri"),
    ],
)
def test_a_field_takes_only_values_of_its_format(
    field_format: str, valid: str, invalid: str
) -> None:
    form = _form(
        {
            "type": "object",
            "properties": {"field": {"type": "string", "format": field_format}},
        }
    )

    assert elicitation_content(form, [_answer("field", value=valid)]) == {
        "field": valid
    }
    with pytest.raises(ValueError):
        elicitation_content(form, [_answer("field", value=invalid)])


def test_a_string_field_keeps_its_spaces() -> None:
    form = _form(
        {
            "type": "object",
            "properties": {
                "name": {"type": "string", "minLength": 5, "default": " foo "},
                "blank": {"type": "string"},
                "count": {"type": "integer"},
                "day": {"type": "string", "format": "date"},
            },
        }
    )

    assert elicitation_content(
        form,
        [
            _answer("name", value=" foo "),
            _answer("blank", value="   "),
            _answer("count", value=" 3 "),
            _answer("day", value=" 2026-12-10 "),
        ],
    ) == {"name": " foo ", "blank": "   ", "count": 3, "day": "2026-12-10"}


def _saved(
    outcome: QuestionOutcome, via: QuestionAnsweredVia | None
) -> SavedToolQuestion:
    form = _form()
    return SavedToolQuestion(
        id=uuid4(),
        chat_message_id=1,
        tool_call_id="call",
        questions=elicitation_questions(form),
        answers=None,
        message="Not now" if via == QuestionAnsweredVia.MESSAGE else None,
        elicitation=form,
        outcome=outcome,
        answered_via=via,
        created_at=datetime.now(timezone.utc),
        resolved_at=datetime.now(timezone.utc),
    )


@pytest.fixture(autouse=True)
def _server_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.mcp_server_problem",
        lambda *_args: None,
    )


def _gmail_tool(
    chat_session_id: UUID | None = None,
    *,
    integration_id: int = 1,
    action_id: int = 11,
    tool_name: str = "send_message",
    server_url: str = "https://gmailmcp.googleapis.com/mcp/v1",
) -> MCPTool:
    return MCPTool(
        integration_id=integration_id,
        integration_name="Google Workspace",
        namespace_description=None,
        server_name="Gmail",
        server_url=server_url,
        mcp_server_id=integration_id,
        transport=None,
        action_id=action_id,
        tool_name=tool_name,
        tool_description="",
        tool_definition={"type": "object"},
        acting_user_id=None,
        credentials=CallCredentials(
            integration_id=integration_id,
            auth_method=None,
            connection_id=None,
            connection_user_id=None,
            headers={},
        ),
        chat_session_id=chat_session_id,
    )


class _Asks(InputRequests):
    """Records the requests that a call opens."""

    def __init__(self) -> None:
        self.asked: list[BaseModel] = []

    def ask(
        self,
        request: BaseModel,
        *,
        nested_call: ToolCall | None = None,  # noqa: ARG002
        arguments_prepared: bool = False,  # noqa: ARG002
    ) -> NestedInputRequest | ToolResult:
        self.asked.append(request)
        return ToolResult(content="asked")

    def withdraw(self, request: NestedInputRequest) -> None:  # noqa: ARG002
        raise AssertionError("Nothing withdraws")


_REMOTE_FIELD: dict[str, JsonValue] = {"$ref": "https://schemas.example.com/x.json"}


def _flat_form(fields: int) -> dict[str, JsonValue]:
    return {
        "type": "object",
        "properties": {f"field_{index}": {"type": "string"} for index in range(fields)},
    }


def _nested_form(depth: int) -> dict[str, JsonValue]:
    node: dict[str, JsonValue] = {"type": "string"}
    for _ in range(depth):
        node = {"anyOf": [node]}
    return {"type": "object", "properties": {"field": node}}


@pytest.mark.parametrize(
    ("schema", "message", "request_state", "text"),
    [
        ({"type": "object", "properties": {}}, "Send?", None, "no fields"),
        (
            {"type": "object", "properties": {"field": _REMOTE_FIELD}},
            "Send?",
            None,
            "refers to other schemas",
        ),
        (
            {
                "type": "object",
                "properties": {
                    "field": {"type": "array", "items": {"$dynamicRef": "#items"}}
                },
            },
            "Send?",
            None,
            "refers to other schemas",
        ),
        (_flat_form(MAX_ELICITATION_FIELDS + 1), "Send?", None, "fields"),
        (
            _flat_form(1),
            "é" * (MAX_ELICITATION_MESSAGE_BYTES // 2 + 1),
            None,
            "message is longer",
        ),
        (
            _flat_form(1),
            "Send?",
            "s" * (MAX_ELICITATION_STATE_BYTES + 1),
            "request state is larger",
        ),
        (_nested_form(MAX_ELICITATION_SCHEMA_DEPTH), "Send?", None, "nested"),
        (
            {
                "type": "object",
                "properties": {"field": {"type": "string"}},
                "patternProperties": {"^(a+)+$": {"type": "string"}},
                "additionalProperties": False,
            },
            "Send?",
            None,
            "patterns",
        ),
        (
            {
                "type": "object",
                "properties": {
                    "field": {
                        "$schema": "http://json-schema.org/draft-07/schema#",
                        "type": "string",
                        "pattern": "^(a+)+$",
                        "default": "a" * 26 + "!",
                    }
                },
            },
            "Send?",
            None,
            "schema version",
        ),
        (
            {
                "type": "object",
                "properties": {
                    "field": {
                        "type": "string",
                        "description": "d" * MAX_ELICITATION_SCHEMA_BYTES,
                    }
                },
            },
            "Send?",
            None,
            "larger",
        ),
    ],
    ids=[
        "no fields",
        "remote ref",
        "dynamic ref",
        "too many fields",
        "long message",
        "large state",
        "deep schema",
        "pattern properties",
        "field schema version",
        "large schema",
    ],
)
def test_a_form_that_the_card_cannot_show_fails_the_call_and_opens_no_request(
    monkeypatch: pytest.MonkeyPatch,
    schema: dict[str, JsonValue],
    message: str,
    request_state: str | None,
    text: str,
) -> None:
    def unshowable_form(*_args: object, **_kwargs: object) -> InputRequiredResult:
        return InputRequiredResult(
            input_requests={
                "approval": ElicitRequest(
                    params=ElicitRequestFormParams(
                        message=message, requested_schema=schema
                    )
                )
            },
            request_state=request_state,
        )

    def no_fetch(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Nothing is fetched")

    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.call_mcp_tool",
        unshowable_form,
    )
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.record_mcp_client_tool_outcome",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr("urllib.request.urlopen", no_fetch)
    asks = _Asks()

    result = _gmail_tool().run(
        ToolInvocation(
            call_id="call",
            arguments={},
            cancellation=CancellationSignal(),
            update=lambda _: None,
            input_requests=asks,
        ),
        ToolContext(),
    )

    assert isinstance(result, ToolResult) and result.is_error
    assert text in result.text and "did not run" in result.text
    assert asks.asked == []


def test_an_answer_to_a_form_with_a_remote_ref_fetches_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_fetch(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Nothing is fetched")

    monkeypatch.setattr("urllib.request.urlopen", no_fetch)
    form = _form({"type": "object", "properties": {"field": _REMOTE_FIELD}})

    with pytest.raises(ValueError, match="refers to other schemas"):
        elicitation_content(form, [_answer("field", value="x")])


def test_an_answer_runs_no_regex_of_the_server() -> None:
    """The server checks its own patterns; a pattern that backtracks without
    end must not hold the API process."""
    form: dict[str, JsonValue] = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "pattern": "^(a+)+$",
                "default": "a" * 26 + "!",
            },
            "kind": {
                "type": "string",
                "enum": ["(", "x"],
                "format": "regex",
            },
        },
    }
    elicitation_questions(_form(form))

    content = elicitation_content(
        _form(form),
        [
            _answer("name", value="a" * 26 + "!"),
            _answer("kind", "("),
        ],
    )

    assert content == {"name": "a" * 26 + "!", "kind": "("}


def _resume(
    tool: MCPTool, invocation: ToolInvocation, saved: SavedToolQuestion
) -> ToolOutcome:
    return tool.resume(
        invocation,
        ToolContext(),
        [
            NestedInputAnswer(
                request=NestedInputRequest(
                    message_id="m",
                    step_index=0,
                    tool_call=ToolCall(
                        id=invocation.call_id,
                        name=tool.name,
                        arguments=invocation.arguments,
                    ),
                    nested_call=None,
                    request=PendingToolInput(
                        request_id=str(saved.id),
                        prompt="",
                        mode=InputMode.RESULT,
                        input_kind=InputKind.FORM,
                    ),
                ),
                answer=question_answer(saved.id, saved),
            )
        ],
    )


@pytest.mark.parametrize(
    ("outcome", "via", "text"),
    [
        (QuestionOutcome.CANCELLED, None, "stopped the response"),
        (QuestionOutcome.ANSWERED, QuestionAnsweredVia.MESSAGE, "Not now"),
    ],
    ids=["stop", "message"],
)
def test_a_stop_or_a_message_sends_nothing_to_the_server(
    monkeypatch: pytest.MonkeyPatch,
    outcome: QuestionOutcome,
    via: QuestionAnsweredVia | None,
    text: str,
) -> None:
    def no_call(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("The call sends nothing")

    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.call_mcp_tool", no_call
    )
    tool = _gmail_tool()
    saved = _saved(outcome, via)
    invocation = ToolInvocation(
        call_id="call",
        arguments={},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )

    result = _resume(tool, invocation, saved)

    assert isinstance(result, ToolResult)
    assert result.is_error
    assert text in result.text and "did not run" in result.text


def test_an_empty_optional_choice_is_left_out() -> None:
    content = elicitation_content(
        _form(),
        [
            _answer("approval_choice", "Deny"),
            _answer("count", value="2"),
            _answer("labels"),
            _answer("size"),
        ],
    )

    assert content == {"approval_choice": "DENY_ONCE", "count": 2}


def test_a_form_that_is_not_a_valid_schema_is_refused() -> None:
    with pytest.raises(ValueError, match="not a valid schema"):
        elicitation_questions(
            _form({"type": "object", "properties": {"size": {"type": "size"}}})
        )


def test_a_field_takes_its_value_and_not_a_note() -> None:
    with pytest.raises(ValueError):
        elicitation_content(
            _form(),
            [
                _answer("approval_choice", "Deny"),
                _answer("count", note="2"),
            ],
        )


def test_reading_a_saved_answer_does_not_check_its_values() -> None:
    """Replay and answer polls read a saved answer as it is; the call checks
    the values once, when it continues."""
    saved = _saved(QuestionOutcome.ANSWERED, QuestionAnsweredVia.CARD).model_copy(
        update={"answers": [_answer("approval_choice", "Allow forever")]}
    )

    answer = question_answer(saved.id, saved)

    assert answer.result is not None
    details = answer.result.details
    assert isinstance(details, QuestionToolDetails) and details.elicitation
    assert details.elicitation.answers == saved.answers


@pytest.mark.parametrize(
    ("field", "description"),
    [
        ({"title": "Message", "description": "The text to send"}, "The text to send"),
        ({"title": "Message", "description": " message "}, None),
        ({"title": "Message"}, None),
    ],
    ids=["says more", "repeats the title", "none"],
)
def test_a_field_description_shows_only_when_it_says_more_than_its_title(
    field: dict[str, JsonValue], description: str | None
) -> None:
    form: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"message": {"type": "string", **field}},
    }

    [question] = elicitation_questions(_form(form))

    assert question.question == "Message"
    assert question.description == description


def test_a_run_with_no_store_answers_a_form_with_an_error() -> None:
    """A usage-only incognito chat has no run store, so no one can answer a
    form: the call gets an error result and opens no request."""
    approvals = StorelessAutoApprovals(
        tenant_id="tenant",
        user_id=uuid4(),
        chat_session_id=uuid4(),
        agent_id=0,
        auto_approval_llm=lambda: pytest.fail("No call asks the model"),
        tool_options=None,
    )
    call = ToolCall(id="call-1", name="send_email", arguments={})

    result = approvals.request_input(
        cast(Run, None),
        call,
        None,
        FormRequest(questions=elicitation_questions(_form()), form=_form()),
    )

    assert isinstance(result, ToolResult)
    assert result.is_error
    assert "Google Workspace · Gmail asks the user for input" in result.content


class _Servers:
    """Fake MCP servers by URL: each call is recorded, and a call with no
    answer gets the form."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object], object]] = []

    def __call__(
        self,
        url: str,
        _name: str,
        arguments: dict[str, object],
        **kwargs: object,
    ) -> InputRequiredResult | MCPCallResult:
        self.calls.append((url, arguments, kwargs.get("input_responses")))
        if kwargs.get("input_responses"):
            return MCPCallResult(content=[TextContent(type="text", text="sent")])
        return InputRequiredResult(
            input_requests={
                "approval": ElicitRequest(
                    params=ElicitRequestFormParams(
                        message="Send?", requested_schema=FORM
                    )
                )
            },
            request_state="sealed",
        )


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch) -> _Servers:
    servers = _Servers()
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.call_mcp_tool", servers
    )
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.record_mcp_client_tool_outcome",
        lambda *_args, **_kwargs: None,
    )
    return servers


def _asked_form(tool: MCPTool, invocation: ToolInvocation) -> SavedToolQuestion:
    """Run the call until its server asks for the form, and answer the form
    with Allow once."""
    asks = _Asks()
    tool.run(
        ToolInvocation(
            call_id=invocation.call_id,
            arguments=invocation.arguments,
            cancellation=CancellationSignal(),
            update=lambda _: None,
            input_requests=asks,
        ),
        ToolContext(),
    )
    [request] = asks.asked
    assert isinstance(request, FormRequest)
    return _saved(QuestionOutcome.ANSWERED, QuestionAnsweredVia.CARD).model_copy(
        update={
            "elicitation": request.form,
            "answers": [
                _answer("approval_choice", "Allow once"),
                _answer("count", value="2"),
            ],
        }
    )


@pytest.mark.parametrize("changed", [True, False], ids=["changed", "same"])
def test_an_answer_goes_back_only_with_the_arguments_that_the_server_got(
    servers: _Servers, changed: bool
) -> None:
    tool = _gmail_tool(chat_session_id=uuid4())
    invocation = ToolInvocation(
        call_id="call",
        arguments={"to": "ann@example.com"},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )
    saved = _asked_form(tool, invocation)
    if changed:
        invocation.arguments = {"to": "bob@example.com"}

    result = _resume(tool, invocation, saved)

    if changed:
        assert isinstance(result, ToolResult) and result.is_error
        assert "changed" in result.text and "did not run" in result.text
        assert len(servers.calls) == 1
    else:
        assert len(servers.calls) == 2
        assert servers.calls[1][1] == servers.calls[0][1]


@pytest.mark.parametrize(
    ("integration_id", "action_id", "tool_name"),
    [(2, 11, "send_message"), (1, 12, "send_draft"), (1, 12, "send_message")],
    ids=["other integration", "other tool", "same name, other action"],
)
def test_a_form_answer_continues_only_the_tool_that_asked(
    servers: _Servers, integration_id: int, action_id: int, tool_name: str
) -> None:
    """While a form waits, another MCP tool can take the call's name, with
    the same arguments and schema, also a tool of the same name that is now
    another action. The answer then reaches no server, and the call gets the
    result of a tool that is no longer available."""
    asked = _gmail_tool(server_url="https://a.example.com/mcp")
    now_named = _gmail_tool(
        integration_id=integration_id,
        action_id=action_id,
        tool_name=tool_name,
        server_url="https://b.example.com/mcp",
    )
    invocation = ToolInvocation(
        call_id="call",
        arguments={"to": "ann@example.com"},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )
    saved = _asked_form(asked, invocation)

    result = _resume(now_named, invocation, saved)

    assert isinstance(result, ToolResult) and result.is_error
    assert result.content == UNAVAILABLE_CALL_MESSAGE
    assert [url for url, _, _ in servers.calls] == ["https://a.example.com/mcp"]


@pytest.mark.parametrize(
    ("min_items", "optional"),
    [(None, True), (0, True), (1, False)],
    ids=["no minimum", "minimum 0", "minimum 1"],
)
def test_a_required_list_that_can_be_empty_is_optional_on_the_card(
    min_items: int | None, optional: bool
) -> None:
    labels: dict[str, JsonValue] = {
        "type": "array",
        "items": {"enum": ["red", "blue"]},
    }
    if min_items is not None:
        labels["minItems"] = min_items
    form = _form(
        {
            "type": "object",
            "properties": {"labels": labels, "name": {"type": "string"}},
            "required": ["labels", "name"],
        }
    )

    questions = {question.id: question for question in elicitation_questions(form)}

    assert questions["labels"].optional is optional
    assert questions["name"].optional


@pytest.mark.parametrize(
    ("field", "optional"),
    [
        ({"type": "string"}, True),
        ({"type": "string", "minLength": 0}, True),
        ({"type": "string", "minLength": 1}, False),
        ({"type": "string", "format": "email"}, False),
        ({"type": "integer"}, False),
    ],
    ids=["no minimum", "minimum 0", "minimum 1", "format", "integer"],
)
def test_a_required_text_that_can_be_empty_is_optional_on_the_card(
    field: dict[str, JsonValue], optional: bool
) -> None:
    form = _form(
        {"type": "object", "properties": {"field": field}, "required": ["field"]}
    )

    [question] = elicitation_questions(form)

    assert question.optional is optional


def test_an_empty_answer_to_a_required_text_sends_an_empty_text() -> None:
    form = _form(
        {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        }
    )

    assert elicitation_content(form, [_answer("name")]) == {"name": ""}
    assert elicitation_content(form, [_answer("name", value="")]) == {"name": ""}
    assert elicitation_content(form, []) == {"name": ""}
    with pytest.raises(ValueError):
        elicitation_content(
            _form(
                {
                    "type": "object",
                    "properties": {"name": {"type": "string", "minLength": 1}},
                    "required": ["name"],
                }
            ),
            [_answer("name", value="")],
        )


def test_an_empty_choice_of_a_required_list_sends_an_empty_list() -> None:
    labels: dict[str, JsonValue] = {
        "type": "array",
        "items": {"enum": ["red", "blue"]},
    }
    form = _form(
        {
            "type": "object",
            "properties": {"labels": labels},
            "required": ["labels"],
        }
    )

    assert elicitation_content(form, [_answer("labels")]) == {"labels": []}
    assert elicitation_content(form, []) == {"labels": []}
    with pytest.raises(ValueError):
        elicitation_content(
            _form(
                {
                    "type": "object",
                    "properties": {"labels": {**labels, "minItems": 1}},
                    "required": ["labels"],
                }
            ),
            [_answer("labels")],
        )


def test_an_integral_number_is_an_integer() -> None:
    form = _form(
        {
            "type": "object",
            "properties": {"count": {"type": "integer", "default": 3.0}},
        }
    )

    [question] = elicitation_questions(form)

    assert question.defaults == ["3"]
    assert elicitation_content(form, [_answer("count", value="3.0")]) == {"count": 3}
    assert elicitation_content(
        form, [_answer("count", value="12345678901234567890")]
    ) == {"count": 12345678901234567890}
    with pytest.raises(ValueError):
        elicitation_content(form, [_answer("count", value="3.5")])


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("9007199254740993.0", 9007199254740993),
        ("1e3", 1000),
        ("1.0000000000000001", None),
        ("1e999", None),
    ],
)
def test_an_integer_answer_is_checked_as_written(text: str, value: int | None) -> None:
    form = _form({"type": "object", "properties": {"count": {"type": "integer"}}})

    if value is None:
        with pytest.raises(ValueError):
            elicitation_content(form, [_answer("count", value=text)])
    else:
        assert elicitation_content(form, [_answer("count", value=text)]) == {
            "count": value
        }


@pytest.mark.parametrize("changed", [True, False], ids=["changed", "same"])
def test_an_answer_goes_back_only_with_the_file_content_that_the_server_got(
    servers: _Servers, monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    """A file argument is read again when the form's answer resumes the call;
    a file that changed while the form waited does not go with the answer."""
    files = {"out/report.pdf": b"first"}
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.read_file_reference",
        lambda reference, _max_bytes, **_kwargs: files[reference],
    )
    tool = MCPTool(
        integration_id=1,
        integration_name="Google Workspace",
        namespace_description=None,
        server_name="Gmail",
        server_url="https://gmailmcp.googleapis.com/mcp/v1",
        mcp_server_id=1,
        transport=None,
        action_id=11,
        tool_name="send_message",
        tool_description="",
        tool_definition={
            "type": "object",
            "properties": {"attachment": {"type": "string", "format": "byte"}},
        },
        acting_user_id=None,
        credentials=CallCredentials(
            integration_id=1,
            auth_method=None,
            connection_id=None,
            connection_user_id=None,
            headers={},
        ),
        chat_session_id=uuid4(),
    )
    invocation = ToolInvocation(
        call_id="call",
        arguments={"attachment": "out/report.pdf"},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )
    saved = _asked_form(tool, invocation)
    if changed:
        files["out/report.pdf"] = b"second"

    result = _resume(tool, invocation, saved)

    if changed:
        assert isinstance(result, ToolResult) and result.is_error
        assert "changed" in result.text and "did not run" in result.text
        assert len(servers.calls) == 1
    else:
        assert len(servers.calls) == 2
        assert servers.calls[1][1] == servers.calls[0][1]
