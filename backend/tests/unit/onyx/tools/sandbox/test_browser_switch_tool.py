"""browser_switch: its definition for both model families, the card that it
opens without pausing the turn, its refusals, and browser_status naming the
active browser."""

import json
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation, ToolProgress
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.prompts.browser_tools import BROWSER_OPEN_DESCRIPTION_CHROME
from onyx.tools.interface import Tool
from onyx.tools.models import CodeModeExposure, ToolContext
from onyx.tools.ordering import tool_order
from onyx.tools.tool_implementations.code_mode.shapes import (
    CLAUDE_CODE_MODE,
    OPENAI_CODE_MODE,
    CodeModeShape,
)
from onyx.tools.tool_implementations.code_mode.stubs import build_tool_stubs
from onyx.tools.tool_implementations.connectors.models import OpenedConnectRequests
from onyx.tools.tool_implementations.question.models import (
    ToolQuestion,
    ToolQuestionOption,
)
from onyx.tools.tool_implementations.sandbox.browser_switch_tool import (
    BrowserSwitchTool,
)
from onyx.tools.tool_implementations.sandbox.browser_tools import (
    BrowserBackend,
    BrowserStatusTool,
    build_browser_tools,
)
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget

SWITCH_TOOL = "onyx.tools.tool_implementations.sandbox.browser_switch_tool"


class _Backend(BrowserBackend):
    def __init__(self, target: BrowserTarget, result: dict[str, JsonValue]) -> None:
        self.target = target
        self._result = result

    def call(
        self,
        method: str,  # noqa: ARG002
        params: dict[str, JsonValue],  # noqa: ARG002
        *,
        timeout_seconds: float,  # noqa: ARG002
    ) -> dict[str, JsonValue]:
        return self._result


def _invocation(
    arguments: dict[str, JsonValue],
    updates: list[ToolProgress],
    *,
    run_id: str | None = "7",
    call_id: str = "call_1",
    in_program: bool = False,
) -> ToolInvocation:
    return ToolInvocation(
        call_id=call_id,
        arguments=arguments,
        cancellation=CancellationSignal(),
        update=updates.append,
        run_id=run_id,
        in_program=in_program,
    )


def _run(tool: Tool, invocation: ToolInvocation) -> ToolResult:
    result = tool.run(invocation, ToolContext())
    assert isinstance(result, ToolResult)
    return result


@pytest.mark.parametrize(
    ("family", "code_mode"),
    [
        (ToolFamily.OPENAI, OPENAI_CODE_MODE),
        (ToolFamily.CLAUDE, CLAUDE_CODE_MODE),
    ],
)
def test_both_families_get_a_deferred_strict_browser_switch(
    family: ToolFamily, code_mode: CodeModeShape
) -> None:
    del family
    tool = BrowserSwitchTool(uuid4(), BrowserTarget.SANDBOX)
    assert tool.code_mode_exposure is CodeModeExposure.DEFERRED
    definition = tool.tool_definition()
    assert definition.name == "browser_switch"
    properties = definition.parameters["properties"]
    assert isinstance(properties, dict)
    assert set(properties) == {"browser", "reason"}
    assert definition.parameters["required"] == ["browser", "reason"]
    stubs = build_tool_stubs(code_mode, [tool])
    assert list(stubs.functions) == ["browser_switch"]
    [namespace] = stubs.deferred_namespaces
    assert namespace.name == "browser"


def test_it_sorts_with_the_browser_tools() -> None:
    backend = _Backend(BrowserTarget.SANDBOX, {})
    tools = [*build_browser_tools(backend), BrowserSwitchTool(uuid4(), None)]
    ranks = {tool_order(tool)[0] for tool in tools}
    assert len(ranks) == 1


def test_a_call_opens_a_card_and_tells_the_model_to_end_its_turn() -> None:
    chat_session_id = uuid4()
    question = ToolQuestion(
        id="browser_switch",
        header="Browser",
        question="The page needs your login.",
        options=[ToolQuestionOption(label="Switch", description="Use chrome.")],
    )
    updates: list[ToolProgress] = []
    db_session = MagicMock()
    with (
        patch(f"{SWITCH_TOOL}.get_session_with_current_tenant") as session_factory,
        patch(
            f"{SWITCH_TOOL}.offer_browser_switch__no_commit",
            return_value=({"req-1": question}, ["old-1"]),
        ) as offer,
    ):
        session_factory.return_value.__enter__.return_value = db_session
        result = _run(
            BrowserSwitchTool(chat_session_id, BrowserTarget.SANDBOX),
            _invocation(
                {"browser": "chrome", "reason": "The page needs your login."}, updates
            ),
        )

    offer.assert_called_once_with(
        db_session,
        chat_session_id=chat_session_id,
        response_id=7,
        tool_call_id="call_1",
        browser=BrowserTarget.CHROME,
        reason="The page needs your login.",
    )
    db_session.commit.assert_called_once()
    [progress] = updates
    assert isinstance(progress.details, OpenedConnectRequests)
    assert progress.details.requests == {"req-1": question}
    assert progress.details.superseded == ["old-1"]
    assert progress.details.tool_call_id == "call_1"
    assert not result.is_error
    content = json.loads(result.content)
    assert content["status"] == "asked"
    assert content["browser"] == "chrome"
    assert "End your turn now" in content["message"]


def test_a_programs_call_shows_its_card_on_the_program_call() -> None:
    updates: list[ToolProgress] = []
    with (
        patch(f"{SWITCH_TOOL}.get_session_with_current_tenant"),
        patch(
            f"{SWITCH_TOOL}.offer_browser_switch__no_commit", return_value=({}, [])
        ) as offer,
    ):
        _run(
            BrowserSwitchTool(uuid4(), BrowserTarget.CHROME),
            _invocation(
                {"browser": "sandbox", "reason": "Keep it out of your Chrome."},
                updates,
                call_id="call_9:2",
                in_program=True,
            ),
        )
    assert offer.call_args.kwargs["tool_call_id"] == "call_9"
    details = updates[0].details
    assert isinstance(details, OpenedConnectRequests)
    assert details.tool_call_id == "call_9"


def test_it_refuses_the_browser_that_the_chat_already_uses() -> None:
    updates: list[ToolProgress] = []
    with patch(f"{SWITCH_TOOL}.offer_browser_switch__no_commit") as offer:
        result = _run(
            BrowserSwitchTool(uuid4(), BrowserTarget.CHROME),
            _invocation({"browser": "chrome", "reason": "Same."}, updates),
        )
    assert result.is_error
    assert "already uses the chrome browser" in result.content
    offer.assert_not_called()
    assert updates == []


def test_it_opens_no_card_outside_a_run() -> None:
    with patch(f"{SWITCH_TOOL}.offer_browser_switch__no_commit") as offer:
        result = _run(
            BrowserSwitchTool(uuid4(), BrowserTarget.SANDBOX),
            _invocation({"browser": "chrome", "reason": "Login."}, [], run_id=None),
        )
    assert result.is_error
    offer.assert_not_called()


def test_it_rejects_an_unknown_browser_and_an_empty_reason() -> None:
    tool = BrowserSwitchTool(uuid4(), BrowserTarget.SANDBOX)
    with patch(f"{SWITCH_TOOL}.offer_browser_switch__no_commit") as offer:
        bad: list[dict[str, JsonValue]] = [
            {"browser": "firefox", "reason": "x"},
            {"browser": "chrome", "reason": ""},
        ]
        for arguments in bad:
            result = _run(tool, _invocation(arguments, []))
            assert result.is_error
            assert "Invalid tool arguments" in result.content
    offer.assert_not_called()


@pytest.mark.parametrize("target", list(BrowserTarget))
def test_browser_status_reports_the_active_browser(target: BrowserTarget) -> None:
    tool = BrowserStatusTool(_Backend(target, {"tabs": [], "current": None}))
    result = _run(tool, _invocation({}, []))
    assert json.loads(result.content) == {
        "browser": target.value,
        "tabs": [],
        "current": None,
    }
    assert "`browser`" in tool.description


def test_the_chrome_guidance_does_not_send_a_refused_site_to_another_browser() -> None:
    assert "to get around the refusal" in BROWSER_OPEN_DESCRIPTION_CHROME
    assert "chrome://" in BROWSER_OPEN_DESCRIPTION_CHROME
