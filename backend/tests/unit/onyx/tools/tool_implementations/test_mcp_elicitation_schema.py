"""The form schema of an MCP elicitation is checked without network access
and within a size bound (tools/tool_implementations/mcp/elicitation.py)."""

from typing import Any
from unittest.mock import patch

import pytest

from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.mcp.models import MCPElicitation, MCPInputRequired
from onyx.tools.tool_implementations.mcp.elicitation import (
    ElicitationUnsupported,
    elicitation_card_answer,
    elicitation_questions,
)
from onyx.tools.tool_implementations.mcp.results import MAX_VALIDATED_SCHEMA_CHARS
from onyx.tools.tool_implementations.question.models import (
    ElicitationTarget,
    ToolQuestion,
    ToolQuestionAnswer,
    ToolQuestionOption,
)

REMOTE_REF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "$ref": "https://schemas.example.com/name.json"}
    },
    "required": ["name"],
}


def _form(schema: dict[str, Any]) -> MCPInputRequired:
    return MCPInputRequired(
        elicitations={
            "form": MCPElicitation(
                mode="form", message="Who are you?", requested_schema=schema
            )
        }
    )


def _saved_question(schema: dict[str, Any]) -> ToolQuestion:
    """A question as a row saves it, without the checks of a new request."""
    return ToolQuestion(
        id="form",
        header="Form",
        question="Who are you?",
        options=[
            ToolQuestionOption(label=label, description=label)
            for label in ("Accept", "Decline", "Cancel")
        ],
        elicitation=ElicitationTarget(
            integration_id=1,
            server_name="Server",
            key="form",
            request=MCPElicitation(
                mode="form", message="Who are you?", requested_schema=schema
            ),
        ),
    )


def test_a_form_that_refers_to_another_document_is_not_shown() -> None:
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", _form(REMOTE_REF_SCHEMA))


def test_a_form_above_the_size_bound_is_not_shown() -> None:
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "x" * MAX_VALIDATED_SCHEMA_CHARS}
        },
    }
    with pytest.raises(ElicitationUnsupported):
        elicitation_questions(1, "Server", _form(schema))


def test_checking_an_answer_fetches_nothing() -> None:
    """A saved schema with a remote $ref is refused, not fetched."""
    with (
        patch(
            "urllib.request.urlopen", side_effect=AssertionError("fetched a $ref")
        ) as urlopen,
        pytest.raises(OnyxError),
    ):
        elicitation_card_answer(
            _saved_question(REMOTE_REF_SCHEMA),
            ToolQuestionAnswer(
                question_id="form", option_labels=["Accept"], content={"name": "Ada"}
            ),
        )
    urlopen.assert_not_called()
