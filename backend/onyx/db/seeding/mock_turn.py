"""Run a single tool-free agent step in the caller's demo transaction."""

from uuid import UUID

from sqlalchemy.orm import Session

from onyx.agents.runtime import Agent
from onyx.chat.emitter import Emitter
from onyx.chat.models import AnswerStreamPart
from onyx.chat.presentation import ResponsePresenter, project_response
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db.chat import (
    create_chat_session__no_commit,
    create_new_chat_message,
    load_message_branch,
    lock_live_chat_session,
)
from onyx.db.chat_response import save_response_content
from onyx.db.models import ChatMessage, User
from onyx.db.seeding import chat_history_seeding
from onyx.db.seeding.mock_ids import is_mock_chat_id, new_mock_chat_id
from onyx.db.seeding.mock_llm import DemoLLM
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import UserMessage
from onyx.server.query_and_chat.models import MessageResponseIDInfo, SendMessageRequest
from onyx.tracing.flows import LLMFlow


def _turn(
    db: Session, parent: ChatMessage, prompt: str, answer: str | None = None
) -> tuple[str, list[AnswerStreamPart]]:
    chat_id = parent.chat_session_id
    if len(prompt) > 4096 or not prompt.strip():
        raise ValueError("Invalid demo prompt length.")
    llm = DemoLLM(answer)
    # The mock consumes no model tokens. Loading a tokenizer could download weights.
    question = parent
    if parent.message_type != MessageType.USER:
        question = create_new_chat_message(
            chat_id,
            parent,
            prompt,
            0,
            MessageType.USER,
            db,
            commit=False,
        )
    response = create_new_chat_message(
        chat_id, question, "", 0, MessageType.ASSISTANT, db, commit=False
    )
    response.model_display_name = llm.config.model_name
    parts: list[AnswerStreamPart] = [
        MessageResponseIDInfo(
            user_message_id=question.id,
            reserved_assistant_message_id=response.id,
            mentions=[],
        )
    ]
    presenter = ResponsePresenter(Emitter(parts.append))
    agent = Agent(
        llm,
        agent_id=str(chat_id),
        generation_context=GenerationContext(
            flow=LLMFlow.CHAT_RESPONSE, total_timeout_s=5
        ),
    )
    run = agent.start(
        messages=[UserMessage(content=question.message)],
        max_steps=1,
        background=False,
        on_event=presenter.consume,
    )
    run.result(timeout=5)
    if not run.wait_for_idle(timeout=5) or run.delivery_failed:
        raise RuntimeError("Local model stream did not finish")
    # Standalone runs get a UUID. Stored root runs use their assistant row's ID.
    snapshot = run.snapshot().model_copy(update={"run_id": str(response.id)})
    projected = project_response(snapshot, tool_ids={})
    if projected.error or not projected.answer or not projected.response:
        raise RuntimeError("Local model produced no answer")
    response.message = projected.answer
    save_response_content(
        response,
        projected.response,
        db_session=db,
        persist_content=True,
        presentation=projected.presentation,
    )
    return response.message, parts


def run_mock_turn(
    db: Session, user: User, *, title: str, prompt: str, answer: str
) -> tuple[UUID, str]:
    if not chat_history_seeding.LOCAL_SEEDING:
        raise ValueError("Demo responses require a local development database.")
    chat = create_chat_session__no_commit(
        db, title, user.id, DEFAULT_PERSONA_ID, session_id=new_mock_chat_id()
    )
    root = ChatMessage(
        chat_session_id=chat.id,
        message="",
        token_count=0,
        message_type=MessageType.SYSTEM,
    )
    db.add(root)
    db.flush()
    text, _ = _turn(db, root, prompt, answer)
    return chat.id, text


def mock_followup(
    db: Session, user: User, request: SendMessageRequest
) -> list[AnswerStreamPart]:
    session_id = request.chat_session_id
    if (
        not chat_history_seeding.LOCAL_SEEDING
        or session_id is None
        or not is_mock_chat_id(session_id)
    ):
        raise OnyxError(OnyxErrorCode.SESSION_NOT_FOUND, "Local demo chat unavailable.")
    chat = lock_live_chat_session(db, session_id, owner_id=user.id)
    if (
        chat.incognito_record_mode is not None
        or request.file_descriptors
        or request.mentions
        or request.deep_research
        or request.llm_overrides
    ):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Demo chats support short text messages only."
        )
    try:
        _, parent = load_message_branch(chat.id, request.parent_message_id, db)
    except ValueError as exc:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Invalid demo chat branch."
        ) from exc
    prompt = (
        parent.message if parent.message_type == MessageType.USER else request.message
    )
    if not prompt.strip() or len(prompt) > 4096:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Demo chats support short text messages only."
        )
    _, parts = _turn(db, parent, prompt)
    return parts
