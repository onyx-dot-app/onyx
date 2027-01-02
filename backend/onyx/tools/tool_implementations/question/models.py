"""The question tool's questions, answers and result details
(question_tool.py). Each tool family's arguments (shapes.py) normalize into
the same questions, which the card shows and the row saves."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget

SWITCH_LABEL = "Switch"
MAX_QUESTIONS_BYTES = 8 * 1024
# The id of the one question of a connect request, and the labels of its
# two answers.
CONNECT_QUESTION_ID = "connect"
CONNECTED_LABEL = "Connect"
NOT_CONNECTED_LABEL = "Not now"
MAX_QUESTION_HEADER_CHARS = 12
MAX_QUESTION_OPTIONS = 6


class ToolQuestionOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, description="The choice, in 1-5 words.")
    description: str = Field(
        description="One sentence on what the choice means or changes."
    )


class ConnectTarget(BaseModel):
    """The integration that a connect request asks the user to connect."""

    model_config = ConfigDict(extra="forbid")

    integration_id: int
    name: str
    # Only an admin can make the integration usable: the card has no sign-in.
    needs_admin: bool = False
    # The scopes that a new sign-in asks for, which the card's Reconnect
    # requests.
    scopes: list[str] = Field(default_factory=list)
    # The agent offered the app unprompted: a scheduled run that ends with
    # the card unanswered does not need it.
    proactive: bool = False
    # The agent that Onyx called and that showed the card: its links, not
    # the chat's, decide if Connect can connect the integration.
    agent_id: int | None = None


class ToolQuestionInput(BaseModel):
    """A typed field that the user fills in place of choosing options, with
    the limits of an MCP form field."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["string", "number", "integer"]
    format: Literal["email", "uri", "date", "date-time"] | None = None
    min_length: int | None = None
    max_length: int | None = None
    minimum: float | None = None
    maximum: float | None = None


class ToolQuestion(BaseModel):
    """One question as the card shows it and the row saves it, whatever
    shape asked it. Each shape limits its questions within these bounds. `id`
    names the question in the answers and in the result that the model
    reads: a snake_case ID, or the question text for Claude's shape. A
    question has options, or an `input` field."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    header: str = Field(min_length=1, max_length=MAX_QUESTION_HEADER_CHARS)
    question: str = Field(min_length=1)
    options: list[ToolQuestionOption] = Field(
        default_factory=list, max_length=MAX_QUESTION_OPTIONS
    )
    multi_select: bool = False
    input: ToolQuestionInput | None = None
    # The user can leave the question unanswered.
    optional: bool = False
    # The option labels, or the one text of `input`, that the card fills
    # first.
    defaults: list[str] = Field(default_factory=list)
    # The description of a form field, when it says more than its title
    # (`question`).
    description: str | None = None
    connect: ConnectTarget | None = None
    browser_switch: BrowserTarget | None = None

    @model_validator(mode="after")
    def _options_or_input(self) -> "ToolQuestion":
        if (self.input is None) == (not self.options):
            raise ValueError("A question has options or an input field")
        return self


class ToolQuestionAnswer(BaseModel):
    """The user's answer to one question: its chosen options, a note, or
    both, or the `value` of an `input` field. A single-select question has
    at most one chosen option."""

    model_config = ConfigDict(extra="forbid")

    question_id: str
    option_labels: list[str] = Field(default_factory=list)
    user_note: str | None = None
    # The text of an `input` field, which goes to an MCP server as typed.
    value: str | None = None


class ElicitationPrompt(BaseModel):
    """What the card of an MCP server's form shows above its questions: the
    server that asks, and its Markdown message."""

    server_name: str
    message: str


class SavedElicitation(ElicitationPrompt):
    """The form that an MCP server returned for a tool call
    (`question_request.elicitation`). The call sends the answer back under
    `request_key`, with `request_state` as the server gave it."""

    # The tool that asked: its integration and its integration action; None
    # once the action is deleted. An answer continues only a call of that
    # action.
    integration_id: int
    integration_action_id: int | None = None
    request_key: str
    request_state: str | None
    requested_schema: dict[str, JsonValue]
    # The form's place among the forms of one call, from 1.
    round: int = Field(ge=1)
    # The sha256 of the arguments that the server got: the answer applies
    # only to the call that the user saw.
    arguments_digest: str


class ElicitationReply(BaseModel):
    """How the user answered a saved form on its card; the call builds the
    server's reply from it."""

    form: SavedElicitation
    action: Literal["accept", "decline"]
    answers: list[ToolQuestionAnswer] = Field(default_factory=list)


class FormRequest(BaseModel):
    """A call's request for the user's answer to an MCP server's form
    (`InputRequests.ask`)."""

    questions: list[ToolQuestion]
    form: SavedElicitation


class QuestionToolDetails(BaseModel):
    """How the user answered a question call: `answers` from the card, or the
    `message` that the user typed in the chat instead."""

    type: Literal["question"] = "question"
    outcome: QuestionOutcome
    answered_via: QuestionAnsweredVia | None = None
    answers: list[ToolQuestionAnswer] | None = None
    message: str | None = None
    # The reply to an MCP server's form that the user answered on its card.
    elicitation: ElicitationReply | None = None
