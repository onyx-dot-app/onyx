import json
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.server.features.sandbox.harness_base import (
    HarnessSandbox,
    HarnessSandboxError,
)
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    session_workspace,
)
from onyx.tools.models import ToolCallException, ToolContext
from onyx.tools.tool_implementations.sandbox.browser_tools import (
    BROWSER_RESULT_MAX_CHARS,
    BROWSER_TOOLS,
    BrowserActTool,
    BrowserEvaluateTool,
    BrowserNavigateTool,
    BrowserOpenTool,
    BrowserSnapshotTool,
    BrowserStatusTool,
    BrowserSwitchTool,
    BrowserWaitForTool,
    SandboxBrowser,
    browser_tools_for,
)
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_SHAPES
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn


def _turn(result: dict[str, JsonValue] | Exception) -> tuple[MagicMock, MagicMock]:
    ref = HarnessSandboxRef(tenant_id="public", sandbox_id=uuid4(), session_id=uuid4())
    sandbox = MagicMock(spec=HarnessSandbox)
    if isinstance(result, Exception):
        sandbox.browser_call.side_effect = result
    else:
        sandbox.browser_call.return_value = result
    turn = MagicMock(spec=SandboxTurn)
    turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]
    turn.start_call.return_value = ref
    turn.sandbox = sandbox
    return turn, sandbox


def _invocation(arguments: dict[str, JsonValue]) -> ToolInvocation:
    return ToolInvocation(
        call_id="call",
        arguments=arguments,
        cancellation=CancellationSignal(),
        update=lambda _progress: None,
    )


def _mock_turn(family: ToolFamily) -> MagicMock:
    turn = MagicMock(spec=SandboxTurn)
    turn.vm_chat_files = []
    turn.shell = SHELL_SHAPES[family]
    return turn


def test_the_browser_tools_have_unique_names_and_chrome_runs_no_scripts() -> None:
    names = [tool.NAME for tool in BROWSER_TOOLS]
    assert len(names) == len(set(names))
    assert "browser_open" in names
    assert set(browser_tools_for(BrowserTarget.SANDBOX)) == set(BROWSER_TOOLS)
    chrome = {tool.NAME for tool in browser_tools_for(BrowserTarget.CHROME)}
    assert chrome == set(names) - {"browser_evaluate"}
    assert "user's Chrome" in BrowserOpenTool.describe_for(BrowserTarget.CHROME)


def test_every_browser_tool_has_a_strict_definition_and_browser_open_guides_use() -> (
    None
):
    turn = _mock_turn(ToolFamily.OPENAI)
    for tool in BROWSER_TOOLS:
        definition = tool(SandboxBrowser(turn)).tool_definition()
        assert definition.name == tool.NAME
    description = BrowserOpenTool(SandboxBrowser(turn)).description
    assert "take control" in description
    assert "`new_tab` true" in description
    assert "sign in" in description


def test_act_uploads_copies_that_the_daemon_staged_from_session_paths() -> None:
    """The browser user cannot read the chat's files, so an upload sends the
    service the copies that the daemon made for it."""
    turn, sandbox = _turn({"tab": {"id": "t1"}})
    ref = turn.start_call.return_value
    staged = [
        "/run/onyx-browser/uploads/s/0/a.pdf",
        "/run/onyx-browser/uploads/s/1/c.png",
    ]
    sandbox.browser_stage_upload.return_value = staged
    result = BrowserActTool(SandboxBrowser(turn))._run(
        _invocation(
            {
                "action": "upload",
                "ref": "e2_5",
                "paths": [f"{session_workspace(ref.session_id)}/a.pdf", "b/c.png"],
                "modifiers": None,
                "timeout_ms": 30_000,
            }
        ),
        MagicMock(),
    )

    sandbox.browser_stage_upload.assert_called_once()
    stage_args, _ = sandbox.browser_stage_upload.call_args
    assert stage_args == (ref, ["a.pdf", "b/c.png"])
    sandbox.browser_call.assert_called_once()
    args, kwargs = sandbox.browser_call.call_args
    assert args == (
        ref,
        "act",
        {
            "action": "upload",
            "ref": "e2_5",
            "paths": staged,
            "timeoutMs": 30_000,
        },
    )
    assert kwargs["timeout_seconds"] > 30
    assert result.content == '{"tab":{"id":"t1"}}'


def test_an_upload_of_no_files_clears_the_input_without_staging() -> None:
    turn, sandbox = _turn({"tab": {"id": "t1"}})
    BrowserActTool(SandboxBrowser(turn))._run(
        _invocation(
            {
                "action": "upload",
                "ref": "e2_5",
                "paths": [],
                "modifiers": None,
                "timeout_ms": 30_000,
            }
        ),
        MagicMock(),
    )

    sandbox.browser_stage_upload.assert_not_called()
    args, _ = sandbox.browser_call.call_args
    assert args[2]["paths"] == []


@pytest.mark.parametrize("timeout_ms", [0, 60_001])
def test_a_timeout_out_of_range_is_a_tool_error(timeout_ms: int) -> None:
    turn, sandbox = _turn({})
    with pytest.raises(ToolCallException) as refused:
        BrowserWaitForTool(SandboxBrowser(turn))._run(
            _invocation({"text": "Done", "timeout_ms": timeout_ms}), MagicMock()
        )
    assert "timeout_ms" in refused.value.llm_facing_message
    sandbox.browser_call.assert_not_called()


def test_open_and_snapshot_map_their_arguments() -> None:
    turn, sandbox = _turn({"tab": {"id": "t2"}})
    BrowserOpenTool(SandboxBrowser(turn))._run(
        _invocation({"url": "example.com", "new_tab": True}), MagicMock()
    )
    assert sandbox.browser_call.call_args.args[1:] == (
        "open",
        {"url": "example.com", "newTab": True},
    )

    turn, sandbox = _turn({"tab": {"id": "t2"}, "text": "Title: Example\n- link"})
    result = BrowserSnapshotTool(SandboxBrowser(turn))._run(
        _invocation({}), MagicMock()
    )
    assert result.content == '{"tab":{"id":"t2"}}\nTitle: Example\n- link'


def test_a_screenshot_goes_to_the_chat_folder_through_the_daemon() -> None:
    turn, sandbox = _turn(
        {"tab": {"id": "t2"}, "text": "Title: Example", "screenshot": "iVBORw0K"}
    )
    result = BrowserSnapshotTool(SandboxBrowser(turn))._run(
        _invocation({"screenshot_path": "shots/page.png"}), MagicMock()
    )
    assert sandbox.browser_call.call_args.args[1:] == ("snapshot", {"screenshot": True})
    _, path, data = sandbox.write_file.call_args.args
    assert (path, data) == ("shots/page.png", b"\x89PNG\r\n")
    # The write stays inside the call's time.
    write_timeout = sandbox.write_file.call_args.kwargs["timeout_seconds"]
    timeout = sandbox.browser_call.call_args.kwargs["timeout_seconds"]
    assert write_timeout == timeout
    assert result.content == '{"tab":{"id":"t2"}}\nTitle: Example'

    turn, sandbox = _turn({"tab": {"id": "t2"}, "text": "Title: Example"})
    with pytest.raises(ToolCallException):
        BrowserSnapshotTool(SandboxBrowser(turn))._run(
            _invocation({"screenshot_path": "page.png"}), MagicMock()
        )
    sandbox.write_file.assert_not_called()

    # A bad path takes no snapshot, which would replace the tab's refs.
    turn, sandbox = _turn({"tab": {"id": "t2"}, "text": "Title: Example"})
    with pytest.raises(ToolCallException):
        BrowserSnapshotTool(SandboxBrowser(turn))._run(
            _invocation({"screenshot_path": "../out.png"}), MagicMock()
        )
    sandbox.browser_call.assert_not_called()


def test_evaluate_keeps_its_description_from_the_service() -> None:
    turn, sandbox = _turn({"tab": {"id": "t2"}, "value": 3})
    result = BrowserEvaluateTool(SandboxBrowser(turn))._run(
        _invocation({"description": "Count the links", "expression": "links()"}),
        MagicMock(),
    )
    assert sandbox.browser_call.call_args.args[1:] == (
        "evaluate",
        {"expression": "links()", "timeoutMs": 15_000},
    )
    assert result.content == '{"tab":{"id":"t2"},"value":3}'

    turn, sandbox = _turn({})
    with pytest.raises(ToolCallException) as refused:
        BrowserEvaluateTool(SandboxBrowser(turn))._run(
            _invocation({"expression": "links()"}), MagicMock()
        )
    assert "description" in refused.value.llm_facing_message
    sandbox.browser_call.assert_not_called()


def test_a_cut_result_keeps_its_full_text_for_the_sandbox_spill() -> None:
    text = "x" * BROWSER_RESULT_MAX_CHARS
    turn, _ = _turn({"tab": {"id": "t2"}, "text": text})
    result = BrowserSnapshotTool(SandboxBrowser(turn))._run(
        _invocation({}), MagicMock()
    )
    full = '{"tab":{"id":"t2"}}\n' + text
    assert result.full_value == full
    assert result.content.startswith(full[:BROWSER_RESULT_MAX_CHARS])
    assert result.content != full

    turn, _ = _turn({"tab": {"id": "t2"}, "text": "short"})
    result = BrowserSnapshotTool(SandboxBrowser(turn))._run(
        _invocation({}), MagicMock()
    )
    assert result.full_value is None


def test_a_refused_call_and_bad_arguments_become_tool_errors() -> None:
    message = "A human controls this tab. Open a new tab."
    turn, _ = _turn(HarnessSandboxError(message))
    with pytest.raises(ToolCallException) as raised:
        BrowserActTool(SandboxBrowser(turn))._run(
            _invocation({"action": "click", "ref": "e1_1"}), MagicMock()
        )
    assert raised.value.llm_facing_message == message

    turn, sandbox = _turn({})
    with pytest.raises(ToolCallException):
        BrowserNavigateTool(SandboxBrowser(turn))._run(
            _invocation({"url": "a.com", "history": "back"}), MagicMock()
        )
    with pytest.raises(ToolCallException):
        BrowserActTool(SandboxBrowser(turn))._run(
            _invocation({"action": "upload", "paths": ["../escape.txt"]}), MagicMock()
        )
    sandbox.browser_call.assert_not_called()


@pytest.mark.parametrize(
    ("browser", "reason", "error"),
    [
        ("sandbox", "Stay here", "already uses"),
        ("chrome", "Login", "Only a chat turn"),
        ("firefox", "Login", "Invalid tool arguments"),
        ("chrome", "", "Invalid tool arguments"),
    ],
)
def test_invalid_switch_opens_no_card(browser: str, reason: str, error: str) -> None:
    tool = BrowserSwitchTool(uuid4(), BrowserTarget.SANDBOX)
    result = tool.run(
        _invocation({"browser": browser, "reason": reason}), ToolContext()
    )
    assert isinstance(result, ToolResult) and result.is_error
    assert error in result.content


@pytest.mark.parametrize("target", list(BrowserTarget))
def test_status_names_the_active_browser(target: BrowserTarget) -> None:
    turn, _ = _turn({"tabs": []})
    backend = SandboxBrowser(turn)
    backend.target = target
    result = BrowserStatusTool(backend)._run(_invocation({}), ToolContext())
    assert json.loads(result.content) == {"browser": target.value, "tabs": []}
