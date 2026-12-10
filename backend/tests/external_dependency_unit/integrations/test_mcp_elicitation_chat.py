"""MCP form elicitation in chat: a 2026-07-28 tool of the mock vendor
returns a form, the chat shows it as a question card and parks, and the
answer continues the call on the resumed response, which sends the same
call again with the answer and the server's request state."""

from collections.abc import Generator
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import Request
from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.chat.chat_utils import create_chat_session_from_request
from onyx.chat.execution import chat_turn_work
from onyx.chat.process_message import handle_stream_message_objects
from onyx.db.chat import delete_messages_and_files_from_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import IntegrationActionPolicyValue, QuestionOutcome
from onyx.db.models import Persona, QuestionRequest, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import ApprovalMode
from onyx.llm.model_response import Delta
from onyx.server.query_and_chat.chat_backend import answer_questions
from onyx.server.query_and_chat.models import (
    ChatQuestionAnswersRequest,
    ChatSessionCreationRequest,
    SendMessageRequest,
)
from onyx.server.query_and_chat.streaming_models import Packet, ToolQuestionRequest
from onyx.tools.tool_implementations.code_mode.shapes import OPENAI_CODE_MODE
from onyx.tools.tool_implementations.question.models import ToolQuestionAnswer
from onyx.tools.tool_name import normalize_external_tool_name
from tests.external_dependency_unit.code_mode_helpers import (
    ChatLLM,
    code_step,
    last_tool_text,
    tool_step,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    link_persona,
    make_mcp_integration,
    set_policy,
)
from tests.external_dependency_unit.integrations.test_integration_catalog import (
    _loopback_allowed,  # noqa: F401
)

SERVER = "confirmer"
TOOL = "send_message"
_NO_HEADERS = Request({"type": "http", "headers": []})
INPUT_SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "properties": {
        "to": {"type": "string"},
        "body": {"type": "string"},
        "forms": {"type": "integer"},
    },
    "required": ["to", "body"],
}


class ConfirmChat:
    """A user's chat with an agent that has the mock vendor's confirming
    tool, with the policy Allow."""

    def __init__(self, user: User, persona: Persona, integration_id: int) -> None:
        self.user = user
        self.persona = persona
        self.integration_id = integration_id
        self.chat_session_id: UUID | None = None

    def start(
        self,
        db_session: Session,
        monkeypatch: pytest.MonkeyPatch,
        *,
        code_mode: bool,
        forms: int = 1,
        approval_mode: ApprovalMode = ApprovalMode.INTERACTIVE,
    ) -> tuple[ChatLLM, list[Packet]]:
        """Send a message whose call of the tool gets `forms` forms; the
        model answers "Sent." once it has the call's result."""
        chat = create_chat_session_from_request(
            chat_session_request=ChatSessionCreationRequest(persona_id=self.persona.id),
            user=self.user,
            db_session=db_session,
        )
        self.chat_session_id = chat.id
        arguments: dict[str, object] = {
            "to": "ann@example.com",
            "body": "Hi",
            "forms": forms,
        }
        first = (
            code_step(
                OPENAI_CODE_MODE,
                "send",
                f"print(await tools.mcp__{self.integration_id}__{SERVER}__{TOOL}("
                "to='ann@example.com', body='Hi', "
                f"forms={forms}))",
            )
            if code_mode
            else tool_step(
                normalize_external_tool_name(
                    f"mcp__{self.integration_id}__{SERVER}__{TOOL}"
                ),
                "send",
                arguments,
            )
        )
        llm = ChatLLM([first, Delta(content="Sent.")])
        # The test's tool schema is not the server's own. The chat's background
        # refresh would replace it, and a resumed call runs only with the
        # schema that it was made with.
        monkeypatch.setattr(
            "onyx.integrations.chat_tools.refresh_mcp_actions_in_background",
            lambda _integration_id: None,
        )
        monkeypatch.setattr(
            "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: llm
        )
        packets = [
            part
            for part in handle_stream_message_objects(
                new_msg_req=SendMessageRequest(
                    message="Email Ann", chat_session_id=chat.id, stream=True
                ),
                user=self.user,
                approval_mode=approval_mode,
            )
            if isinstance(part, Packet)
        ]
        return llm, packets

    def rows(self) -> list[QuestionRequest]:
        with get_session_with_current_tenant() as session:
            return list(
                session.scalars(
                    select(QuestionRequest)
                    .where(QuestionRequest.chat_session_id == self.chat_session_id)
                    .order_by(QuestionRequest.created_at)
                )
            )

    def answer(self, row_id: UUID, body: ChatQuestionAnswersRequest) -> None:
        """Answer through the route, and wait for the continuation it starts."""
        with get_session_with_current_tenant() as session:
            answer_questions(
                question_request_id=row_id,
                body=body,
                request=_NO_HEADERS,
                user=self.user,
                db_session=session,
            )
        assert chat_turn_work.wait_idle(timeout=60)


def _choice(label: str, note: str | None = None) -> ChatQuestionAnswersRequest:
    return ChatQuestionAnswersRequest(
        answers=[
            ToolQuestionAnswer(
                question_id="approval_choice", option_labels=[label], user_note=note
            )
        ]
    )


def _rounds(vendor: str) -> list[dict[str, Any]]:
    return httpx.get(f"{vendor}/test/status").json()["confirm_rounds"]


@pytest.fixture
def confirm(
    db_session: Session,
    make_test_user: MakeTestUser,
    vendor: str,
) -> Generator[ConfirmChat, None, None]:
    httpx.post(f"{vendor}/test/reset")
    user = make_test_user("mcp_elicitation")
    integration, _ = make_mcp_integration(
        db_session,
        server_url=f"{vendor}/confirm/mcp",
        name=SERVER,
        tools=(TOOL,),
        input_schema=INPUT_SCHEMA,
    )
    give_access(db_session, [integration])
    persona = Persona(
        name=f"Elicitation {integration.id}",
        description="An agent with a tool that confirms",
        system_prompt="",
        task_prompt="",
        tools=[],
        document_sets=[],
        user_id=user.id,
        groups=[],
        is_listed=True,
        is_public=True,
        display_priority=None,
        starter_messages=None,
        deleted=False,
    )
    db_session.add(persona)
    db_session.flush()
    link_persona(db_session, persona.id, integration.id)
    # The server confirms, so Onyx does not ask too.
    set_policy(db_session, integration.id, TOOL, IntegrationActionPolicyValue.ALLOW)
    db_session.refresh(persona)
    chat = ConfirmChat(user, persona, integration.id)
    try:
        yield chat
    finally:
        assert chat_turn_work.wait_idle(timeout=30)
        if chat.chat_session_id is not None:
            db_session.rollback()
            delete_messages_and_files_from_chat_session(
                chat.chat_session_id, db_session
            )
            db_session.commit()


def test_an_accepted_form_runs_the_action_once_on_the_resumed_response(
    confirm: ConfirmChat,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    vendor: str,
    code_mode: bool,
) -> None:
    llm, packets = confirm.start(db_session, monkeypatch, code_mode=code_mode)
    [row] = confirm.rows()
    assert row.outcome is None and row.elicitation is not None
    assert row.elicitation["round"] == 1
    [card] = [p.obj for p in packets if isinstance(p.obj, ToolQuestionRequest)]
    assert card.question_request_id == str(row.id)
    assert card.elicitation is not None
    assert card.elicitation.server_name == SERVER
    assert card.elicitation.message.startswith("**Send a message**")
    [question] = card.questions
    assert [option.label for option in question.options] == ["Allow once", "Deny"]
    # Nothing that only the server reads reaches the card.
    assert "request_state" not in card.model_dump_json()

    confirm.answer(row.id, _choice("Allow once"))

    first, retry = _rounds(vendor)
    assert first["elicitation"] == {"form": {}}
    assert retry["arguments"] == first["arguments"]
    assert retry["response"]["action"] == "accept"
    assert retry["response"]["content"] == {"approval_choice": "ALLOW_ONCE"}
    assert retry["ran"] and not first["ran"]
    assert "ann@example.com" in last_tool_text(llm, "send")
    [answered] = confirm.rows()
    assert answered.outcome == QuestionOutcome.ANSWERED


def test_a_declined_form_gives_the_servers_denial(
    confirm: ConfirmChat,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    vendor: str,
    code_mode: bool,
) -> None:
    llm, _ = confirm.start(db_session, monkeypatch, code_mode=code_mode)
    [row] = confirm.rows()

    confirm.answer(row.id, ChatQuestionAnswersRequest(decline=True))

    _, retry = _rounds(vendor)
    assert retry["response"]["action"] == "decline" and not retry["ran"]
    assert "UserDeniedAction" in last_tool_text(llm, "send")
    assert confirm.rows()[0].outcome == QuestionOutcome.DECLINED


def test_a_typed_message_sends_nothing_to_the_server(
    confirm: ConfirmChat,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    vendor: str,
    code_mode: bool,
) -> None:
    llm, _ = confirm.start(db_session, monkeypatch, code_mode=code_mode)
    [row] = confirm.rows()

    confirm.answer(row.id, ChatQuestionAnswersRequest(message="Write to Bob instead"))

    assert len(_rounds(vendor)) == 1
    text = last_tool_text(llm, "send")
    assert "did not run" in text and "Write to Bob instead" in text


def test_each_new_form_opens_a_row_and_a_fourth_form_fails_the_call(
    confirm: ConfirmChat,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    vendor: str,
    code_mode: bool,
) -> None:
    llm, _ = confirm.start(db_session, monkeypatch, code_mode=code_mode, forms=4)
    for form_round in (1, 2, 3):
        rows = confirm.rows()
        assert len(rows) == form_round
        assert rows[-1].elicitation is not None
        assert rows[-1].elicitation["round"] == form_round
        confirm.answer(rows[-1].id, _choice("Allow once"))

    assert len(confirm.rows()) == 3
    assert [entry["round"] for entry in _rounds(vendor)] == [0, 1, 2, 3]
    assert not any(entry["ran"] for entry in _rounds(vendor))
    assert "more than 3 times" in last_tool_text(llm, "send")


def test_answers_that_the_form_refuses_are_refused(
    confirm: ConfirmChat,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    vendor: str,
) -> None:
    confirm.start(db_session, monkeypatch, code_mode=False)
    [row] = confirm.rows()
    for body in (_choice("Allow forever"), _choice("Allow once", "and Bob")):
        with pytest.raises(OnyxError) as refused:
            confirm.answer(row.id, body)
        assert refused.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert confirm.rows()[0].outcome is None
    assert len(_rounds(vendor)) == 1


@pytest.mark.parametrize(
    "approval_mode",
    [ApprovalMode.NO_APPROVER, ApprovalMode.RUN_WITHOUT_ASKING],
    ids=["no_approver", "evals"],
)
def test_a_run_that_cannot_ask_fails_the_call_and_sends_nothing_back(
    confirm: ConfirmChat,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    vendor: str,
    approval_mode: ApprovalMode,
) -> None:
    llm, _ = confirm.start(
        db_session, monkeypatch, code_mode=False, approval_mode=approval_mode
    )

    assert confirm.rows() == []
    assert len(_rounds(vendor)) == 1
    assert "no one can answer in this run" in last_tool_text(llm, "send")
