"""Memory removals that a code mode program makes wait for the user's
approval, through real chat turns and the approval route, with a scripted
model: the card shows the exact entries, and the program continues after
the decision."""

import json
from collections.abc import Generator
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.agents.models import RunStatus
from onyx.chat.execution import chat_turn_work
from onyx.chat.process_message import handle_stream_message_objects
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import delete_messages_and_files_from_chat_session
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.memory import memory_version, write_memory_file
from onyx.db.models import ApprovalRequest, ChatMessage, ChatSession, User
from onyx.db.tools import get_builtin_tool
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import LLM
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    SystemMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
)
from onyx.prompts.memory_dreaming import REMEMBER_SYSTEM_PROMPT
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.query_and_chat.chat_backend import decide_approval
from onyx.server.query_and_chat.models import (
    ChatApprovalDecisionRequest,
    SendMessageRequest,
)
from onyx.server.query_and_chat.streaming_models import (
    AWAITING_USER,
    OverallStop,
    Packet,
)
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from onyx.tools.tool_implementations.memory.bio_tool import BioTool
from onyx.tools.tool_implementations.memory.memory_tool import (
    CLAUDE_MEMORY_TOOLS,
    MemoryTool,
)
from tests.external_dependency_unit.chat.test_approval_continuations import (
    _NO_HEADERS,
)
from tests.external_dependency_unit.chat.test_wait_agent import (
    ScriptedLLM,
    _wait_until,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.tools.conftest import memory_content

MEMORY = "- Prefers short answers\n- Lives in Berlin"
ANA = "- Ana leads design\n- Ana likes tea"


class ProgramScript:
    """The chat model runs one program, then answers with its result. The
    remember planner, which shares the model, answers with the plan of the
    first key of `plans` in its prompt, and keeps each answered key."""

    def __init__(
        self,
        family: ToolFamily,
        program: str,
        plans: dict[str, list[dict[str, JsonValue]]],
    ) -> None:
        self.family = family
        self.program = program
        self.plans = plans
        self.planned: list[str] = []

    def generate(
        self, request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        first = request.messages[0]
        if isinstance(first, SystemMessage) and first.text == REMEMBER_SYSTEM_PROMPT:
            prompt = request.messages[-1].text
            key = next(key for key in self.plans if key in prompt)
            self.planned.append(key)
            return AssistantMessage(
                content=[TextContent(text=json.dumps({"commands": self.plans[key]}))]
            )
        if request.messages and isinstance(request.messages[-1], ToolResultMessage):
            return AssistantMessage(
                content=[TextContent(text=f"done: {request.messages[-1].text}")]
            )
        return AssistantMessage(
            content=[
                ToolCall(
                    id="program",
                    name=CODE_MODE_SHAPES[self.family].run_name,
                    arguments={"code": self.program},
                )
            ]
        )


@pytest.fixture(autouse=True)
def code_mode_on() -> Generator[None, None, None]:
    with patch("onyx.chat.agent.CODE_MODE_ENABLED", True):
        yield


@pytest.fixture
def chat(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[tuple[User, ChatSession], None, None]:
    user = make_test_user("memory_program_approvals")
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    write_memory_file(user.id, "people/ana.md", ANA, None, db_session)
    session = ChatSession(
        id=uuid4(),
        user_id=user.id,
        persona_id=DEFAULT_PERSONA_ID,
        description="memory program approvals",
    )
    db_session.add(session)
    db_session.commit()
    chat_id = session.id
    try:
        yield user, session
    finally:
        try:
            assert chat_turn_work.wait_idle(timeout=30)
        finally:
            db_session.rollback()
            delete_messages_and_files_from_chat_session(chat_id, db_session)


def _start(
    monkeypatch: pytest.MonkeyPatch,
    user: User,
    session: ChatSession,
    script: ProgramScript,
) -> list[OverallStop]:
    """Send a message whose turn has only the family's memory functions."""

    def construct_tools(*, llm: LLM, **_kwargs: object) -> list[Tool]:
        with get_session_with_current_tenant() as db_session:
            tool_id = get_builtin_tool(db_session, MemoryTool).id
        if script.family is ToolFamily.CLAUDE:
            return [
                tool(tool_id, user.id, session.id, "ask", True, llm)
                for tool in CLAUDE_MEMORY_TOOLS
            ]
        return [BioTool(tool_id, user.id, session.id, "ask", True, llm)]

    monkeypatch.setattr("onyx.chat.execution.construct_tools", construct_tools)
    model = ScriptedLLM(script.generate, family=script.family)
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: model
    )
    return [
        packet.obj
        for packet in handle_stream_message_objects(
            new_msg_req=SendMessageRequest(
                message="Tidy my memory", chat_session_id=session.id
            ),
            user=user,
        )
        if isinstance(packet, Packet) and isinstance(packet.obj, OverallStop)
    ]


@pytest.mark.parametrize(
    "family, program, plan, card",
    [
        (
            ToolFamily.CLAUDE,
            "r = await tools.memory_delete(path='/people/ana.md', "
            f"if_version='{memory_version(ANA)}')\nprint(r)",
            [],
            {
                "delete file": "people/ana.md",
                "remove": ["Ana leads design", "Ana likes tea"],
            },
        ),
        (
            ToolFamily.CLAUDE,
            "r = await tools.memory_write(path='MEMORY.md', "
            f"content='- Prefers short answers', if_version='{memory_version(MEMORY)}')"
            "\nprint(r)",
            [],
            {"file": "MEMORY.md", "remove": ["Lives in Berlin"]},
        ),
        (
            ToolFamily.OPENAI,
            "r = await tools.bio(new_information='Forget everything about Ana')"
            "\nprint(r)",
            [{"command": "delete", "path": "people/ana.md"}],
            {
                "remember": "Forget everything about Ana",
                "remove": ["Ana leads design", "Ana likes tea"],
            },
        ),
    ],
    ids=["memory_delete", "shrinking_memory_write", "bio_removal"],
)
def test_a_removal_inside_a_program_waits_for_approval(
    monkeypatch: pytest.MonkeyPatch,
    chat: tuple[User, ChatSession],
    family: ToolFamily,
    program: str,
    plan: list[dict[str, JsonValue]],
    card: dict[str, JsonValue],
) -> None:
    user, session = chat
    script = ProgramScript(family, program, {"": plan})
    stops = _start(monkeypatch, user, session, script)
    assert [stop.stop_reason for stop in stops] == [AWAITING_USER]
    with get_session_with_current_tenant() as db_session:
        [request] = db_session.scalars(
            select(ApprovalRequest).where(ApprovalRequest.chat_session_id == session.id)
        ).all()
        assert request.arguments == card
        # Nothing changed while the program waits.
        assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY
        assert memory_content(user.id, "people/ana.md", db_session) == ANA
        decide_approval(
            approval_id=request.id,
            body=ChatApprovalDecisionRequest(decision=ApprovalChoice.APPROVE_ONCE),
            request=_NO_HEADERS,
            user=user,
            db_session=db_session,
        )
    response_id = request.chat_message_id

    def complete() -> bool:
        with get_session_with_current_tenant() as db_session:
            message = db_session.get_one(ChatMessage, response_id)
            return message.response_status == RunStatus.COMPLETE

    _wait_until(complete, "the program's response completes")
    with get_session_with_current_tenant() as db_session:
        if "delete file" in card or family is ToolFamily.OPENAI:
            assert memory_content(user.id, "people/ana.md", db_session) is None
        else:
            assert memory_content(user.id, "MEMORY.md", db_session) == (
                "- Prefers short answers"
            )
    # The approved bio call ran the plan its card showed, made once.
    assert len(script.planned) == (1 if family is ToolFamily.OPENAI else 0)


def test_gathered_bio_calls_run_one_at_a_time_in_program_order(
    monkeypatch: pytest.MonkeyPatch, chat: tuple[User, ChatSession]
) -> None:
    """The first call's removal waits for approval and keeps its turn: the
    second call plans and runs only after the first ran its approved plan,
    so it does not change the file under that plan."""
    user, session = chat
    script = ProgramScript(
        ToolFamily.OPENAI,
        "import asyncio\na, b = await asyncio.gather("
        "tools.bio(new_information='Forget where I live'), "
        "tools.bio(new_information='The user keeps bees'))\n"
        "print(a)\nprint(b)",
        {
            "Forget where I live": [
                {
                    "command": "str_replace",
                    "path": "MEMORY.md",
                    "old_str": "- Lives in Berlin",
                    "new_str": "",
                }
            ],
            "The user keeps bees": [
                {"command": "append", "path": "MEMORY.md", "content": "- Keeps bees"}
            ],
        },
    )
    stops = _start(monkeypatch, user, session, script)
    assert [stop.stop_reason for stop in stops] == [AWAITING_USER]
    # Only the first call planned; the second waits behind it.
    assert script.planned == ["Forget where I live"]
    with get_session_with_current_tenant() as db_session:
        [request] = db_session.scalars(
            select(ApprovalRequest).where(ApprovalRequest.chat_session_id == session.id)
        ).all()
        assert request.arguments == {
            "remember": "Forget where I live",
            "remove": ["Lives in Berlin"],
        }
        assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY
        decide_approval(
            approval_id=request.id,
            body=ChatApprovalDecisionRequest(decision=ApprovalChoice.APPROVE_ONCE),
            request=_NO_HEADERS,
            user=user,
            db_session=db_session,
        )
    response_id = request.chat_message_id

    def complete() -> bool:
        with get_session_with_current_tenant() as db_session:
            message = db_session.get_one(ChatMessage, response_id)
            return message.response_status == RunStatus.COMPLETE

    _wait_until(complete, "the program's response completes")
    assert script.planned == ["Forget where I live", "The user keeps bees"]
    with get_session_with_current_tenant() as db_session:
        assert memory_content(user.id, "MEMORY.md", db_session) == (
            "- Prefers short answers\n- Keeps bees"
        )
