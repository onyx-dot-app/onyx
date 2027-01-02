"""A chat agent starts a typed subagent: the child gets its definition's
prompt, tools and step limit, and keeps them when a later message restores it.

Each test runs real chat turns against Postgres with a scripted model.
"""

from collections.abc import Generator
from threading import Event, Semaphore
from typing import Literal, override
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import JSON, select, type_coerce
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.chat.execution import chat_turn_work
from onyx.chat.process_message import handle_stream_message_objects
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.models import ChatMessage, ChatSession, User
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.interfaces import LLMConfig
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    TextContent,
    ToolCall,
    ToolChoiceOptions,
    ToolResult,
)
from onyx.prompts.chat_prompts import SUBAGENT_ROLE
from onyx.server.query_and_chat.models import SendMessageRequest
from onyx.skills.metadata import parse_agent_definition
from onyx.tools.constants import (
    INTERNAL_SEARCH_TOOL_NAME,
    SEND_MESSAGE_TOOL_NAME,
    SPAWN_AGENT_TOOL_NAME,
    WEB_SEARCH_TOOL_NAME,
)
from onyx.tools.models import CodeModeExposure, ToolContext
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.unit.onyx.agents.fakes import EchoTool, FakeModelClient

WAIT_TIMEOUT_S = 30
_ADDRESS = "onyx:research:researcher"
_MAX_TURNS = 2
_DEFINITION = parse_agent_definition(
    f"""---
name: researcher
description: Researches one question.
tools: {INTERNAL_SEARCH_TOOL_NAME}
maxTurns: {_MAX_TURNS}
---
Research the one question you get.
""".encode(),
    name="researcher",
    address=_ADDRESS,
)
_TASK = "Find the launch date"
_DELEGATOR = parse_agent_definition(
    f"""---
name: delegator
description: Hands one question to an agent.
tools: {INTERNAL_SEARCH_TOOL_NAME}, {SPAWN_AGENT_TOOL_NAME}
maxTurns: 3
---
Hand the question you get to an agent.
""".encode(),
    name="delegator",
    address="onyx:research:delegator",
)
_DELEGATE_TASK = "Delegate the search"
_DEFINITIONS = {
    definition.address: definition for definition in (_DEFINITION, _DELEGATOR)
}


class _SavedChatConfiguration(BaseModel):
    """`ChatConfiguration` as the release before agent types reads it."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["chat"]


class _NamedTool(EchoTool):
    def __init__(self, name: str) -> None:
        self._name = name

    @property
    @override
    def name(self) -> str:
        return self._name

    @property
    @override
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.DIRECT

    @override
    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        return ToolResult(content="Nothing found.")


class _ScriptedLLM(FakeModelClient):
    @property
    @override
    def config(self) -> LLMConfig:
        return LLMConfig(
            model_provider="openai",
            model_name="gpt-6-luna",
            max_input_tokens=32768,
            temperature=0,
        )


class _Researching:
    """The root starts one typed agent, and messages it when the user says
    "Again". The agent calls its search tool on every step but its last."""

    def __init__(self, agent_type: str | None = _ADDRESS) -> None:
        self.agent_type = agent_type
        self.root_requests: list[GenerationRequest] = []
        self.child_requests: list[GenerationRequest] = []
        self.messaged = False
        # Released by each final answer of the agent.
        self.answers = Semaphore(0)
        self.passed_limit = Event()

    def generate(
        self, request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        texts = [message.text for message in request.messages]
        if _TASK in texts:
            self.child_requests.append(request)
            if len(self.child_requests) > _MAX_TURNS:
                self.passed_limit.set()
            if request.options.tool_choice is ToolChoiceOptions.NONE:
                self.answers.release()
                return AssistantMessage(content=[TextContent(text="No date found.")])
            return AssistantMessage(
                content=[
                    ToolCall(
                        id=f"search-{len(self.child_requests)}",
                        name=INTERNAL_SEARCH_TOOL_NAME,
                        arguments={"value": "launch"},
                    )
                ]
            )
        self.root_requests.append(request)
        if len(self.root_requests) == 1:
            arguments = {"task_name": "research", "message": _TASK}
            if self.agent_type is not None:
                arguments["agent_type"] = self.agent_type
            return AssistantMessage(
                content=[
                    ToolCall(
                        id="spawn", name=SPAWN_AGENT_TOOL_NAME, arguments=arguments
                    )
                ]
            )
        if "Again" in texts and not self.messaged:
            self.messaged = True
            return AssistantMessage(
                content=[
                    ToolCall(
                        id="again",
                        name=SEND_MESSAGE_TOOL_NAME,
                        arguments={"target": "/root/research", "message": _TASK},
                    )
                ]
            )
        return AssistantMessage(content=[TextContent(text="Done.")])


class _Delegating:
    """The root starts a delegator, which starts an agent of `child_type`.
    A typed child calls its search tool on every step but its last. A child
    with no type answers at once."""

    def __init__(self, child_type: str | None) -> None:
        self.child_type = child_type
        self.root_requests: list[GenerationRequest] = []
        self.delegator_requests: list[GenerationRequest] = []
        self.child_requests: list[GenerationRequest] = []
        self.answers = Semaphore(0)

    def generate(
        self, request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        texts = [message.text for message in request.messages]
        if _TASK in texts:
            self.child_requests.append(request)
            if (
                self.child_type is None
                or request.options.tool_choice is ToolChoiceOptions.NONE
            ):
                self.answers.release()
                return AssistantMessage(content=[TextContent(text="No date found.")])
            return AssistantMessage(
                content=[
                    ToolCall(
                        id=f"search-{len(self.child_requests)}",
                        name=INTERNAL_SEARCH_TOOL_NAME,
                        arguments={"value": "launch"},
                    )
                ]
            )
        if _DELEGATE_TASK in texts:
            self.delegator_requests.append(request)
            if len(self.delegator_requests) == 1:
                return _spawn("delegated", _TASK, self.child_type)
            return AssistantMessage(content=[TextContent(text="Delegated.")])
        self.root_requests.append(request)
        if len(self.root_requests) == 1:
            return _spawn("delegate", _DELEGATE_TASK, _DELEGATOR.address)
        return AssistantMessage(content=[TextContent(text="Done.")])


def _spawn(name: str, task: str, agent_type: str | None) -> AssistantMessage:
    arguments = {"task_name": name, "message": task}
    if agent_type is not None:
        arguments["agent_type"] = agent_type
    return AssistantMessage(
        content=[
            ToolCall(
                id=f"spawn-{name}", name=SPAWN_AGENT_TOOL_NAME, arguments=arguments
            )
        ]
    )


@pytest.fixture
def chat(
    db_session: Session, make_test_user: MakeTestUser
) -> Generator[tuple[ChatSession, User], None, None]:
    owner = make_test_user("typed-subagent-owner")
    chat = ChatSession(
        id=uuid4(),
        user_id=owner.id,
        persona_id=DEFAULT_PERSONA_ID,
        description="Typed subagent",
    )
    db_session.add(chat)
    db_session.commit()
    yield chat, owner
    assert chat_turn_work.wait_idle(timeout=WAIT_TIMEOUT_S)


def _send(
    chat: tuple[ChatSession, User],
    script: _Researching | _Delegating,
    monkeypatch: pytest.MonkeyPatch,
    message: str,
) -> None:
    session, owner = chat
    monkeypatch.setattr(
        "onyx.chat.execution.construct_tools",
        lambda **_kwargs: [
            _NamedTool(INTERNAL_SEARCH_TOOL_NAME),
            _NamedTool(WEB_SEARCH_TOOL_NAME),
        ],
    )
    monkeypatch.setattr(
        "onyx.chat.process_message.built_in_agent_definitions",
        lambda _built_in_skill_ids: tuple(_DEFINITIONS.values()),
    )
    monkeypatch.setattr(
        "onyx.chat.restoration.built_in_agent_definition", _DEFINITIONS.get
    )
    model = _ScriptedLLM(script.generate)
    monkeypatch.setattr(
        "onyx.chat.process_message.get_llm_for_persona", lambda **_kwargs: model
    )
    for _packet in handle_stream_message_objects(
        new_msg_req=SendMessageRequest(
            message=message, chat_session_id=session.id, accepts_follow_ups=True
        ),
        user=owner,
    ):
        pass


def _tool_names(request: GenerationRequest) -> set[str]:
    return {tool.name for tool in request.tools}


def _system_text(request: GenerationRequest) -> str:
    return "\n".join(
        [request.system_prompt, *(message.text for message in request.messages)]
    )


def test_a_typed_agent_gets_its_prompt_tools_and_step_limit(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    chat: tuple[ChatSession, User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Researching()

    _send(chat, script, monkeypatch, "Research the launch")
    assert script.answers.acquire(timeout=WAIT_TIMEOUT_S)
    assert chat_turn_work.wait_idle(timeout=WAIT_TIMEOUT_S)

    spawn = next(
        tool
        for tool in script.root_requests[0].tools
        if tool.name == SPAWN_AGENT_TOOL_NAME
    )
    assert f"- {_ADDRESS}: Researches one question." in spawn.description
    assert "agent_type" in str(spawn.parameters)
    # The root keeps every tool. The agent keeps the one its definition names.
    assert {INTERNAL_SEARCH_TOOL_NAME, WEB_SEARCH_TOOL_NAME} < _tool_names(
        script.root_requests[0]
    )
    assert len(script.child_requests) == _MAX_TURNS
    first, last = script.child_requests
    assert last.options.tool_choice is ToolChoiceOptions.NONE
    assert _tool_names(first) == {INTERNAL_SEARCH_TOOL_NAME}
    system_text = _system_text(first)
    assert 0 <= system_text.index(SUBAGENT_ROLE) < system_text.index(_DEFINITION.prompt)
    db_session.expire_all()
    saved = db_session.scalars(
        select(ChatSession).where(
            ChatSession.spawned_by_message_id.in_(
                select(ChatMessage.id).where(ChatMessage.chat_session_id == chat[0].id)
            )
        )
    ).one()
    assert saved.agent_type == _ADDRESS
    # The release before agent types still reads the saved configuration.
    raw = db_session.execute(
        select(type_coerce(ChatSession.restoration_config, JSON)).where(
            ChatSession.id == saved.id
        )
    ).scalar_one()
    assert _SavedChatConfiguration.model_validate(raw).kind == "chat"


def test_an_agent_with_no_type_is_built_as_before(
    tenant_context: None,  # noqa: ARG001
    chat: tuple[ChatSession, User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Researching(agent_type=None)

    _send(chat, script, monkeypatch, "Research the launch")
    assert script.passed_limit.wait(WAIT_TIMEOUT_S)

    first = script.child_requests[0]
    assert {
        INTERNAL_SEARCH_TOOL_NAME,
        WEB_SEARCH_TOOL_NAME,
        SPAWN_AGENT_TOOL_NAME,
    } <= _tool_names(first)
    assert _DEFINITION.prompt not in _system_text(first)
    assert (
        script.child_requests[_MAX_TURNS - 1].options.tool_choice
        is not ToolChoiceOptions.NONE
    )


def test_a_restored_typed_agent_keeps_its_definition(
    tenant_context: None,  # noqa: ARG001
    chat: tuple[ChatSession, User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Researching()
    _send(chat, script, monkeypatch, "Research the launch")
    assert script.answers.acquire(timeout=WAIT_TIMEOUT_S)
    assert chat_turn_work.wait_idle(timeout=WAIT_TIMEOUT_S)

    _send(chat, script, monkeypatch, "Again")
    assert script.answers.acquire(timeout=WAIT_TIMEOUT_S)
    assert chat_turn_work.wait_idle(timeout=WAIT_TIMEOUT_S)

    assert script.messaged
    assert len(script.child_requests) == 2 * _MAX_TURNS
    restored = script.child_requests[_MAX_TURNS]
    assert _tool_names(restored) == {INTERNAL_SEARCH_TOOL_NAME}
    assert _DEFINITION.prompt in _system_text(restored)


def test_a_typed_agent_starts_a_typed_agent_with_its_own_definition(
    tenant_context: None,  # noqa: ARG001
    chat: tuple[ChatSession, User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Delegating(_DEFINITION.address)

    _send(chat, script, monkeypatch, "Research the launch")
    assert script.answers.acquire(timeout=WAIT_TIMEOUT_S)
    assert chat_turn_work.wait_idle(timeout=WAIT_TIMEOUT_S)

    delegator = script.delegator_requests[0]
    assert _tool_names(delegator) == {INTERNAL_SEARCH_TOOL_NAME, SPAWN_AGENT_TOOL_NAME}
    spawn = next(tool for tool in delegator.tools if tool.name == SPAWN_AGENT_TOOL_NAME)
    assert "agent_type" in str(spawn.parameters)
    first = script.child_requests[0]
    assert _tool_names(first) == {INTERNAL_SEARCH_TOOL_NAME}
    assert _DEFINITION.prompt in _system_text(first)
    assert _DELEGATOR.prompt not in _system_text(first)
    assert len(script.child_requests) == _MAX_TURNS
    assert script.child_requests[-1].options.tool_choice is ToolChoiceOptions.NONE


def test_a_typed_agent_does_not_bound_a_child_with_no_type(
    tenant_context: None,  # noqa: ARG001
    chat: tuple[ChatSession, User],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Delegating(None)

    _send(chat, script, monkeypatch, "Research the launch")
    assert script.answers.acquire(timeout=WAIT_TIMEOUT_S)
    assert chat_turn_work.wait_idle(timeout=WAIT_TIMEOUT_S)

    (child,) = script.child_requests
    # The child gets the chat's tools, not only the delegator's.
    assert {INTERNAL_SEARCH_TOOL_NAME, WEB_SEARCH_TOOL_NAME} <= _tool_names(child)
    assert _DELEGATOR.prompt not in _system_text(child)
    assert _DEFINITION.prompt not in _system_text(child)
