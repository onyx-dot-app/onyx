"""What a user tags in a chat message with `/`, or the agent it names.

The request names what the user picked; the accepted message records each pick
at the version the user ran, and keeps the `<skill>` message it gave the model
apart from the record. Each kind is one member of the union on `type`: a
skill, an integration, whose `<integration>` message is built from its
record each time history loads, or an agent, which answers the message's turn
and gives the model no message.

These models are used by requests, chat logic and DB columns, so they live in
a separate file to avoid circular imports.
"""

from collections.abc import Sequence
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from onyx.db.enums import IntegrationKind
from onyx.skills.naming import SkillAddressName

MAX_MENTIONS_PER_MESSAGE: Final = 20


class SkillMention(BaseModel):
    """A skill the user picked for a message, by its name
    (``onyx.skills.naming``). Extra fields are ignored, so a resend can pass
    back a recorded mention."""

    model_config = ConfigDict(frozen=True)

    type: Literal["skill"] = "skill"
    name: SkillAddressName


class RecordedSkillMention(BaseModel):
    """A skill the user picked for a message, at the version the user ran
    when the message was accepted. Clients see this record."""

    model_config = ConfigDict(frozen=True)

    type: Literal["skill"] = "skill"
    name: str
    version_id: UUID
    # The skill's folder in the plugin version; "" for a standalone skill.
    path: str = ""


class IntegrationMention(BaseModel):
    """An integration the user picked for a message, by its id. `name` is the
    `/name` text of the message, kept so that a queued message shows its tile
    again; acceptance records the integration's own name. Other extra fields
    are ignored, so a resend can pass back a recorded mention."""

    model_config = ConfigDict(frozen=True)

    type: Literal["integration"] = "integration"
    integration_id: int
    name: str | None = None


class RecordedIntegrationMention(BaseModel):
    """An integration the user picked for a message, with its name and kind
    when the message was accepted. Clients see this record."""

    model_config = ConfigDict(frozen=True)

    type: Literal["integration"] = "integration"
    integration_id: int
    name: str
    kind: IntegrationKind
    # The names of its MCP servers, which start the names of its tools.
    server_names: list[str] = []


class AgentMention(BaseModel):
    """The agent that answers a message's turn, by its id. Extra fields are
    ignored, so a resend can pass back a recorded mention."""

    model_config = ConfigDict(frozen=True)

    type: Literal["agent"] = "agent"
    persona_id: int
    name: str | None = None


class RecordedAgentMention(BaseModel):
    """The agent that answered a message's turn, with its name when the
    message was accepted. Clients see this record."""

    model_config = ConfigDict(frozen=True)

    type: Literal["agent"] = "agent"
    persona_id: int
    name: str


class PickedSkillMessage(BaseModel):
    """The `<skill>` message that a pick of a skill gave the model: the
    SKILL.md at the skill's version and path, cut to the prompt limit. A
    message keeps these apart from its records, so that only the history the
    model gets loads them."""

    model_config = ConfigDict(frozen=True)

    version_id: UUID
    path: str = ""
    content: str
    token_count: int


Mention = Annotated[
    SkillMention | IntegrationMention | AgentMention, Field(discriminator="type")
]


def _one_agent(mentions: list[Mention]) -> list[Mention]:
    if sum(isinstance(mention, AgentMention) for mention in mentions) > 1:
        raise ValueError("A message can name at most one agent")
    return mentions


Mentions = Annotated[
    list[Mention],
    Field(max_length=MAX_MENTIONS_PER_MESSAGE),
    AfterValidator(_one_agent),
]
RecordedMention = Annotated[
    RecordedSkillMention | RecordedIntegrationMention | RecordedAgentMention,
    Field(discriminator="type"),
]


def mentioned_agent_id(
    mentions: Sequence[Mention] | Sequence[RecordedMention],
) -> int | None:
    """The id of the agent that a message names, if it names one."""
    return next(
        (
            mention.persona_id
            for mention in mentions
            if isinstance(mention, (AgentMention, RecordedAgentMention))
        ),
        None,
    )


class AcceptedPicks(BaseModel):
    """What one message picked, as its acceptance resolved it: the records,
    and the `<skill>` message of each."""

    mentions: list[RecordedMention] = Field(default_factory=list)
    skill_messages: list[PickedSkillMessage] = Field(default_factory=list)


class PickedMentions(BaseModel):
    """What a message sent into a running response picked, for its
    acceptance to resolve."""

    mentions: list[Mention]
