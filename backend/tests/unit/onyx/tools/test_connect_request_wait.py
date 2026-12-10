"""A call that needs the user to connect an integration waits where a user
can answer, and fails as before where none can."""

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

import httpx2
import pytest

from onyx.agents.events import InputEndedEvent, InputRequiredEvent
from onyx.agents.tools import (
    InputKind,
    InputMode,
    PendingToolInput,
    ToolInvocation,
)
from onyx.chat.models import SavedToolQuestion
from onyx.chat.renderer import ToolRenderer
from onyx.chat.run_store import _is_connect_request
from onyx.chat.tool_questions import (
    CONNECT_QUESTION_ID,
    CONNECTED_LABEL,
    NOT_CONNECTED_LABEL,
    connect_target,
    connected,
    question_answer,
)
from onyx.db.enums import IntegrationAuthMethod, QuestionAnsweredVia, QuestionOutcome
from onyx.integrations.call_credentials import CallCredentials
from onyx.integrations.connection_models import ConnectionState
from onyx.integrations.connections import ConnectionProblem
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolCall, ToolResult
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    ToolQuestionRequest,
    ToolQuestionResolved,
)
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.api_app.connect_tool import (
    AppConnectTool,
    ask_to_connect_or,
)
from onyx.tools.tool_implementations.code_mode.code_mode_tool import with_code_mode
from onyx.tools.tool_implementations.code_mode.shapes import CLAUDE_CODE_MODE
from onyx.tools.tool_implementations.mcp.mcp_tool import MCPTool
from onyx.tools.tool_implementations.question.models import (
    ConnectTarget,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionOption,
)
from onyx.tools.tool_name import can_ask_to_connect

FAILURE = ToolResult(content="Not connected", is_error=True)
QUESTION = ToolQuestion(
    id=CONNECT_QUESTION_ID,
    header="Connect",
    question="Connect GitHub to continue.",
    options=[
        ToolQuestionOption(label=CONNECTED_LABEL, description="Sign in."),
        ToolQuestionOption(label=NOT_CONNECTED_LABEL, description="Continue."),
    ],
    connect=ConnectTarget(integration_id=9, name="GitHub"),
)
REQUEST = PendingToolInput(
    request_id=str(uuid4()),
    prompt="Connect GitHub to continue.",
    mode=InputMode.RESULT,
    display_name="GitHub",
    display_arguments={"questions": [QUESTION.model_dump(mode="json")]},
    input_kind=InputKind.CONNECT,
)


@pytest.fixture(autouse=True)
def _server_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "onyx.tools.tool_implementations.mcp.mcp_tool.mcp_server_problem",
        lambda *_args: None,
    )


def _asks(asked: list[tuple[str, int, str, bool]]) -> ToolContext:
    def ask(
        call_id: str, integration_id: int, name: str, needs_admin: bool
    ) -> PendingToolInput:
        asked.append((call_id, integration_id, name, needs_admin))
        return REQUEST

    return ToolContext(ask_to_connect=ask)


def _invocation() -> ToolInvocation:
    return ToolInvocation(
        call_id="call",
        arguments={},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )


def test_a_call_waits_for_the_user_to_connect() -> None:
    asked: list[tuple[str, int, str, bool]] = []
    outcome = ask_to_connect_or(
        FAILURE,
        context=_asks(asked),
        call_id="call",
        integration_id=9,
        integration_name="GitHub",
        user_can_connect=True,
    )
    assert outcome is REQUEST
    assert asked == [("call", 9, "GitHub", False)]


@pytest.mark.parametrize(
    "context, user_can_connect",
    [
        (ToolContext(), True),
        (_asks([]), False),
        (_asks([]).model_copy(update={"program_call": True}), True),
    ],
    ids=["no user to ask", "only an admin can connect", "a program's call"],
)
def test_a_call_that_cannot_wait_fails(
    context: ToolContext, user_can_connect: bool
) -> None:
    outcome = ask_to_connect_or(
        FAILURE,
        context=context,
        call_id="call",
        integration_id=9,
        integration_name="GitHub",
        user_can_connect=user_can_connect,
    )
    assert outcome is FAILURE


def _connect_tool(
    code: ConnectionState,
    shared: bool = False,
    auth_method: IntegrationAuthMethod = IntegrationAuthMethod.API_KEY,
    task_run: bool = False,
) -> AppConnectTool:
    return AppConnectTool(
        integration_id=9,
        integration_name="GitHub",
        problem=ConnectionProblem(code=code, reason="Sign in to GitHub."),
        shared=shared,
        auth_method=auth_method,
        task_run=task_run,
    )


def test_the_connect_tool_fails_for_a_sign_in_the_card_cannot_make() -> None:
    asked: list[tuple[str, int, str, bool]] = []
    tool = _connect_tool(
        ConnectionState.NEEDS_RECONNECT, auth_method=IntegrationAuthMethod.ONYX_LOGIN
    )
    outcome = tool.run(_invocation(), _asks(asked))
    assert isinstance(outcome, ToolResult) and outcome.is_error
    assert asked == []
    # The user fixes an own sign-in, so the result does not name an admin.
    assert "Sign in to GitHub." in outcome.text
    assert "admin" not in outcome.text


def test_the_connect_tool_waits_for_a_sign_in_the_user_can_make() -> None:
    asked: list[tuple[str, int, str, bool]] = []
    tool = _connect_tool(ConnectionState.NOT_CONNECTED)
    assert tool.run(_invocation(), _asks(asked)) is REQUEST
    assert asked == [("call", 9, "GitHub", False)]


def test_the_connect_tool_fails_for_a_sign_in_only_an_admin_can_fix() -> None:
    asked: list[tuple[str, int, str, bool]] = []
    tool = _connect_tool(ConnectionState.NOT_CONNECTED, shared=True)
    outcome = tool.run(_invocation(), _asks(asked))
    assert isinstance(outcome, ToolResult) and outcome.is_error
    assert asked == []


@pytest.mark.parametrize(
    "code, shared, auth_method, needs_admin",
    [
        (ConnectionState.NOT_CONNECTED, False, IntegrationAuthMethod.API_KEY, False),
        (ConnectionState.NOT_CONNECTED, True, IntegrationAuthMethod.API_KEY, True),
        (ConnectionState.NOT_SET_UP, False, IntegrationAuthMethod.API_KEY, True),
    ],
    ids=[
        "the owner can connect",
        "a shared sign-in",
        "not set up",
    ],
)
def test_a_scheduled_run_waits_also_for_a_fix_only_an_admin_can_make(
    code: ConnectionState,
    shared: bool,
    auth_method: IntegrationAuthMethod,
    needs_admin: bool,
) -> None:
    asked: list[tuple[str, int, str, bool]] = []
    tool = _connect_tool(code, shared=shared, auth_method=auth_method, task_run=True)
    assert tool.run(_invocation(), _asks(asked)) is REQUEST
    assert asked == [("call", 9, "GitHub", needs_admin)]


def test_code_mode_offers_a_connect_tool_that_can_wait_as_the_models_own_call() -> None:
    waits = _connect_tool(ConnectionState.NOT_CONNECTED)
    needs_admin = AppConnectTool(
        integration_id=10,
        integration_name="Linear",
        problem=ConnectionProblem(
            code=ConnectionState.NOT_CONNECTED, reason="Sign in to Linear."
        ),
        shared=True,
        auth_method=IntegrationAuthMethod.API_KEY,
    )
    offered, cells = with_code_mode([waits, needs_admin], CLAUDE_CODE_MODE)
    # A program's call cannot wait, so only the other tool is a function.
    assert cells is not None
    assert waits in offered
    assert needs_admin not in offered


def _saved(
    label: str | None, via: QuestionAnsweredVia = QuestionAnsweredVia.CARD
) -> SavedToolQuestion:
    now = datetime.now(timezone.utc)
    return SavedToolQuestion(
        id=uuid4(),
        chat_message_id=1,
        tool_call_id="call",
        questions=[QUESTION],
        answers=None
        if label is None
        else [
            ToolQuestionAnswer(question_id=CONNECT_QUESTION_ID, option_labels=[label])
        ],
        message="use the docs instead" if label is None else None,
        outcome=QuestionOutcome.ANSWERED,
        answered_via=via,
        created_at=now,
        resolved_at=now,
    )


def test_the_model_reads_that_the_integration_is_connected() -> None:
    saved = _saved(CONNECTED_LABEL)
    assert connect_target(saved.questions) == QUESTION.connect
    assert connected(saved.answers)
    answer = question_answer(saved.id, saved)
    assert answer.result is not None and not answer.result.is_error
    assert "GitHub is connected now" in answer.result.text


def test_the_model_reads_that_the_user_did_not_connect() -> None:
    saved = _saved(NOT_CONNECTED_LABEL)
    assert not connected(saved.answers)
    answer = question_answer(saved.id, saved)
    assert answer.result is not None
    assert "chose not to connect GitHub" in answer.result.text


def test_a_typed_message_answers_a_connect_request_as_typed() -> None:
    saved = _saved(None, QuestionAnsweredVia.MESSAGE)
    answer = question_answer(saved.id, saved)
    assert answer.result is not None
    assert answer.result.text == "use the docs instead"


def test_the_models_own_questions_are_not_a_connect_request() -> None:
    plain = QUESTION.model_copy(update={"connect": None})
    assert connect_target([plain]) is None
    assert connect_target([QUESTION, QUESTION]) is None


def test_a_waiting_call_shows_its_connect_card_and_how_it_ended() -> None:
    call = ToolCall(id="call", name="app__9__connect", arguments={})
    renderer = ToolRenderer(call, Placement(turn_index=0))
    saved = _saved(CONNECTED_LABEL)
    [asked] = renderer.consume(
        InputRequiredEvent(
            run_id="1",
            message_id="message",
            step_index=0,
            tool_call=call,
            request=REQUEST,
        )
    )
    assert isinstance(asked.obj, ToolQuestionRequest)
    assert asked.obj.questions == [QUESTION]
    assert asked.obj.question_request_id == REQUEST.request_id
    [ended] = renderer.consume(
        InputEndedEvent(
            run_id="1",
            message_id="message",
            step_index=0,
            tool_call=call,
            request=REQUEST,
            answer=question_answer(saved.id, saved),
        )
    )
    assert isinstance(ended.obj, ToolQuestionResolved)
    assert ended.obj.outcome == "answered"
    assert connected(ended.obj.answers)


def test_a_tools_other_result_request_has_no_card() -> None:
    call = ToolCall(id="call", name="other", arguments={})
    renderer = ToolRenderer(call, Placement(turn_index=0))
    request = REQUEST.model_copy(update={"display_arguments": None})
    assert (
        renderer.consume(
            InputRequiredEvent(
                run_id="1",
                message_id="message",
                step_index=0,
                tool_call=call,
                request=request,
            )
        )
        == []
    )


MCP_MODULE = "onyx.tools.tool_implementations.mcp.mcp_tool"


def _mcp_tool(own_sign_in: bool) -> MCPTool:
    return MCPTool(
        mcp_server_id=3,
        integration_id=9,
        integration_name="GitHub",
        namespace_description=None,
        server_url="https://mcp.example/mcp",
        transport=None,
        action_key="get_me",
        tool_name="get_me",
        tool_description="Get the user",
        tool_definition={},
        acting_user_id=uuid4(),
        credentials=CallCredentials(
            integration_id=9,
            auth_method=IntegrationAuthMethod.API_KEY,
            connection_id=7,
            connection_user_id=uuid4() if own_sign_in else None,
            headers={"Authorization": "Bearer stored"},
            secret_fingerprint="stored",
            expires_at=None,
        ),
    )


def _rejected(status: int) -> httpx2.HTTPStatusError:
    return httpx2.HTTPStatusError(
        "upstream rejected the request",
        request=httpx2.Request("POST", "https://mcp.example/mcp"),
        response=httpx2.Response(status),
    )


@pytest.mark.parametrize(
    "status, own_sign_in, marked, waits",
    [
        (401, True, True, True),
        (403, True, True, False),
        (401, False, True, False),
        (401, True, False, False),
    ],
    ids=[
        "a rejected own sign-in",
        "a refused call",
        "an organization sign-in",
        "a sign-in the user already replaced",
    ],
)
def test_an_mcp_call_waits_only_for_a_sign_in_the_user_can_renew(
    status: int, own_sign_in: bool, marked: bool, waits: bool
) -> None:
    asked: list[tuple[str, int, str, bool]] = []
    with (
        patch(f"{MCP_MODULE}.call_mcp_tool", side_effect=_rejected(status)),
        patch(f"{MCP_MODULE}.mark_credential_rejected", return_value=marked),
        patch(f"{MCP_MODULE}.record_mcp_client_tool_outcome"),
    ):
        outcome = _mcp_tool(own_sign_in).run(_invocation(), _asks(asked))
    assert (outcome is REQUEST) is waits
    assert asked == ([("call", 9, "GitHub", False)] if waits else [])


def test_an_mcp_call_after_a_wait_reads_the_new_sign_in() -> None:
    tool = _mcp_tool(own_sign_in=True)
    renewed = tool._credentials.model_copy(
        update={"headers": {"Authorization": "Bearer renewed"}}
    )
    with (
        patch(f"{MCP_MODULE}.call_mcp_tool", side_effect=_rejected(401)),
        patch(f"{MCP_MODULE}.mark_credential_rejected", return_value=True),
        patch(f"{MCP_MODULE}.record_mcp_client_tool_outcome"),
    ):
        assert tool.run(_invocation(), _asks([])) is REQUEST
    with (
        patch(f"{MCP_MODULE}.resolve_fresh_call_credentials", return_value=renewed),
        patch(f"{MCP_MODULE}.call_mcp_tool", side_effect=_rejected(500)) as call,
        patch(f"{MCP_MODULE}.record_mcp_client_tool_outcome"),
    ):
        tool.run(_invocation(), _asks([]))
    assert call.call_args.kwargs["connection_headers"]["Authorization"] == (
        "Bearer renewed"
    )


@pytest.mark.parametrize(
    "name, can_ask",
    [
        ("mcp__9__GitHub__get_me", True),
        ("app__9__connect", True),
        ("app__9__github_user_read", False),
        ("custom__4__list_reports", False),
        ("search", False),
    ],
)
def test_only_an_mcp_tool_or_a_connect_tool_can_ask_to_connect(
    name: str, can_ask: bool
) -> None:
    assert can_ask_to_connect(name) is can_ask


@pytest.mark.parametrize(
    "code, waits",
    [
        (ConnectionState.NEEDS_RECONNECT, True),
        (ConnectionState.NOT_SET_UP, False),
    ],
)
def test_an_mcp_call_does_not_wait_for_a_sign_in_that_an_admin_must_set_up(
    code: ConnectionState, waits: bool
) -> None:
    tool = _mcp_tool(own_sign_in=True)
    tool._awaits_reconnect = True
    problem = ConnectionProblem(code=code, reason="Sign in again.")
    with (
        patch(f"{MCP_MODULE}.resolve_fresh_call_credentials", return_value=problem),
        patch(f"{MCP_MODULE}.record_mcp_client_tool_outcome"),
    ):
        outcome = tool.run(_invocation(), _asks([]))
    assert (outcome is REQUEST) is waits


def test_a_live_run_does_not_take_the_answer_of_a_connect_request() -> None:
    """Its answer waits for the run to park, so the resume builds the tools."""
    assert _is_connect_request(REQUEST)
    question = REQUEST.model_copy(update={"input_kind": InputKind.QUESTION})
    assert not _is_connect_request(question)
    form = REQUEST.model_copy(update={"input_kind": InputKind.FORM})
    assert not _is_connect_request(form)
    approval = REQUEST.model_copy(update={"approval": True})
    assert not _is_connect_request(approval)


def test_a_scheduled_run_does_not_wait_for_a_sign_in_the_card_cannot_make() -> None:
    asked: list[tuple[str, int, str, bool]] = []
    tool = _connect_tool(
        ConnectionState.NEEDS_RECONNECT,
        auth_method=IntegrationAuthMethod.ONYX_LOGIN,
        task_run=True,
    )
    outcome = tool.run(_invocation(), _asks(asked))
    assert isinstance(outcome, ToolResult) and outcome.is_error
    assert asked == []
    # The model reads how the user repairs it.
    assert "Sign in to GitHub." in outcome.text
