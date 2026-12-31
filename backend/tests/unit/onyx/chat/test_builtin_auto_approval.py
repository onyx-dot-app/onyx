"""Auto approval of a built-in action, such as a sandbox browser site call."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.chat import tool_approvals
from onyx.chat.tool_approvals import StorelessAutoApprovals, current_auto_policy
from onyx.integrations.models import EffectivePolicy
from onyx.integrations.policy import KnownAgent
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

_SITE = ToolApprovalScope(builtin_action="onyx:browser.site", auto=True)


_AUTO = ToolOptions(approval_mode=ChatApprovalMode.AUTO)
_MANUAL = ToolOptions(approval_mode=ChatApprovalMode.DEFAULT)


@pytest.mark.parametrize(
    "saved, turn, policy",
    [
        (_AUTO, None, EffectivePolicy.AUTO),
        (_MANUAL, None, EffectivePolicy.ASK),
        # The user saved Manual while the model decided.
        (_MANUAL, _AUTO, EffectivePolicy.ASK),
        # A chat that saves no options uses the turn's.
        (None, _AUTO, EffectivePolicy.AUTO),
        (None, None, EffectivePolicy.ASK),
    ],
)
def test_a_built_in_action_follows_the_chats_mode(
    monkeypatch: pytest.MonkeyPatch,
    saved: ToolOptions | None,
    turn: ToolOptions | None,
    policy: EffectivePolicy,
) -> None:
    monkeypatch.setattr(tool_approvals, "get_saved_tool_options", lambda *_a: saved)
    assert (
        current_auto_policy(
            MagicMock(),
            scope=_SITE,
            user_id=uuid4(),
            chat_session_id=uuid4(),
            agent=KnownAgent(0),
            tool_options=turn,
        )
        is policy
    )


class _HookAsks(BrowserBackend):
    target = BrowserTarget.SANDBOX
    site_scope = _SITE

    def call(self, *_args: object, **_kwargs: object) -> dict:
        raise AssertionError("A refused call does not run")

    def site_approval(
        self, *_args: object, **_kwargs: object
    ) -> ToolApprovalDetails | None:
        return ToolApprovalDetails(
            display_name="Sandbox browser actions on a.example",
            builtin_action="onyx:browser.site:https://a.example",
        )


def test_a_hooks_ask_is_never_auto_approved(monkeypatch: pytest.MonkeyPatch) -> None:
    """A plugin hook asked the user to confirm the call, so the model does not
    decide it."""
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
    tool = BrowserActTool(_HookAsks())
    hook = MagicMock(spec=ToolPreToolUse)
    hook.ask_reason.return_value = "A hook wants the user to confirm."
    tool.pre_tool_use = hook
    call = ToolCall(id="c1", name=tool.name, arguments={"action": "click", "ref": "e1"})
    run = MagicMock(id="run")

    result = approvals.request_approval(run, call, None, tool)

    assert isinstance(result, ToolResult) and result.is_error
    decide.assert_not_called()
