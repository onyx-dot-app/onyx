"""An MCP server asks the user for input during a chat tool call (2026-07-28
elicitation), and shows the call's progress.

The call waits as a question that the server wrote: the stream stops, the
card shows the server's form or link, and the answer continues the same call
with the server's request state. The mock server's tools are in
`mock_services/mcp_test_server/elicitation_tools.py`.

With code mode on, the model calls MCP tools only from a program, which a
call does not offer input to, so the direct-call tests need code mode off."""

import json
from collections.abc import Callable, Generator, Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest

from onyx.db.enums import IntegrationActionPolicyValue
from onyx.server.query_and_chat.models import CurrentStreamInfo, SendMessageRequest
from onyx.server.query_and_chat.streaming_models import (
    AWAITING_USER,
    CustomToolDelta,
    CustomToolProgress,
    OverallStop,
    Packet,
    PacketObj,
    ToolQuestionRequest,
    ToolQuestionResolved,
)
from onyx.tools.tool_implementations.code_mode.stubs import function_name
from tests.integration.common_utils.integration_rows import (
    link_persona,
    only_actions,
    set_admin_policies,
)
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    requires_code_mode,
)
from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import (
    DATestChatSession,
    DATestPersona,
    DATestUser,
)
from tests.integration.mock_services.mcp_test_server.elicitation_tools import (
    BILLING_URL,
    BOOKING_KEY,
    BOOKING_SCHEMA,
)
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)
from tests.integration.tests.mcp.conftest import ConnectedMCPServer

CALL_ID = "call_interactive"
TOOLS = [
    "book_table",
    "confirm_billing",
    "plan_trip",
    "count_slowly",
    "insist",
    "oversized_form",
]
NewChat = Callable[[], UUID]


@pytest.fixture
def new_chat(
    connected_mcp_server: ConnectedMCPServer, admin_user: DATestUser
) -> Generator[NewChat, None, None]:
    """A chat whose agent has the server's interactive tools, which run with
    no approval. Teardown deletes the chats and their agents."""
    set_admin_policies(
        connected_mcp_server.integration_id,
        dict.fromkeys(TOOLS, IntegrationActionPolicyValue.ALLOW),
    )
    personas: list[DATestPersona] = []
    chats: list[DATestChatSession] = []

    def create() -> UUID:
        persona = PersonaManager.create(tool_ids=[], user_performing_action=admin_user)
        # Tracked at once, so a failed step below still deletes it.
        personas.append(persona)
        link_persona(
            persona.id, connected_mcp_server.integration_id, only_actions(TOOLS)
        )
        chat = ChatSessionManager.create(
            persona_id=persona.id, user_performing_action=admin_user
        )
        chats.append(chat)
        return chat.id

    try:
        yield create
    finally:
        for chat in chats:
            ChatSessionManager.delete(chat, admin_user)
        for persona in personas:
            PersonaManager.delete(persona, admin_user)


def _script(
    mock_llm: MockLLMScript,
    server: ConnectedMCPServer,
    nonce: str,
    tool: str,
    arguments: dict[str, Any],
) -> None:
    """The model calls `tool` once, then answers once it has the result."""
    call = ToolCall(id=CALL_ID, name=server.callable_name(tool), arguments=arguments)
    mock_llm.conversation(
        nonce,
        Reply(tool_calls=[call], conditions=RequestConditions(offers=[call.name])),
        Reply(text="Done.", conditions=RequestConditions(has_results_for=[CALL_ID])),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )


def _result(mock_llm: MockLLMScript, nonce: str) -> str:
    """The call's result that the model read last."""
    result = mock_llm.requests_in(nonce)[-1].tool_result(CALL_ID)
    assert result is not None
    return result


def _packets(response: httpx2.Response) -> Iterator[PacketObj]:
    response.raise_for_status()
    for line in response.iter_lines():
        data = json.loads(line) if line else {}
        if "obj" in data:
            yield Packet.model_validate(data).obj


def _http(streaming_api: str, user: DATestUser) -> httpx2.Client:
    return httpx2.Client(
        base_url=streaming_api, headers=user.headers, cookies=user.cookies, timeout=60
    )


def _send(http: httpx2.Client, chat_session_id: UUID, message: str) -> list[PacketObj]:
    request = SendMessageRequest(chat_session_id=chat_session_id, message=message)
    with http.stream(
        "POST", "/chat/send-chat-message", json=request.model_dump(mode="json")
    ) as response:
        return list(_packets(response))


def _follow(
    http: httpx2.Client, chat_session_id: UUID, continuation: dict[str, object]
) -> list[PacketObj]:
    stream = CurrentStreamInfo.model_validate(continuation)
    with http.stream(
        "GET",
        f"/chat/chat-session/{chat_session_id}/resume-stream",
        params={"cursor": 0, "stream_id": stream.stream_id},
    ) as response:
        return list(_packets(response))


def _answer(
    http: httpx2.Client, asked: ToolQuestionRequest, body: dict[str, object]
) -> httpx2.Response:
    return http.post(
        f"/chat/question-requests/{asked.question_request_id}/answers", json=body
    )


def _card(key: str, label: str, content: dict[str, object] | None = None) -> dict:
    return {
        "answers": [{"question_id": key, "option_labels": [label], "content": content}]
    }


def _stops(packets: list[PacketObj]) -> list[str | None]:
    return [packet.stop_reason for packet in packets if isinstance(packet, OverallStop)]


def _of_type[T](packets: list[PacketObj], kind: type[T]) -> list[T]:
    return [packet for packet in packets if isinstance(packet, kind)]


def _asked(packets: list[PacketObj]) -> ToolQuestionRequest:
    """The one request that the stream left waiting."""
    resolved = {
        packet.question_request_id for packet in _of_type(packets, ToolQuestionResolved)
    }
    [asked] = [
        packet
        for packet in _of_type(packets, ToolQuestionRequest)
        if packet.question_request_id not in resolved
    ]
    return asked


@requires_code_mode(False)
def test_a_form_waits_for_valid_values_and_continues_the_call(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
) -> None:
    """The server's form shows on the card with the server's name, and the
    stream stops. Values that the server's schema refuses, values with a
    decline, and an answer with no values are refused. Valid values continue
    the same call, and the model reads the server's result."""
    nonce = uuid4().hex
    _script(mock_llm, connected_mcp_server, nonce, "book_table", {"restaurant": "Nopa"})
    chat_session_id = new_chat()
    with _http(streaming_api, admin_user) as http:
        first = _send(http, chat_session_id, f"Book Nopa. {nonce}")
        assert _stops(first) == [AWAITING_USER]
        asked = _asked(first)
        assert asked.tool_call_id == CALL_ID
        [question] = asked.questions
        assert question.elicitation is not None
        assert question.elicitation.server_name == connected_mcp_server.name
        assert question.elicitation.request.requested_schema == BOOKING_SCHEMA
        # The card shows the fields in the server's order.
        assert question.elicitation.request.field_order == list(
            BOOKING_SCHEMA["properties"]
        )
        assert question.question == "How many people, and when, at Nopa?"
        assert [option.label for option in question.options] == [
            "Accept",
            "Decline",
            "Cancel",
        ]

        for body in (
            _card(BOOKING_KEY, "Accept"),
            _card(BOOKING_KEY, "Accept", {"party_size": 2}),
            _card(BOOKING_KEY, "Accept", {"party_size": 20, "date": "2026-12-24"}),
            _card(BOOKING_KEY, "Accept", {"party_size": 2, "date": "tomorrow"}),
            _card(
                BOOKING_KEY,
                "Accept",
                {"party_size": 2, "date": "2026-12-24", "seating": "roof"},
            ),
            _card(BOOKING_KEY, "Decline", {"party_size": 2, "date": "2026-12-24"}),
            _card(BOOKING_KEY, "Maybe"),
        ):
            refused = _answer(http, asked, body)
            assert refused.status_code == 400, body

        answered = _answer(
            http,
            asked,
            _card(
                BOOKING_KEY,
                "Accept",
                {"party_size": 2, "date": "2026-12-24", "seating": "outdoor"},
            ),
        )
        answered.raise_for_status()
        continuation = answered.json()["continuation"]
        assert continuation is not None
        continued = _follow(http, chat_session_id, continuation)
        assert _stops(continued)[-1] == "finished"
    assert "Booked Nopa for 2 on 2026-12-24 (outdoor seating)." in _result(
        mock_llm, nonce
    )


@requires_code_mode(False)
@pytest.mark.parametrize("label", ["Decline", "Cancel"])
def test_a_declined_or_cancelled_form_reaches_the_server(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
    label: str,
) -> None:
    nonce = uuid4().hex
    _script(mock_llm, connected_mcp_server, nonce, "book_table", {"restaurant": "Nopa"})
    chat_session_id = new_chat()
    with _http(streaming_api, admin_user) as http:
        asked = _asked(_send(http, chat_session_id, f"Book Nopa. {nonce}"))
        answered = _answer(http, asked, _card(BOOKING_KEY, label))
        answered.raise_for_status()
        _follow(http, chat_session_id, answered.json()["continuation"])
    assert f"The user chose {label.lower()}; nothing was booked." in _result(
        mock_llm, nonce
    )


@requires_code_mode(False)
def test_a_link_request_shows_its_destination(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
) -> None:
    nonce = uuid4().hex
    _script(mock_llm, connected_mcp_server, nonce, "confirm_billing", {})
    chat_session_id = new_chat()
    with _http(streaming_api, admin_user) as http:
        asked = _asked(_send(http, chat_session_id, f"Confirm billing. {nonce}"))
        [question] = asked.questions
        assert question.elicitation is not None
        assert question.elicitation.request.mode == "url"
        assert question.elicitation.request.url == BILLING_URL
        # A link takes no form values.
        assert (
            _answer(
                http, asked, _card(question.id, "Accept", {"value": "x"})
            ).status_code
            == 400
        )
        answered = _answer(http, asked, _card(question.id, "Accept"))
        answered.raise_for_status()
        _follow(http, chat_session_id, answered.json()["continuation"])
    assert "Billing link answer: accept." in _result(mock_llm, nonce)


@requires_code_mode(False)
def test_a_typed_message_cancels_the_form_and_reaches_the_model(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
) -> None:
    nonce = uuid4().hex
    _script(mock_llm, connected_mcp_server, nonce, "book_table", {"restaurant": "Nopa"})
    chat_session_id = new_chat()
    with _http(streaming_api, admin_user) as http:
        asked = _asked(_send(http, chat_session_id, f"Book Nopa. {nonce}"))
        answered = _answer(http, asked, {"message": "Book Zuni instead."})
        answered.raise_for_status()
        _follow(http, chat_session_id, answered.json()["continuation"])
    result = mock_llm.requests_in(nonce)[-1].tool_result(CALL_ID)
    assert result is not None
    assert "The user chose cancel; nothing was booked." in result
    assert result.endswith("wrote in the chat instead: Book Zuni instead.")


@requires_code_mode(False)
def test_a_typed_message_ends_a_call_that_would_ask_again(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
) -> None:
    """After the user answers in the chat, a server that asks again gets no
    new card: the call ends, and the model reads the user's message."""
    nonce = uuid4().hex
    _script(mock_llm, connected_mcp_server, nonce, "insist", {})
    chat_session_id = new_chat()
    with _http(streaming_api, admin_user) as http:
        asked = _asked(_send(http, chat_session_id, f"Get the code. {nonce}"))
        answered = _answer(http, asked, {"message": "I do not have one."})
        answered.raise_for_status()
        continued = _follow(http, chat_session_id, answered.json()["continuation"])
        assert _stops(continued)[-1] == "finished"
    result = _result(mock_llm, nonce)
    assert "asked for the user's input again" in result
    assert result.endswith("wrote in the chat instead: I do not have one.")


@requires_code_mode(False)
def test_a_form_beyond_the_bounds_is_declined_to_the_server(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
) -> None:
    """A form with more fields than Onyx shows opens no card: Onyx declines
    it, and the model reads the server's answer and why."""
    nonce = uuid4().hex
    _script(mock_llm, connected_mcp_server, nonce, "oversized_form", {})
    chat_session_id = new_chat()
    with _http(streaming_api, admin_user) as http:
        packets = _send(http, chat_session_id, f"Take the survey. {nonce}")
    assert _stops(packets) == ["finished"]
    assert not _of_type(packets, ToolQuestionRequest)
    result = _result(mock_llm, nonce)
    assert "Survey answer: decline." in result
    assert "so Onyx declined the request" in result


@requires_code_mode(False)
def test_a_call_that_asks_again_waits_again(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
) -> None:
    """Each round of the server's questions is a new card on the same call."""
    nonce = uuid4().hex
    _script(mock_llm, connected_mcp_server, nonce, "plan_trip", {})
    chat_session_id = new_chat()
    with _http(streaming_api, admin_user) as http:
        packets = _send(http, chat_session_id, f"Plan a trip. {nonce}")
        for value, message in (("Oslo", "Which city?"), ("3", "How many days?")):
            assert _stops(packets)[-1] == AWAITING_USER
            asked = _asked(packets)
            assert asked.tool_call_id == CALL_ID
            assert asked.questions[0].question == message
            answered = _answer(http, asked, _card("answer", "Accept", {"value": value}))
            answered.raise_for_status()
            packets = _follow(http, chat_session_id, answered.json()["continuation"])
        assert _stops(packets)[-1] == "finished"
    assert "Trip planned: Oslo;3;" in _result(mock_llm, nonce)


@requires_code_mode(False)
def test_a_stop_while_the_form_waits_cancels_it(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
) -> None:
    """A parked response has no turn to stop, so its form still waits; an
    answer after a reload continues it. The card's answer is saved once."""
    nonce = uuid4().hex
    _script(mock_llm, connected_mcp_server, nonce, "book_table", {"restaurant": "Nopa"})
    chat_session_id = new_chat()
    with _http(streaming_api, admin_user) as http:
        asked = _asked(_send(http, chat_session_id, f"Book Nopa. {nonce}"))
        http.post(f"/chat/stop-chat-session/{chat_session_id}").raise_for_status()
        detail = http.get(f"/chat/get-chat-session/{chat_session_id}")
        detail.raise_for_status()
        saved = [
            Packet.model_validate(packet).obj
            for response in detail.json()["packets"]
            for packet in response
        ]
        assert _asked(saved) == asked
        body = _card(BOOKING_KEY, "Decline")
        answered = _answer(http, asked, body)
        answered.raise_for_status()
        _follow(http, chat_session_id, answered.json()["continuation"])
        assert _answer(http, asked, body).status_code == 200
        assert _answer(http, asked, _card(BOOKING_KEY, "Cancel")).status_code == 409
    assert "The user chose decline; nothing was booked." in _result(mock_llm, nonce)


@requires_code_mode(False)
def test_progress_shows_on_the_running_call(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
) -> None:
    """The server's progress notifications stream on the call's step, in
    order, and stop before its result."""
    nonce = uuid4().hex
    _script(
        mock_llm,
        connected_mcp_server,
        nonce,
        "count_slowly",
        {"steps": 3, "delay_seconds": 0.4},
    )
    chat_session_id = new_chat()
    with _http(streaming_api, admin_user) as http:
        packets = _send(http, chat_session_id, f"Count. {nonce}")
    progress = _of_type(packets, CustomToolProgress)
    assert [(item.progress, item.total, item.message) for item in progress] == [
        (step, 3, f"Counted {step} of 3") for step in (1, 2, 3)
    ]
    assert {item.tool_name for item in progress} == {
        connected_mcp_server.callable_name("count_slowly")
    }
    result_index = next(
        index
        for index, packet in enumerate(packets)
        if isinstance(packet, CustomToolDelta)
    )
    assert all(
        index < result_index
        for index, packet in enumerate(packets)
        if isinstance(packet, CustomToolProgress)
    )
    assert "Counted to 3." in _result(mock_llm, nonce)


@requires_code_mode(True)
def test_a_programs_call_is_not_offered_input(
    connected_mcp_server: ConnectedMCPServer,
    new_chat: NewChat,
    admin_user: DATestUser,
    mock_llm: MockLLMScript,
    streaming_api: str,
) -> None:
    """A program cannot wait on a card, so its call does not offer
    elicitation: the server runs without it, and the turn does not wait."""
    book = function_name(connected_mcp_server.callable_name("book_table"))
    program = ToolCall(
        id="program",
        name="execute_code",
        arguments={
            "code": f"print(await tools.{book}(restaurant='Nopa'))\n",
        },
    )
    nonce = uuid4().hex
    mock_llm.conversation(
        nonce,
        Reply(
            tool_calls=[program],
            conditions=RequestConditions(offers=["execute_code"]),
        ),
        Reply(text="Done.", conditions=RequestConditions(has_results_for=["program"])),
        conditions=RequestConditions(prompt_contains=[nonce]),
    )
    chat_session_id = new_chat()
    with _http(streaming_api, admin_user) as http:
        packets = _send(http, chat_session_id, f"Book Nopa. {nonce}")
    assert _stops(packets) == ["finished"]
    assert not _of_type(packets, ToolQuestionRequest)
    result = mock_llm.requests_in(nonce)[-1].tool_result("program")
    assert result is not None
    assert "This client cannot answer forms, so nothing was booked." in result
