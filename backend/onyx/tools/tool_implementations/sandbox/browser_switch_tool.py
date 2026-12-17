"""Offer a browser switch without pausing the current turn."""

import json
from uuid import UUID

from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation, ToolProgress
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.question_request import offer_browser_switch__no_commit
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.prompts.browser_tools import (
    BROWSER_SWITCH_ASKED_MESSAGE,
    BROWSER_SWITCH_DESCRIPTION,
    BROWSER_SWITCH_NO_RUN_MESSAGE,
    BROWSER_SWITCH_SAME_BROWSER_MESSAGE,
)
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    CodeModeResultKind,
    CodeModeResultSpec,
    CustomToolCallSummary,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.connectors.models import OpenedConnectRequests
from onyx.tools.tool_implementations.sandbox.models import (
    BrowserSwitchArguments,
    BrowserTarget,
)

BROWSER_SWITCH_TOOL_NAME = "browser_switch"


def _result(value: dict[str, JsonValue], *, is_error: bool = False) -> ToolResult:
    return ToolResult(
        content=json.dumps(value, ensure_ascii=False),
        is_error=is_error,
        details=CustomToolCallSummary(
            tool_name=BROWSER_SWITCH_TOOL_NAME,
            response_type="json",
            tool_result=value,
        ),
    )


class BrowserSwitchTool(Tool):
    root_agent_only = True
    id = None
    rank = ToolRank.BROWSER
    name = BROWSER_SWITCH_TOOL_NAME
    display_name = "Switch Browser"
    description = BROWSER_SWITCH_DESCRIPTION
    # The Chrome switch and the extension's connection change during a chat,
    # and with them this tool's use, so it is never a direct tool.
    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = "browser"
    code_mode_namespace_description = "Open, read and use web pages in a browser."
    code_mode_result = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)

    def __init__(self, chat_session_id: UUID, active: BrowserTarget | None) -> None:
        self._chat_session_id = chat_session_id
        self._active = active

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, BrowserSwitchArguments, strict=True
        )

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(BrowserSwitchArguments, invocation.arguments)
        if args.target is self._active:
            return _result(
                {
                    "error": BROWSER_SWITCH_SAME_BROWSER_MESSAGE.format(
                        browser=args.browser
                    )
                },
                is_error=True,
            )
        if invocation.run_id is None:
            return _result({"error": BROWSER_SWITCH_NO_RUN_MESSAGE}, is_error=True)
        # A program's call shows its card on the program's call, as replay
        # does by the call's index.
        tool_call_id = (
            invocation.call_id.rpartition(":")[0]
            if invocation.in_program
            else invocation.call_id
        )
        with get_session_with_current_tenant() as db_session:
            cards, superseded = offer_browser_switch__no_commit(
                db_session,
                chat_session_id=self._chat_session_id,
                response_id=int(invocation.run_id),
                tool_call_id=tool_call_id,
                browser=args.target,
                reason=args.reason,
            )
            db_session.commit()
        invocation.update(
            ToolProgress(
                details=OpenedConnectRequests(
                    tool_call_id=tool_call_id, requests=cards, superseded=superseded
                )
            )
        )
        return _result(
            {
                "status": "asked",
                "browser": args.browser,
                "message": BROWSER_SWITCH_ASKED_MESSAGE.format(browser=args.browser),
            }
        )
