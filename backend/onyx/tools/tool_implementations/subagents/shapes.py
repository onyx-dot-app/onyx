"""The shapes of the agent operations: each tool family names the spawn tool
and takes the spawn and send arguments its own way (AGENT_SHAPES); each
arguments model's pure `request` gives the operation's typed input."""

from collections.abc import Mapping
from typing import NamedTuple

from pydantic import Field

from onyx.agents.models import MessageDelivery
from onyx.llm.model_capabilities import ToolFamily
from onyx.tools.constants import (
    AGENT_TOOL_NAME,
    SEND_MESSAGE_TOOL_NAME,
    SPAWN_AGENT_TOOL_NAME,
    WAIT_AGENT_TOOL_NAME,
)
from onyx.tools.models import ToolArguments
from onyx.tools.tool_implementations.subagents.models import (
    DELIVERY_DESCRIPTION,
    TARGET_DESCRIPTION,
    Delivery,
)


class SpawnRequest(NamedTuple):
    """A call of the spawn operation: start an agent on a task."""

    name: str
    # The task, the agent's first message.
    instruction: str
    # The name of the agent's definition. None: an agent like its parent.
    agent_type: str | None = None


class SpawnAgentArguments(ToolArguments[SpawnRequest]):
    task_name: str = Field(min_length=1, description="Short name for the task.")
    message: str = Field(min_length=1, description="Self-contained task.")

    def request(self) -> SpawnRequest:
        return SpawnRequest(name=self.task_name, instruction=self.message)


# The description of the argument that names an agent's type.
AGENT_TYPE_DESCRIPTION = (
    "The agent type to start, one of those this tool lists. Omit it for an "
    "agent with your own tools."
)


class TypedSpawnAgentArguments(SpawnAgentArguments):
    agent_type: str | None = Field(default=None, description=AGENT_TYPE_DESCRIPTION)

    def request(self) -> SpawnRequest:
        return super().request()._replace(agent_type=self.agent_type)


class AgentArguments(ToolArguments[SpawnRequest]):
    description: str = Field(
        min_length=1, description="A short (3-5 word) description of the task"
    )
    prompt: str = Field(min_length=1, description="The task for the agent to perform")

    def request(self) -> SpawnRequest:
        return SpawnRequest(
            name=self.description.replace("/", "-"), instruction=self.prompt
        )


class TypedAgentArguments(AgentArguments):
    subagent_type: str | None = Field(default=None, description=AGENT_TYPE_DESCRIPTION)

    def request(self) -> SpawnRequest:
        return super().request()._replace(agent_type=self.subagent_type)


class SendRequest(NamedTuple):
    """A call of the send operation: a message to an agent."""

    target: str
    message: str
    delivery: Delivery


class SendMessageArguments(ToolArguments[SendRequest]):
    target: str = Field(min_length=1, description=TARGET_DESCRIPTION)
    delivery: Delivery = Field(
        default=MessageDelivery.SEND, description=DELIVERY_DESCRIPTION
    )
    message: str = Field(min_length=1)

    def request(self) -> SendRequest:
        return SendRequest(
            target=self.target, message=self.message, delivery=self.delivery
        )


class SendMessageToArguments(ToolArguments[SendRequest]):
    to: str = Field(min_length=1, description=TARGET_DESCRIPTION)
    message: str = Field(min_length=1)
    delivery: Delivery = Field(
        default=MessageDelivery.SEND, description=DELIVERY_DESCRIPTION
    )

    def request(self) -> SendRequest:
        return SendRequest(target=self.to, message=self.message, delivery=self.delivery)


class AgentShape(NamedTuple):
    """How one tool family names and calls the agent operations; list_agents,
    interrupt_agent and send_message have one name in every shape."""

    spawn_name: str
    spawn_arguments: type[ToolArguments[SpawnRequest]]
    # The spawn arguments of a chat that has agent definitions, and the
    # argument that names one.
    typed_spawn_arguments: type[ToolArguments[SpawnRequest]]
    spawn_type_argument: str
    spawn_name_argument: str
    spawn_task_argument: str
    send_arguments: type[ToolArguments[SendRequest]]
    # The root's tool that ends its response until its agents finish
    # (db/chat_inputs.py:agent_waits). None: the shape has none, and the
    # results of the agents that one step starts reach the root together.
    wait_name: str | None
    wait_line: str


AGENT_SHAPES: Mapping[ToolFamily, AgentShape] = {
    ToolFamily.OPENAI: AgentShape(
        spawn_name=SPAWN_AGENT_TOOL_NAME,
        spawn_arguments=SpawnAgentArguments,
        typed_spawn_arguments=TypedSpawnAgentArguments,
        spawn_type_argument="agent_type",
        spawn_name_argument="task_name",
        spawn_task_argument="message",
        send_arguments=SendMessageArguments,
        wait_name=WAIT_AGENT_TOOL_NAME,
        wait_line=f"Call `{WAIT_AGENT_TOOL_NAME}` to wait for them.",
    ),
    ToolFamily.CLAUDE: AgentShape(
        spawn_name=AGENT_TOOL_NAME,
        spawn_arguments=AgentArguments,
        typed_spawn_arguments=TypedAgentArguments,
        spawn_type_argument="subagent_type",
        spawn_name_argument="description",
        spawn_task_argument="prompt",
        send_arguments=SendMessageToArguments,
        wait_name=None,
        wait_line="End your response to wait. The results of the agents that you "
        "start in one step arrive together, in one new response.",
    ),
}
SPAWN_TOOL_NAMES = frozenset(shape.spawn_name for shape in AGENT_SHAPES.values())
STEP_WAIT_SPAWN_NAMES = frozenset(
    shape.spawn_name for shape in AGENT_SHAPES.values() if shape.wait_name is None
)
AGENT_START_TOOL_NAMES = SPAWN_TOOL_NAMES | {SEND_MESSAGE_TOOL_NAME}
WAIT_AGENT_TOOL_NAMES = frozenset(
    shape.wait_name for shape in AGENT_SHAPES.values() if shape.wait_name is not None
)
