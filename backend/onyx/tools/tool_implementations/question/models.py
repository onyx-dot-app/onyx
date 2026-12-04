"""The question tool's questions, answers and result details
(question_tool.py). Each tool family's arguments (shapes.py) normalize into
the same questions, which the card shows and the row saves."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from onyx.db.enums import QuestionAnsweredVia, QuestionOutcome
from onyx.server.features.mcp.models import MCPElicitation
from onyx.utils.pydantic_util import OMITTED_WHEN_NONE

MAX_QUESTIONS_BYTES = 8 * 1024
# A connect request's card sends one of these labels: the user connected, or
# chose not to (chat/tool_questions.py:open_connect_request).
CONNECTED_LABEL = "Connect"
NOT_CONNECTED_LABEL = "Not now"
MAX_QUESTION_HEADER_CHARS = 12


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


class ElicitationTarget(BaseModel):
    """The MCP server that asks the user for input during a tool call, and
    what it asks (tool_questions.py:elicitation_questions)."""

    model_config = ConfigDict(extra="forbid")

    integration_id: int
    server_name: str
    # The server's key for the request in its input-required result.
    key: str
    request: MCPElicitation


class ToolQuestion(BaseModel):
    """One question as the card shows it and the row saves it, whatever
    shape asked it. Each shape limits its questions within these bounds. `id`
    names the question in the answers and in the result that the model
    reads: a snake_case ID, or the question text for Claude's shape."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    header: str = Field(min_length=1, max_length=MAX_QUESTION_HEADER_CHARS)
    question: str = Field(min_length=1)
    options: list[ToolQuestionOption] = Field(min_length=2, max_length=4)
    multi_select: bool = False
    # Set on the one question of a connect request (tool_questions.py): its
    # card connects this integration, and the options are the two outcomes.
    connect: ConnectTarget | None = None
    # Set on each question of an MCP server's elicitation request: its card
    # shows the server's form or URL, and the options are the three actions.
    elicitation: Annotated[ElicitationTarget | None, OMITTED_WHEN_NONE] = None


class ToolQuestionAnswer(BaseModel):
    """The user's answer to one question: its chosen options, a note, or
    both. A single-select question has at most one chosen option."""

    model_config = ConfigDict(extra="forbid")

    question_id: str
    option_labels: list[str] = Field(default_factory=list)
    user_note: str | None = None
    # The form values of an accepted MCP form elicitation.
    content: Annotated[dict[str, JsonValue] | None, OMITTED_WHEN_NONE] = None


class QuestionToolDetails(BaseModel):
    """How the user answered a question call: `answers` from the card, or the
    `message` that the user typed in the chat instead."""

    type: Literal["question"] = "question"
    outcome: QuestionOutcome
    answered_via: QuestionAnsweredVia | None = None
    answers: list[ToolQuestionAnswer] | None = None
    message: str | None = None


def connected(answers: list[ToolQuestionAnswer] | None) -> bool:
    """Whether a connect request's card answer says the user connected."""
    return any(CONNECTED_LABEL in answer.option_labels for answer in answers or [])
