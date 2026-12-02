"""What the builder tools share. A save tool checks its call, shows the
result on an approval card, and saves only after the user approves it."""

import abc
import json
from typing import Generic, TypeVar

from pydantic import BaseModel, JsonValue, ValidationError
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolExecutionMode, ToolInvocation
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import BUILDER_SAVE_ACTION_KEY
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.tools.interface import Tool, tool_definition_from_arguments
from onyx.tools.models import (
    CodeModeExposure,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.builder.errors import BuilderError, refusal
from onyx.utils.postgres_sanitization import sanitize_json_like

Args = TypeVar("Args", bound=BaseModel)

SAVE_OUTCOMES = """If a check fails, the call returns {"outcome": "invalid", \
"errors": [{"file", "field", "message"}]} at once: fix what each error says \
and call again. If the checks pass, the user sees the content on an approval \
card. Nothing is saved until the user approves it. Then the call returns \
{"outcome": "saved", ...}, or the error that stopped the save. If the user \
does not approve, ask what to change."""


class BuilderTool(Tool, Generic[Args]):
    rank = ToolRank.BUILDER
    id = None
    code_mode_exposure = CodeModeExposure.DIRECT
    arguments: type[Args]

    def __init__(self, user: User) -> None:
        self.user = user

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    @property
    def display_name(self) -> str:
        return self.name

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.arguments
        )

    def parse(self, arguments: dict[str, JsonValue]) -> Args:
        # The approval request stores the arguments, which must save unchanged.
        if sanitize_json_like(arguments) != arguments:
            raise refusal(
                BuilderError(message="Remove the NUL characters and invalid Unicode.")
            )
        try:
            return self.arguments.model_validate(arguments)
        except ValidationError as error:
            raise refusal(error) from error


class SaveTool(BuilderTool[Args]):
    approval = ToolApprovalScope(integration_id=None, action_id=BUILDER_SAVE_ACTION_KEY)
    interrupted_result = ToolResult(
        content="The save stopped before it finished. Check with builder_lookup "
        "whether it saved.",
        is_error=True,
    )

    @abc.abstractmethod
    def card(self, db_session: Session, args: Args) -> dict[str, JsonValue]:
        """Check the call as the save will, and return what the card shows.
        Raises a refusal."""

    @abc.abstractmethod
    def save(self, db_session: Session, args: Args) -> dict[str, JsonValue]:
        """Save the checked call and return what the model reads."""

    def approval_details(
        self, arguments: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        # A call that fails its checks gets no card: it runs unapproved, and
        # _run reports the errors.
        try:
            args = self.parse(arguments)
            with get_session_with_current_tenant() as db_session:
                payload = self.card(db_session, args)
        except Exception:
            return None
        return ToolApprovalDetails(display_name=self.display_name, payload=payload)

    def _run(
        self,
        invocation: ToolInvocation,
        context: ToolContext,  # noqa: ARG002
    ) -> ToolResult:
        args = self.parse(invocation.arguments)
        with get_session_with_current_tenant() as db_session:
            try:
                self.card(db_session, args)
                if not invocation.approved:
                    raise refusal(
                        BuilderError(message="The checks changed. Call again.")
                    )
                saved = self.save(db_session, args)
            except OnyxError as error:
                raise refusal(BuilderError(message=error.detail)) from error
        return ToolResult(
            content=json.dumps({"outcome": "saved", **saved}, ensure_ascii=False)
        )
