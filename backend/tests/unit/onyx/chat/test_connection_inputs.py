"""An integration that the user connects from a connect card while the
chat's root agent runs reaches the agent at its next step: its tools join
the agent's code mode functions and its connection input tells the model.
The agent ignores a connection that it was told of, and one whose sign-in no
longer works."""

import json
from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.agents.agent_coordination import AgentCoordinator
from onyx.agents.models import (
    AgentState,
    AgentStep,
    InputMessageMetadata,
    InputSource,
    PreparedStep,
    StepInput,
    StepResult,
)
from onyx.agents.runtime import Run
from onyx.agents.tools import ToolInvocation, ToolOutcome
from onyx.chat.agent import ChatFeature
from onyx.chat.connections import ChatConnections
from onyx.file_store.models import ExtractedContextFiles
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_response import (
    ChatCompletionDeltaToolCall,
    Delta,
    ResponseFunctionCall,
)
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    TextContent,
    ToolResult,
    UserMessage,
)
from onyx.tools.constants import EXECUTE_CODE_TOOL_NAME
from onyx.tools.interface import Tool
from onyx.tools.models import ToolContext
from tests.unit.onyx.agents.fakes import (
    EchoTool,
    FakeRunOwnership,
    ScriptedLLM,
    run_agent,
)
from tests.unit.onyx.tools.code_mode.fakes import FakeMCPTool

_PARAMETERS: dict[str, Any] = {"type": "object", "properties": {}}
NOTICE = "Acme is connected."


def _hello(_invocation: ToolInvocation, _context: ToolContext) -> ToolOutcome:
    return ToolResult(content=json.dumps({"tool_result": {"greeting": "hi"}}))


def _acme() -> FakeMCPTool:
    return FakeMCPTool(
        "hello", _hello, _PARAMETERS, server_description="Acme ticket desk."
    )


class _Connections(ChatConnections):
    """Gives `tools` for integration 1; records the deleted inputs, which the
    agent deletes in the database itself."""

    def __init__(self, tools: list[Tool]) -> None:
        self._tools = tools
        self.dropped: list[str] = []

    def tools(self, integration_id: int) -> list[Tool]:
        return self._tools if integration_id == 1 else []


_DROPPED: list[str] = []


@pytest.fixture(autouse=True)
def _record_drops(monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent deletes ignored inputs through the database; the test
    records them on the turn's `_Connections`."""
    monkeypatch.setattr(
        "onyx.chat.agent.get_session_with_current_tenant",
        lambda: nullcontext(MagicMock()),
    )
    monkeypatch.setattr(
        "onyx.chat.agent.drop_connection_inputs__no_commit",
        lambda _session, message_ids: _DROPPED.extend(message_ids),
    )
    _DROPPED.clear()


def _connection(integration_id: int = 1) -> UserMessage:
    return UserMessage(
        id=f"connection:{integration_id}:abc",
        content=NOTICE,
        metadata=InputMessageMetadata(source=InputSource.CONNECTION),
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


def _feature(tools: list[Tool], connections: _Connections) -> ChatFeature:
    return ChatFeature(
        messages=[],
        tools=tools,
        code_mode=True,
        custom_agent_prompt=None,
        base_system_prompt="",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=ScriptedLLM([], family=ToolFamily.OPENAI),
        reminders_enabled=False,
        connections=connections,
    )


def _run(
    tools: list[Tool],
    connections: _Connections,
    inputs: list[list[UserMessage]],
    script: list[Delta],
) -> list[list[dict[str, Any]]]:
    """Run a turn whose steps receive `inputs` in order; the prompt of each
    model request."""
    llm = ScriptedLLM(script, family=ToolFamily.OPENAI)
    feature = ChatFeature(
        messages=[],
        tools=tools,
        code_mode=True,
        custom_agent_prompt=None,
        base_system_prompt="",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=llm,
        reminders_enabled=False,
        connections=connections,
    )
    pending = list(inputs)

    def receive(_run: Run) -> list[UserMessage]:
        return pending.pop(0) if pending else []

    run_agent(
        feature.agent(AgentState(), agent_id=str(uuid4())),
        messages=[UserMessage(content="Check my tickets")],
        max_steps=len(script) + 1,
        coordinator=AgentCoordinator(
            ownership=FakeRunOwnership(receive_inputs=receive)
        ),
    )
    return [
        [message.model_dump(mode="json") for message in request["prompt"]]
        for request in llm.requests
    ]


def _texts(prompt: list[dict[str, Any]]) -> list[str]:
    return [str(message["content"]) for message in prompt]


def test_a_connection_mid_turn_adds_the_tools_and_tells_the_model() -> None:
    connections = _Connections([_acme()])
    first, second, third = _run(
        [EchoTool()],
        connections,
        [[], [_connection()]],
        [
            _program("call-0", "print('waiting')"),
            _program(
                "call-1",
                "r = await tools.mcp__acme__hello()\n"
                "print(r['structuredContent']['greeting'])",
            ),
            Delta(content="Done."),
        ],
    )
    assert NOTICE not in _texts(first)
    # The next step tells the model of the connection and of the new
    # namespace, and its program calls the new function.
    assert NOTICE in _texts(second)
    assert any("Added deferred tool namespaces" in text for text in _texts(second))
    assert "hi" in _texts(third)[-1]
    assert _DROPPED == []


def test_the_agent_deletes_a_connection_whose_sign_in_no_longer_works() -> None:
    prompts = _run(
        [EchoTool()],
        _Connections([]),
        [[], [_connection()]],
        [_program("call-0", "print('waiting')"), Delta(content="Done.")],
    )
    assert not any(NOTICE in text for prompt in prompts for text in _texts(prompt))
    assert _DROPPED == ["connection:1:abc"]


def test_a_reconnect_of_a_loaded_integration_tells_the_model_once() -> None:
    """After an authentication failure the user reconnects an integration
    that the turn loaded; the model hears of it at the next step, once."""
    prompts = _run(
        [EchoTool(), _acme()],
        _Connections([]),
        [[], [_connection()], [_connection()]],
        [
            _program("call-0", "print('waiting')"),
            _program("call-1", "print('again')"),
            Delta(content="Done."),
        ],
    )
    assert NOTICE not in _texts(prompts[0])
    assert _texts(prompts[1]).count(NOTICE) == 1
    assert _texts(prompts[-1]).count(NOTICE) == 1
    assert _DROPPED == ["connection:1:abc"]


def test_without_code_mode_a_running_turn_leaves_the_input_for_the_next_turn() -> None:
    feature = _feature([EchoTool()], _Connections([_acme()]))
    feature._code_tool = None
    assert feature._take_connections([_connection()], first_step=False) == []
    assert _DROPPED == []


def test_without_code_mode_a_new_turn_that_does_not_load_the_integration_drops_it() -> (
    None
):
    """The turn's tools were built after the connection, so a later turn does
    not load the integration either: keeping the input would start one
    hidden follow-up turn after another."""
    feature = _feature([EchoTool()], _Connections([_acme()]))
    feature._code_tool = None
    assert feature._take_connections([_connection()], first_step=True) == []
    assert _DROPPED == ["connection:1:abc"]


def test_a_second_connection_of_the_same_integration_is_ignored() -> None:
    connections = _Connections([_acme()])
    prompts = _run(
        [EchoTool()],
        connections,
        [[], [_connection()], [_connection()]],
        [
            _program("call-0", "print('waiting')"),
            _program("call-1", "print('again')"),
            Delta(content="Done."),
        ],
    )
    assert _texts(prompts[-1]).count(NOTICE) == 1
    assert _DROPPED == ["connection:1:abc"]


def test_a_follow_up_turn_tells_of_an_integration_that_it_loaded() -> None:
    """The hidden follow-up turn loads the connected integration when it
    starts; its first step still tells the model."""
    connections = _Connections([])
    [first] = _run(
        [EchoTool(), _acme()],
        connections,
        [[_connection()]],
        [Delta(content="Done.")],
    )
    assert NOTICE in _texts(first)
    assert _DROPPED == []


def test_a_run_continued_from_a_checkpoint_tells_of_a_connection_once() -> None:
    """A run that continues after an approval wait rebuilds its tools with
    the integration connected while it waited. Its first step after the
    checkpoint is not the run's first step, and it still tells the model;
    a second input of the integration is ignored."""
    connections = _Connections([])
    feature = _feature([EchoTool(), _acme()], connections)
    previous = StepResult(
        step=AgentStep(index=2, limit=10),
        message=AssistantMessage(content=[TextContent(text="waiting")]),
        tool_results=(),
        options=GenerationOptions(),
    )

    def step(index: int) -> PreparedStep:
        return feature._prepare_step(
            StepInput(
                history=(),
                input_messages=(),
                messages=(),
                step=AgentStep(index=index, limit=10),
                previous=previous,
                received_inputs=(_connection(),),
            )
        )

    told = step(3)
    assert told.input_messages is not None
    assert [message.text for message in told.input_messages] == [NOTICE]
    assert _DROPPED == []
    again = step(4)
    assert again.input_messages == []
    assert _DROPPED == ["connection:1:abc"]
