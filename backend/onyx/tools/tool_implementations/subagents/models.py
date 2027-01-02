from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from onyx.agents.models import MessageDelivery


class ChatConfiguration(BaseModel):
    """A chat child uses the current request's authorized tools and settings."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["chat"]
    # The name of a new child's agent definition, on its way to the child's
    # `chat_session.agent_type`. Never serialized: code from before the type
    # reads the saved configuration and refuses a field it does not know.
    agent_type: str | None = Field(default=None, exclude=True)


class AgentWaitDetails(BaseModel):
    """The agents that a root's wait call waits for; None means all."""

    type: Literal["agent_wait"] = "agent_wait"
    agent_ids: list[str] | None


TARGET_DESCRIPTION = (
    "An agent's path, as list_agents shows it, e.g. /root/research; .. is your parent."
)
DELIVERY_DESCRIPTION = "send: next step; queue: after completion."
Delivery = Literal[MessageDelivery.SEND, MessageDelivery.QUEUE]


class AgentSelectionArguments(BaseModel):
    target: str = Field(min_length=1, description=TARGET_DESCRIPTION)


class ListAgentsArguments(BaseModel):
    path_prefix: str | None = Field(
        default=None,
        description="Only paths with this prefix, e.g. /root/research.",
    )
    include_finished: bool = Field(
        default=False,
        description="Also list finished agents from earlier user turns.",
    )


class WaitAgentArguments(BaseModel):
    targets: list[str] | None = Field(
        default=None,
        description="Agent paths, as list_agents shows them, e.g. /root/research. "
        "Omit to wait for all.",
    )

    @field_validator("targets")
    @classmethod
    def _empty_means_all(cls, targets: list[str] | None) -> list[str] | None:
        return targets or None


class MentionAnswerDetails(BaseModel):
    """A named agent's answer: the result holds only its text, and the
    root's model reads these with it (`mention_results_as_input`)."""

    type: Literal["mention_answer"] = "mention_answer"
    # The agent's name as its creator wrote it; a prompt caps it.
    agent_name: str
    # The apps whose connect cards the agent opened and waits for.
    connect_apps: list[str] = Field(default_factory=list)
