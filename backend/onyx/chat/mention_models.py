"""What a user tags in a chat message with `/`.

The request names what the user picked; the accepted message records each pick
at the version the user ran, and keeps the `<skill>` message it gave the model
apart from the record. Each kind is one member of the union on `type`: a
skill; an integration, whose `<integration>` message is built from its
record each time history loads; or a Library file attached to the message,
whose `<library_file>` message is built the same way.

These models are used by requests, chat logic and DB columns, so they live in
a separate file to avoid circular imports.
"""

from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from onyx.db.enums import IntegrationKind
from onyx.skills.naming import SkillAddressName

MAX_MENTIONS_PER_MESSAGE: Final = 20
# The files a folder pick lists for the model.
MAX_FOLDER_MENTION_FILES: Final = 50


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


class LibraryFileMention(BaseModel):
    """A Library file the user attached to a message, by its id. `name` is
    the name the client shows; acceptance records the file's own name."""

    model_config = ConfigDict(frozen=True)

    type: Literal["library_file"] = "library_file"
    artifact_id: UUID
    name: str | None = None


class RecordedLibraryFileMention(BaseModel):
    """A Library file the user attached to a message, with its name when the
    message was accepted. The model reads the file's current version through
    the Library tools. Clients see this record."""

    model_config = ConfigDict(frozen=True)

    type: Literal["library_file"] = "library_file"
    artifact_id: UUID
    name: str


class LibraryFolderMention(BaseModel):
    """A Library folder the user attached to a message, by its id."""

    model_config = ConfigDict(frozen=True)

    type: Literal["library_folder"] = "library_folder"
    folder_id: UUID
    name: str | None = None


class RecordedLibraryFolderMention(BaseModel):
    """A Library folder the user attached to a message, with its name and the
    files under it when the message was accepted: at most
    `MAX_FOLDER_MENTION_FILES`, newest first. `more` counts the rest. Clients
    see this record."""

    model_config = ConfigDict(frozen=True)

    type: Literal["library_folder"] = "library_folder"
    folder_id: UUID
    name: str
    files: list[RecordedLibraryFileMention] = []
    more: int = 0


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
    SkillMention | IntegrationMention | LibraryFileMention | LibraryFolderMention,
    Field(discriminator="type"),
]
Mentions = Annotated[list[Mention], Field(max_length=MAX_MENTIONS_PER_MESSAGE)]
RecordedMention = Annotated[
    RecordedSkillMention
    | RecordedIntegrationMention
    | RecordedLibraryFileMention
    | RecordedLibraryFolderMention,
    Field(discriminator="type"),
]


class AcceptedPicks(BaseModel):
    """What one message picked, as its acceptance resolved it: the records,
    and the `<skill>` message of each."""

    mentions: list[RecordedMention] = Field(default_factory=list)
    skill_messages: list[PickedSkillMessage] = Field(default_factory=list)


class PickedMentions(BaseModel):
    """What a message sent into a running response picked, for its
    acceptance to resolve."""

    mentions: list[Mention]
