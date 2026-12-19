"""A chat history loaded from the database replays the chat context of its
earlier turns (chat/context_snapshot.py) as it was sent, so a warm turn's
prompt starts with the earlier turn's last request: for the root agent's
history and for an agent's history that a later message restores."""

import json
from collections.abc import Generator
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.agents.models import AgentState
from onyx.agents.tools import ToolInvocation, ToolOutcome
from onyx.chat.agent import ChatFeature
from onyx.chat.chat_utils import capture_chat_history, convert_chat_history
from onyx.chat.models import MemorySection, read_message_rendering
from onyx.chat.presentation import project_response
from onyx.configs.constants import MessageType
from onyx.context.models import UserInfo, UserMemoryContext
from onyx.db.chat import delete_messages_and_files_from_chat_session
from onyx.db.chat_response import save_chat_turn
from onyx.db.chat_subagents import load_agent_history, load_chat_branch
from onyx.db.models import ChatMessage, ChatSession
from onyx.file_store.models import ExtractedContextFiles
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_response import (
    ChatCompletionDeltaToolCall,
    Delta,
    ResponseFunctionCall,
)
from onyx.llm.models import Message, ToolResult, UserMessage
from onyx.prompts.constants import SYSTEM_REMINDER_TAG_OPEN
from onyx.tools.constants import EXECUTE_CODE_TOOL_NAME
from onyx.tools.interface import Tool
from onyx.tools.models import ToolContext
from tests.unit.onyx.agents.fakes import EchoTool, ScriptedLLM, run_agent
from tests.unit.onyx.tools.code_mode.fakes import FakeMCPTool, FakeTool


def _hello(_invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
    return ToolResult(content=json.dumps({"tool_result": {"greeting": "hi"}}))


def _mcp(server: str, integration_id: int) -> FakeMCPTool:
    return FakeMCPTool(
        "hello",
        _hello,
        {"type": "object", "properties": {}},
        server=server,
        server_description=f"The {server} desk.",
        integration_id=integration_id,
        action_id=integration_id,
    )


def _feature(
    llm: ScriptedLLM, tools: list[Tool], messages: list[Message], memory: str
) -> ChatFeature:
    return ChatFeature(
        messages=messages,
        tools=tools,
        code_mode=True,
        custom_agent_prompt=None,
        base_system_prompt="Base.",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=UserMemoryContext(
            user_info=UserInfo(name="Ada"), memory_index=memory
        ),
        llm=llm,
        reminders_enabled=False,
    )


def _program(call_id: str, code: str) -> Delta:
    return Delta(
        tool_calls=[
            ChatCompletionDeltaToolCall(
                index=0,
                id=call_id,
                function=ResponseFunctionCall(
                    name=EXECUTE_CODE_TOOL_NAME, arguments=json.dumps({"code": code})
                ),
            )
        ]
    )


def _prompt(request: dict[str, Any]) -> list[dict[str, Any]]:
    return [message.model_dump(mode="json") for message in request["prompt"]]


def _question(
    db_session: Session, chat: ChatSession, text: str, parent: ChatMessage | None
) -> tuple[ChatMessage, ChatMessage]:
    question = ChatMessage(
        chat_session_id=chat.id,
        parent_message_id=parent.id if parent else None,
        message=text,
        token_count=1,
        message_type=MessageType.USER,
    )
    db_session.add(question)
    db_session.flush()
    response = ChatMessage(
        chat_session_id=chat.id,
        parent_message_id=question.id,
        message="",
        token_count=0,
        message_type=MessageType.ASSISTANT,
    )
    db_session.add(response)
    db_session.flush()
    question.latest_child_message_id = response.id
    if parent is not None:
        parent.latest_child_message_id = question.id
    db_session.commit()
    return question, response


@pytest.fixture
def chat(db_session: Session) -> Generator[ChatSession, None, None]:
    session = ChatSession(id=uuid4(), description="deferred namespace replay")
    db_session.add(session)
    db_session.commit()
    try:
        yield session
    finally:
        db_session.rollback()
        delete_messages_and_files_from_chat_session(session.id, db_session)
        db_session.execute(delete(ChatSession).where(ChatSession.id == session.id))
        db_session.commit()


@pytest.mark.parametrize("family", [ToolFamily.OPENAI, ToolFamily.CLAUDE])
@pytest.mark.parametrize("change_between_turns", [False, True])
@pytest.mark.parametrize("loader", ["chat", "agent"])
def test_a_loaded_history_replays_context_changes_byte_for_byte(
    db_session: Session,
    chat: ChatSession,
    family: ToolFamily,
    change_between_turns: bool,
    loader: str,
) -> None:
    """The first turn connects an integration during the run; the second
    turn, built from the saved history, may also have another integration
    and a new MEMORY.md."""
    first_question, first_response = _question(db_session, chat, "Connect", None)
    llm = ScriptedLLM(
        [
            _program("call-0", "await tools.connect(value='acme')"),
            _program("call-1", "print(1)"),
            Delta(content="Connected."),
        ],
        family=family,
    )
    feature: ChatFeature

    def connect(_invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
        assert feature.add_deferred_tools([_mcp("acme", 1)])
        return ToolResult(content="{}")

    feature = _feature(llm, [EchoTool(), FakeTool("connect", connect)], [], "- Tea.")
    runs: list[Any] = []
    run_agent(
        feature.agent(AgentState(), agent_id=str(chat.id)),
        messages=[
            UserMessage(id=f"chat:{first_question.id}", content=first_question.message)
        ],
        max_steps=4,
        runs=runs,
    )
    snapshot = runs[0].snapshot()
    snapshot.run_id = str(first_response.id)
    projected = project_response(snapshot, tool_ids={})
    save_chat_turn(
        message_text=projected.answer or "",
        reasoning_tokens=None,
        tool_calls=projected.tool_calls,
        citation_to_doc=projected.citation_to_doc,
        all_search_docs=projected.all_search_docs,
        db_session=db_session,
        assistant_message=first_response,
        response_record=projected.response,
        presentation=projected.presentation,
    )
    db_session.expire_all()
    first_question = db_session.get_one(ChatMessage, first_question.id)
    first_response = db_session.get_one(ChatMessage, first_response.id)
    # The response saves the baseline of its first step with every section,
    # then only the changed namespaces, and nothing for the unchanged last
    # step.
    saved = [
        read_message_rendering(item.rendering or {}).context
        for item in sorted(first_response.response_items, key=lambda i: i.step_index)
    ]
    assert saved[0] is not None and saved[0].baseline
    assert saved[0].snapshot.memory == MemorySection(index="- Tea.")
    assert saved[1] is not None and saved[1].sections == ("namespaces",)
    assert saved[1].snapshot.memory is None
    assert saved[2] is None
    history = (
        convert_chat_history(
            chat_history=capture_chat_history(
                [first_question, first_response], {}, len
            ),
            files=[],
            vm_paths={},
        ).messages
        if loader == "chat"
        else load_agent_history(
            load_chat_branch(first_response.id), str(chat.id)
        ).messages
    )
    second_question, _ = _question(db_session, chat, "Again", first_response)

    next_llm = ScriptedLLM([Delta(content="Done.")], family=family)
    tools: list[Tool] = [EchoTool(), FakeTool("connect", _hello), _mcp("acme", 1)]
    if change_between_turns:
        tools.append(_mcp("globex", 2))
    run_agent(
        _feature(
            next_llm, tools, history, "- Coffee." if change_between_turns else "- Tea."
        ).agent(AgentState(messages=history)),
        messages=[
            UserMessage(
                id=f"chat:{second_question.id}", content=second_question.message
            )
        ],
        max_steps=2,
    )

    last = _prompt(llm.requests[-1])
    [request] = next_llm.requests
    replayed = _prompt(request)
    assert replayed[: len(last)] == last
    # The change during the first turn replays at its place.
    assert sum("mcp__acme" in str(m["content"]) for m in replayed) == 1
    globex = [m for m in replayed if "mcp__globex" in str(m["content"])]
    if change_between_turns:
        [change] = globex
        assert change == replayed[-1]
        assert change["role"] == "user"
        assert str(change["content"]).startswith(SYSTEM_REMINDER_TAG_OPEN)
        assert "MEMORY.md changed. It now reads:\n- Coffee." in change["content"]
    else:
        assert not globex
        assert len(replayed) == len(last) + 2
