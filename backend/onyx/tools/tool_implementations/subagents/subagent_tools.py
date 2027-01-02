"""Direct controls for independent agents on the selected chat branch."""

from collections.abc import Callable, Sequence
from typing import NamedTuple

from pydantic import BaseModel

from onyx.agents.models import AgentInfo, MessageDelivery, RunFailureKind, RunStatus
from onyx.agents.runtime import Agent
from onyx.agents.tools import AgentLifetime, ToolInvocation
from onyx.configs.chat_configs import CHAT_EXECUTION_TIMEOUT_S
from onyx.db.chat_inputs import MAX_PENDING_MESSAGE_BYTES
from onyx.llm.models import ToolDefinition, ToolResult, UserMessage
from onyx.skills.models import AgentDefinition
from onyx.skills.naming import delegated_persona_id
from onyx.tools.constants import (
    INTERRUPT_AGENT_TOOL_NAME,
    LIST_AGENTS_TOOL_NAME,
    SEND_MESSAGE_TOOL_NAME,
)
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.subagents.models import (
    AgentSelectionArguments,
    AgentWaitDetails,
    ChatConfiguration,
    ListAgentsArguments,
    WaitAgentArguments,
)
from onyx.tools.tool_implementations.subagents.shapes import (
    AgentShape,
)

MAX_AGENT_NAME_BYTES = 256


NAMED_AGENT_ANSWERED = (
    "{name} already received the user's message and answered it; its answer is "
    "above. Do not message it. Do only the parts of the message that its answer "
    "does not complete, or end your turn with no text."
)


def mentioned_agent_name(persona_id: int, run_id: str | None) -> str:
    """The name of the child that runs agent `persona_id` for the message of
    run `run_id`: one per root response, so the same agent can answer the
    questions of later turns."""
    return f"agent-{persona_id}-{run_id}"


def is_mentioned_agent_name(name: str, run_id: str) -> bool:
    """Whether `name` is a `mentioned_agent_name` of run `run_id`."""
    persona_id = name.removeprefix("agent-").removesuffix(f"-{run_id}")
    return persona_id.isdecimal() and name == mentioned_agent_name(
        int(persona_id), run_id
    )


def named_agent_of_run(
    agents: list[AgentInfo], target: str, run_id: str
) -> AgentInfo | None:
    """The agent that the user named with `@` in the message of run `run_id`,
    that answered it, and that `target` means: its path, its ID or its
    agent's name. A named agent answers each message once; one that failed
    or stopped takes a message again."""
    wanted = target.strip().lstrip("@").casefold()
    return next(
        (
            agent
            for agent in agents
            if agent.status is RunStatus.COMPLETE
            and is_mentioned_agent_name(agent.path.rsplit("/", 1)[-1], run_id)
            and wanted
            in (
                agent.path.casefold(),
                agent.id.casefold(),
                agent.description.casefold(),
            )
        ),
        None,
    )


def _find_agent(agents: list[AgentInfo], caller_id: str, target: str) -> AgentInfo:
    """The agent at `target`: a path, `..` for the caller's parent, or an agent ID.

    `register_child` keeps paths unique, but an older chat can repeat a path.
    Discovery keeps the directory's order (spawned_by_message_id descending),
    so the agent from the newest spawning response wins.
    """
    if target == "..":
        parent_id = next(
            (agent.parent_id for agent in agents if agent.id == caller_id), None
        )
        if parent_id is None:
            raise ToolCallException(
                "The root has no parent.",
                "You are the root agent, so you have no parent. Use list_agents "
                "to find agents.",
            )
        target = parent_id
    found = next((agent for agent in agents if target in (agent.path, agent.id)), None)
    if found is None:
        raise ToolCallException(
            f"No visible agent matches {target!r}.",
            f"No agent on this chat branch has the path {target!r}. Use a path "
            "that list_agents shows.",
        )
    return found


class SubagentTool(Tool):
    id = None
    code_mode_exposure = CodeModeExposure.DIRECT
    arguments: type[BaseModel]

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.arguments
        )


class AgentType(NamedTuple):
    """An agent definition the chat offers, and the builder of its agents."""

    definition: AgentDefinition
    create_agent: Callable[[], Agent]


class SpawnAgentTool(SubagentTool):
    """Starts an agent; the tool family's agent shape (AGENT_SHAPES) names
    it and takes its arguments. With `agent_types`, a call can name one."""

    rank = ToolRank.SPAWN_AGENT
    display_name = "Start agent"
    _DESCRIPTION = (
        "Start an agent on a task in the background. It does not see this "
        "conversation, so give complete instructions. Its result arrives as a message."
    )

    def __init__(
        self,
        create_agent: Callable[[], Agent],
        shape: AgentShape,
        *,
        max_steps: int,
        agent_types: Sequence[AgentType] = (),
        typed: bool = False,
    ) -> None:
        """`typed`: take the agent type argument also when `agent_types` is
        empty, for a chat whose callable agents change between turns."""
        self.create_agent = create_agent
        self.shape = shape
        self.agent_types = {
            agent_type.definition.address: agent_type for agent_type in agent_types
        }
        self._spawn_arguments = (
            shape.typed_spawn_arguments
            if agent_types or typed
            else shape.spawn_arguments
        )
        self.arguments = self._spawn_arguments
        self._description = self._DESCRIPTION
        # The delegated agents change between turns; a reminder lists them.
        listed = [
            f"- {address}: {agent_type.definition.description}"
            for address, agent_type in self.agent_types.items()
            if delegated_persona_id(address) is None
        ]
        if listed:
            self._description += "\nAgent types:\n" + "\n".join(listed)
        self.max_steps = max_steps

    @property
    def description(self) -> str:
        return self._description

    @property
    def name(self) -> str:
        return self.shape.spawn_name

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = parse_tool_arguments(
            self._spawn_arguments, invocation.arguments
        ).request()
        agent_type = self.agent_types.get(request.agent_type or "")
        if request.agent_type is not None and agent_type is None:
            raise ToolCallException(
                f"No agent type is named {request.agent_type!r}.",
                f"No agent type is named {request.agent_type!r}. The agent types "
                f"are: {', '.join(self.agent_types) or 'none'}. Omit "
                f"{self.shape.spawn_type_argument} for an agent with your own tools.",
            )
        # The instruction becomes the child's first message, so it has the
        # limit of a message sent to an agent.
        for field, value, limit in (
            (self.shape.spawn_name_argument, request.name, MAX_AGENT_NAME_BYTES),
            (
                self.shape.spawn_task_argument,
                request.instruction,
                MAX_PENDING_MESSAGE_BYTES,
            ),
        ):
            if len(value.encode()) > limit:
                raise ToolCallException(
                    f"Agent {field} exceeds {limit} bytes.",
                    f"The {field} can have at most {limit} bytes. Shorten it and "
                    f"call {self.name} again.",
                )
        started = invocation.agents.spawn_agent(
            (self.create_agent if agent_type is None else agent_type.create_agent)(),
            name=request.name,
            description=request.instruction,
            max_steps=self.max_steps,
            messages=[UserMessage(content=request.instruction)],
            restoration_config=ChatConfiguration(
                kind="chat", agent_type=request.agent_type
            ),
            lifetime=AgentLifetime.BACKGROUND,
            total_timeout_s=CHAT_EXECUTION_TIMEOUT_S,
        )
        return ToolResult(content=f"Started {started.agent_path}.")


class ListAgentsTool(SubagentTool):
    rank = ToolRank.LIST_AGENTS
    name = LIST_AGENTS_TOOL_NAME
    display_name = "List agents"
    description = "List agents with their path and status."
    arguments = ListAgentsArguments

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = parse_tool_arguments(ListAgentsArguments, invocation.arguments)
        control = invocation.agents
        matching = sorted(
            (
                agent
                for agent in control.discover_agents()
                if request.path_prefix is None
                or agent.path.startswith(request.path_prefix)
            ),
            key=lambda agent: agent.path,
        )
        agents = [
            agent
            for agent in matching
            if request.include_finished
            or agent.current_turn
            or (agent.status is not None and not agent.status.is_terminal)
        ]
        hidden = len(matching) - len(agents)
        if not agents and not hidden:
            return ToolResult(content="No agents match on this chat branch.")
        lines: list[str] = []
        for agent in agents:
            status = (
                "stopped by the user"
                if agent.failure_kind == RunFailureKind.STOPPED_BY_USER
                else agent.status.value
                if agent.status is not None
                else "not started"
            )
            line = f"{agent.path}: {status}"
            if agent.id == control.agent_id:
                line += " [you]"
            lines.append(line)
        if hidden:
            lines.append(
                f"Not shown: {hidden} finished agents from earlier user turns. "
                "Use include_finished to list them."
            )
        return ToolResult(content="\n".join(lines))


class SendMessageTool(SubagentTool):
    """Sends a message to an agent; the tool family's agent shape
    (AGENT_SHAPES) takes its arguments."""

    rank = ToolRank.SEND_MESSAGE
    name = SEND_MESSAGE_TOOL_NAME
    display_name = "Send agent message"
    description = (
        "Send a message to an agent. A running agent reads it at its next step; an "
        "idle agent starts a new run with it."
    )

    def __init__(self, shape: AgentShape, *, max_steps: int) -> None:
        self.shape = shape
        self.arguments = shape.send_arguments
        self.max_steps = max_steps

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = parse_tool_arguments(
            self.shape.send_arguments, invocation.arguments
        ).request()
        control = invocation.agents
        agents = control.discover_agents()
        # An agent that the user named in this message already answered it; a
        # weak model reads the `@` name as an order to contact that agent.
        named = (
            named_agent_of_run(agents, request.target, invocation.run_id)
            if invocation.run_id is not None
            else None
        )
        if named is not None:
            return ToolResult(
                content=NAMED_AGENT_ANSWERED.format(name=named.description)
            )
        receipt = control.send_message(
            _find_agent(agents, control.agent_id, request.target).id,
            message=request.message,
            delivery=request.delivery,
            max_steps=self.max_steps,
            total_timeout_s=CHAT_EXECUTION_TIMEOUT_S,
        )
        return ToolResult(
            content="Message queued for the agent's next run."
            if request.delivery == MessageDelivery.QUEUE or receipt.run_id is None
            else "Message queued for the agent's next model step."
        )


class InterruptAgentTool(SubagentTool):
    rank = ToolRank.INTERRUPT_AGENT
    name = INTERRUPT_AGENT_TOOL_NAME
    display_name = "Interrupt agent"
    description = "Stop an agent's current run. No result is reported."
    arguments = AgentSelectionArguments

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        selection = parse_tool_arguments(AgentSelectionArguments, invocation.arguments)
        control = invocation.agents
        agent = control.interrupt_agent(
            _find_agent(
                control.discover_agents(), control.agent_id, selection.target
            ).id
        )
        if agent is None:
            raise ToolCallException(
                "Agent cannot be interrupted on this chat branch.",
                "That agent cannot be interrupted: it is you or the root. Use "
                "list_agents to find agents.",
            )
        return ToolResult(content=f"Interruption requested for {agent.path}.")


class WaitAgentTool(SubagentTool):
    """Ends the root's response until its agents finish, under the shape's
    name (AgentShape.wait_name)."""

    rank = ToolRank.WAIT_AGENT
    display_name = "Wait for agents"
    description = (
        "Wait for agents that you started and end your response. When they finish, a "
        "new response starts with all of their results."
    )
    arguments = WaitAgentArguments

    def __init__(
        self, shape: AgentShape, *, open_cell_wait_name: Callable[[], str | None]
    ) -> None:
        self._name = shape.wait_name
        self.open_cell_wait_name = open_cell_wait_name

    @property
    def name(self) -> str:
        return self._name

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        request = parse_tool_arguments(WaitAgentArguments, invocation.arguments)
        if (wait := self.open_cell_wait_name()) is not None:
            raise ToolCallException(
                "A code cell is open.",
                "A code cell is still open, and ending your response would stop "
                f"it. Wait for it with {wait} first.",
            )
        control = invocation.agents
        agents = control.discover_agents()
        children = {
            agent.id: agent for agent in agents if agent.parent_id == control.agent_id
        }
        selected = [
            _find_agent(agents, control.agent_id, target)
            for target in request.targets or []
        ]
        unknown = [agent.path for agent in selected if agent.id not in children]
        if unknown:
            raise ToolCallException(
                "Agents to wait for are not the caller's agents.",
                f"You did not start these agents: {', '.join(unknown)}. "
                "Use list_agents to find the agents that you started.",
            )
        agent_ids = [agent.id for agent in selected] or None
        running = sorted(
            children[agent_id].path
            for agent_id in agent_ids or children
            if (status := children[agent_id].status) is not None
            and not status.is_terminal
        )
        # The saved details also hold agents that this turn starts later, from
        # this step's spawns or queued messages. Without a running agent the
        # run goes on.
        return ToolResult(
            content=f"Waiting for {len(running)} "
            f"{'agent' if len(running) == 1 else 'agents'}: {', '.join(running)}."
            if running
            else "Wait recorded, but none of these agents is running, so your "
            "response continues and their results arrive before your next step.",
            details=AgentWaitDetails(agent_ids=agent_ids),
            terminate=bool(running),
        )
