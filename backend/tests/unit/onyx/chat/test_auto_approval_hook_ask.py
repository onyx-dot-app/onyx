"""A plugin hook's ask always reaches a person, also in the Auto mode."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.chat import tool_approvals
from onyx.chat.tool_approvals import StorelessAutoApprovals
from onyx.llm.models import ToolCall, ToolResult
from onyx.tools.models import (
    ChatApprovalMode,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolOptions,
)
from onyx.tools.plugin_hooks import ToolPreToolUse
from onyx.tools.tool_implementations.sandbox.browser_tools import (
    BrowserActTool,
    BrowserBackend,
)
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget


class SiteAsks(BrowserBackend):
    """A browser whose calls ask about a site, as after a sign-in."""

    target = BrowserTarget.SANDBOX
    site_scope = ToolApprovalScope(builtin_action="onyx:browser.site", auto=True)

    def call(self, *_args: object, **_kwargs: object) -> dict:
        raise AssertionError("A refused call does not run")

    def site_approval(
        self, *_args: object, **_kwargs: object
    ) -> ToolApprovalDetails | None:
        return ToolApprovalDetails(
            display_name="Sandbox browser actions on a.example",
            builtin_action="onyx:browser.site:https://a.example",
        )


def hook_call() -> tuple[BrowserActTool, ToolCall]:
    """A call that a PreToolUse plugin hook asked the user to confirm."""
    tool = BrowserActTool(SiteAsks())
    hook = MagicMock(spec=ToolPreToolUse)
    hook.ask_reason.return_value = "A hook wants the user to confirm."
    tool.pre_tool_use = hook
    return tool, ToolCall(
        id="c1", name=tool.name, arguments={"action": "click", "ref": "e1"}
    )


def test_a_run_with_no_store_refuses_a_hooks_ask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody can answer here, so the call is refused; the model never
    approves it."""
    decide = MagicMock()
    monkeypatch.setattr(tool_approvals, "decide_auto_approval", decide)
    approvals = StorelessAutoApprovals(
        tenant_id="public",
        user_id=uuid4(),
        chat_session_id=uuid4(),
        agent_id=0,
        auto_approval_llm=MagicMock(),
        tool_options=ToolOptions(approval_mode=ChatApprovalMode.AUTO),
    )
    tool, call = hook_call()

    result = approvals.request_approval(MagicMock(id="run"), call, None, tool)

    assert isinstance(result, ToolResult) and result.is_error
    decide.assert_not_called()
