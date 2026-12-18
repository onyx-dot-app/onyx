"""Run a single tool-free agent step in the caller's demo transaction."""

from uuid import UUID

from sqlalchemy.orm import Session

from onyx.agents.runtime import Agent
from onyx.chat.presentation import project_response
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db.chat import (
    create_chat_session__no_commit,
    create_new_chat_message,
)
from onyx.db.chat_response import save_response_content
from onyx.db.models import ChatMessage, User
from onyx.db.seeding.mock_ids import new_mock_chat_id
from onyx.db.seeding.mock_llm import DemoLLM
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import UserMessage
from onyx.tracing.flows import LLMFlow


def run_mock_turn(
    db: Session, user: User, *, title: str, prompt: str, answer: str
) -> tuple[UUID, str]:
    llm = DemoLLM(answer)
    if len(prompt) > 4096 or not prompt.strip():
        raise ValueError("Invalid demo prompt length.")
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
    # Seed the report and its workspace record atomically. Interactive turns
    # use the chat API, which commits its own response in another session.
    question = create_new_chat_message(
        chat.id, root, prompt, 0, MessageType.USER, db, commit=False
    )
    response = create_new_chat_message(
        chat.id, question, "", 0, MessageType.ASSISTANT, db, commit=False
    )
    response.model_display_name = llm.config.model_name
    agent = Agent(
        llm,
        agent_id=str(chat.id),
        generation_context=GenerationContext(
            flow=LLMFlow.CHAT_RESPONSE, total_timeout_s=5
        ),
    )
    run = agent.start(
        messages=[UserMessage(content=question.message)],
        max_steps=1,
        background=False,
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
    return chat.id, response.message
