"""Saved tools survive replay and the preparation of the next request."""

from uuid import uuid4

from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.agents.models import (
    ExecutionStatus,
    RunStatus,
    StepRecord,
    ToolExecutionRecord,
)
from onyx.chat.chat_utils import capture_chat_history, convert_chat_history
from onyx.chat.models import ResponseRecord
from onyx.chat.prompt_utils import prepare_prompt
from onyx.configs.constants import MessageType
from onyx.db.chat_response import (
    save_response_content,
)
from onyx.db.models import ChatMessage, ChatSession
from onyx.llm.models import (
    AssistantMessage,
    Message,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)


def _steps(
    run_id: str,
    messages: list[Message],
    status: ExecutionStatus = ExecutionStatus.COMPLETE,
) -> list[StepRecord]:
    steps: list[StepRecord] = []
    for message in messages:
        if isinstance(message, AssistantMessage):
            message.id = message.id or f"{run_id}:{len(steps)}"
            steps.append(StepRecord(message=message, generation_status=status))
        else:
            assert isinstance(message, ToolResultMessage)
            steps[-1].tools[message.tool_call_id] = ToolExecutionRecord(
                status=ExecutionStatus.ERROR
                if message.is_error
                else ExecutionStatus.COMPLETE,
                result=message,
            )
    return steps


def test_saved_tools_survive_replay_and_request_preparation(
    db_session: Session,
) -> None:
    session = ChatSession(id=uuid4(), description="History context")
    db_session.add(session)
    db_session.flush()
    question = ChatMessage(
        chat_session_id=session.id,
        message="Find evidence",
        token_count=2,
        message_type=MessageType.USER,
    )
    db_session.add(question)
    db_session.flush()
    response = ChatMessage(
        chat_session_id=session.id,
        parent_message_id=question.id,
        message="Answer",
        token_count=1,
        message_type=MessageType.ASSISTANT,
    )
    db_session.add(response)
    db_session.flush()
    image_content = '[{"file_id":"image","revised_prompt":"Evidence chart"}]'
    stored_response_id = str(response.id)
    transcript = ResponseRecord(
        run_id=stored_response_id,
        agent_id=str(session.id),
        status=RunStatus.COMPLETE,
        input_messages=[UserMessage(content=question.message)],
        steps=_steps(
            stored_response_id,
            [
                AssistantMessage(
                    content=[
                        ToolCall(id="search", name="web_search", arguments={}),
                        ToolCall(id="image", name="generate_image", arguments={}),
                    ]
                ),
                ToolResultMessage(
                    tool_call_id="search",
                    tool_name="web_search",
                    content="Stored evidence",
                ),
                ToolResultMessage(
                    tool_call_id="image",
                    tool_name="generate_image",
                    content=image_content,
                ),
                AssistantMessage(content=[TextContent(text="Answer")]),
            ],
        ),
        answer_step_index=1,
    )
    session_id, question_id, response_id = session.id, question.id, response.id
    try:
        save_response_content(
            response, transcript, db_session=db_session, persist_content=True
        )
        db_session.commit()
        db_session.expunge_all()
        saved_question = db_session.get(ChatMessage, question_id)
        saved_response = db_session.get(ChatMessage, response_id)
        assert saved_question is not None and saved_response is not None
        history = convert_chat_history(
            capture_chat_history([saved_question, saved_response], {}, len),
            files=[],
            vm_paths={},
        ).messages
        original_messages = [message.model_dump() for message in history]
        history.append(UserMessage(content="Next question"))
        request = prepare_prompt(
            history,
            system_prompt=None,
            custom_agent_prompt=None,
            reminder_message=None,
            context_files=None,
            token_counter=len,
            search_passage_cache={},
        )
        assert [m.text for m in request if isinstance(m, ToolResultMessage)] == [
            "Stored evidence",
            image_content,
        ]
        assert [m.text for m in history if isinstance(m, ToolResultMessage)] == [
            "Stored evidence",
            image_content,
        ]
        assert [message.model_dump() for message in history[:-1]] == original_messages
    finally:
        db_session.rollback()
        db_session.execute(delete(ChatSession).where(ChatSession.id == session_id))
        db_session.commit()
