"""The spawn tool names the chat's agent types and starts the one a call names."""

import json
from unittest.mock import MagicMock

import pytest

from onyx.agents.tools import ToolInvocation
from onyx.llm.model_capabilities import ToolFamily
from onyx.skills.models import AgentDefinition
from onyx.tools.models import ToolCallException
from onyx.tools.tool_implementations.subagents.models import ChatConfiguration
from onyx.tools.tool_implementations.subagents.shapes import AGENT_SHAPES
from onyx.tools.tool_implementations.subagents.subagent_tools import (
    AgentType,
    SpawnAgentTool,
)

_ADDRESS = "onyx:research:researcher"
_DEFINITION = AgentDefinition(
    address=_ADDRESS,
    name="researcher",
    description="Researches one question.",
    prompt="Research the one question you get.",
)
_ARGUMENTS = {
    ToolFamily.OPENAI: ({"task_name": "research", "message": "Go."}, "agent_type"),
    ToolFamily.CLAUDE: ({"description": "research", "prompt": "Go."}, "subagent_type"),
}


def _spawn(
    family: ToolFamily, agent_type: str | None, *, typed: bool = True
) -> tuple[MagicMock, MagicMock, MagicMock]:
    """Call the spawn tool; returns the plain builder, the typed builder and
    the spawn call."""
    arguments, type_argument = _ARGUMENTS[family]
    invocation = MagicMock(spec=ToolInvocation)
    invocation.arguments = arguments | (
        {} if agent_type is None else {type_argument: agent_type}
    )
    plain, of_type = MagicMock(), MagicMock()
    SpawnAgentTool(
        plain,
        AGENT_SHAPES[family],
        max_steps=3,
        agent_types=[AgentType(_DEFINITION, of_type)] if typed else [],
    )._run(invocation, MagicMock())
    return plain, of_type, invocation.agents.spawn_agent


@pytest.mark.parametrize("family", list(ToolFamily))
def test_a_named_type_starts_its_agent_and_is_saved(family: ToolFamily) -> None:
    plain, of_type, spawn_agent = _spawn(family, _ADDRESS)

    plain.assert_not_called()
    assert spawn_agent.call_args.args == (of_type.return_value,)
    saved = spawn_agent.call_args.kwargs["restoration_config"]
    assert saved.agent_type == _ADDRESS
    # The saved configuration never holds the type: code from before the type
    # refuses a field it does not know.
    assert saved.model_dump(mode="json") == {"kind": "chat"}
    assert json.loads(saved.model_dump_json()) == {"kind": "chat"}


@pytest.mark.parametrize("family", list(ToolFamily))
def test_no_type_starts_an_agent_like_its_parent(family: ToolFamily) -> None:
    plain, of_type, spawn_agent = _spawn(family, None)

    of_type.assert_not_called()
    assert spawn_agent.call_args.args == (plain.return_value,)
    assert spawn_agent.call_args.kwargs["restoration_config"] == ChatConfiguration(
        kind="chat"
    )


@pytest.mark.parametrize("family", list(ToolFamily))
def test_an_unknown_type_is_refused_with_the_types(family: ToolFamily) -> None:
    with pytest.raises(ToolCallException) as error:
        _spawn(family, "onyx:research:writer")

    assert _ADDRESS in error.value.llm_facing_message
    assert _ARGUMENTS[family][1] in error.value.llm_facing_message


@pytest.mark.parametrize("family", list(ToolFamily))
def test_the_tool_lists_types_only_in_a_chat_that_has_them(
    family: ToolFamily,
) -> None:
    shape, type_argument = AGENT_SHAPES[family], _ARGUMENTS[family][1]
    typed = SpawnAgentTool(
        MagicMock(),
        shape,
        max_steps=3,
        agent_types=[AgentType(_DEFINITION, MagicMock())],
    ).tool_definition()
    plain = SpawnAgentTool(MagicMock(), shape, max_steps=3).tool_definition()

    assert f"- {_ADDRESS}: Researches one question." in typed.description
    assert type_argument in str(typed.parameters)
    assert "Agent types" not in plain.description
    assert type_argument not in str(plain.parameters)
    # A chat without types ignores the argument.
    plain_builder, _, spawn_agent = _spawn(family, _ADDRESS, typed=False)
    assert spawn_agent.call_args.args == (plain_builder.return_value,)
