from collections.abc import Iterator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.agents.tools import ToolInvocation
from onyx.browser_extension.relay import ChromeBrowser
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.server.features.sandbox.harness_base import (
    HarnessSandbox,
    HarnessSandboxError,
)
from onyx.server.features.sandbox.models import (
    HarnessSandboxRef,
    session_workspace,
)
from onyx.tools.models import ToolCallException
from onyx.tools.tool_implementations.sandbox.browser_tools import (
    BROWSER_RESULT_MAX_CHARS,
    BROWSER_TOOLS,
    CHROME_SITE_APPROVAL,
    SANDBOX_SITE_APPROVAL,
    BrowserActTool,
    BrowserEvaluateTool,
    BrowserNavigateTool,
    BrowserOpenTool,
    BrowserSnapshotTool,
    BrowserWaitForTool,
    SandboxBrowser,
    browser_tools_for,
)
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_SHAPES
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from tests.unit.fakes import FakeCache

_TOOLS = "onyx.tools.tool_implementations.sandbox.browser_tools"
_SITES = "onyx.tools.tool_implementations.sandbox.browser_sites"


def _turn(
    result: dict[str, JsonValue] | Exception,
    status: dict[str, JsonValue] | None = None,
) -> tuple[MagicMock, MagicMock]:
    """A turn whose browser gives `result` to each call, and `status` (by
    default a browser that checks sites) to a status call."""
    ref = HarnessSandboxRef(tenant_id="public", sandbox_id=uuid4(), session_id=uuid4())
    sandbox = MagicMock(spec=HarnessSandbox)

    def browser_call(
        _ref: HarnessSandboxRef,
        method: str,
        _params: dict[str, JsonValue],
        *,
        timeout_seconds: float,  # noqa: ARG001
    ) -> dict[str, JsonValue]:
        if method == "status":
            return status if status is not None else {"checksSites": True}
        if isinstance(result, Exception):
            raise result
        return result

    sandbox.browser_call.side_effect = browser_call
    sandbox.browser_running.return_value = False
    turn = MagicMock(spec=SandboxTurn)
    turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]
    turn.tenant_id = "public"
    turn.chat_session_id = ref.session_id
    turn.start_call.return_value = ref
    turn.sandbox = sandbox
    return turn, sandbox


@pytest.fixture(autouse=True)
def site_approvals() -> Iterator[tuple[FakeCache, set[str]]]:
    """The tenant cache, and the sites that the chat approved."""
    cache = FakeCache()
    approved: set[str] = set()

    def session_origins(_tenant: str, _chat: object, prefix: str) -> set[str]:
        assert prefix == "onyx:browser.site:"
        return set(approved)

    with (
        patch(f"{_TOOLS}.get_cache_backend", return_value=cache),
        patch(f"{_SITES}.session_origins", side_effect=session_origins),
    ):
        yield cache, approved


def _invocation(
    arguments: dict[str, JsonValue], *, run_id: str = "run", call_id: str = "call"
) -> ToolInvocation:
    return ToolInvocation(
        run_id=run_id,
        call_id=call_id,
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
        definition = tool(SandboxBrowser(turn, response_id=1)).tool_definition()
        assert definition.name == tool.NAME
    description = BrowserOpenTool(SandboxBrowser(turn, response_id=1)).description
    assert "take control" in description
    assert "`new_tab` true" in description
    assert "sign in" in description


def test_act_sends_the_service_params_with_session_paths() -> None:
    turn, sandbox = _turn({"tab": {"id": "t1"}})
    ref = turn.start_call.return_value
    result = BrowserActTool(SandboxBrowser(turn, response_id=1))._run(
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

    assert [call.args[1] for call in sandbox.browser_call.call_args_list] == [
        "status",
        "act",
    ]
    args, kwargs = sandbox.browser_call.call_args
    assert args == (
        ref,
        "act",
        {
            "action": "upload",
            "ref": "e2_5",
            "paths": ["a.pdf", "b/c.png"],
            "timeoutMs": 30_000,
            "origins": [],
        },
    )
    assert kwargs["timeout_seconds"] > 30
    assert result.content == '{"tab":{"id":"t1"}}'


@pytest.mark.parametrize("timeout_ms", [0, 60_001])
def test_a_timeout_out_of_range_is_a_tool_error(timeout_ms: int) -> None:
    turn, sandbox = _turn({})
    with pytest.raises(ToolCallException) as refused:
        BrowserWaitForTool(SandboxBrowser(turn, response_id=1))._run(
            _invocation({"text": "Done", "timeout_ms": timeout_ms}), MagicMock()
        )
    assert "timeout_ms" in refused.value.llm_facing_message
    sandbox.browser_call.assert_not_called()


def test_open_and_snapshot_map_their_arguments(
    site_approvals: tuple[FakeCache, set[str]],
) -> None:
    _cache, approved = site_approvals
    approved.add("https://example.com")
    turn, sandbox = _turn({"tab": {"id": "t2"}})
    BrowserOpenTool(SandboxBrowser(turn, response_id=1))._run(
        _invocation({"url": "example.com", "new_tab": True}), MagicMock()
    )
    assert sandbox.browser_call.call_args.args[1:] == (
        "open",
        {"url": "example.com", "newTab": True, "origins": ["https://example.com"]},
    )

    turn, sandbox = _turn({"tab": {"id": "t2"}, "text": "Title: Example\n- link"})
    result = BrowserSnapshotTool(SandboxBrowser(turn, response_id=1))._run(
        _invocation({}), MagicMock()
    )
    assert result.content == '{"tab":{"id":"t2"}}\nTitle: Example\n- link'


def test_a_screenshot_goes_to_the_chat_folder_through_the_daemon() -> None:
    png = b"\x89PNG\r\n"
    turn, sandbox = _turn(
        {"tab": {"id": "t2"}, "text": "Title: Example", "screenshot": "iVBORw0K"}
    )
    result = BrowserSnapshotTool(SandboxBrowser(turn, response_id=1))._run(
        _invocation({"screenshot_path": "shots/page.png"}), MagicMock()
    )
    method, sent = sandbox.browser_call.call_args.args[1:]
    assert (method, sent["screenshot"], "screenshotPath" in sent) == (
        "snapshot",
        True,
        False,
    )
    ref, path, data = sandbox.write_file.call_args.args
    assert (path, data) == ("shots/page.png", png)
    assert result.content == '{"tab":{"id":"t2"}}\nTitle: Example'

    turn, sandbox = _turn({"tab": {"id": "t2"}, "text": "Title: Example"})
    with pytest.raises(ToolCallException):
        BrowserSnapshotTool(SandboxBrowser(turn, response_id=1))._run(
            _invocation({"screenshot_path": "page.png"}), MagicMock()
        )
    sandbox.write_file.assert_not_called()

    # A bad path takes no snapshot, which would replace the tab's refs.
    turn, sandbox = _turn({"tab": {"id": "t2"}, "text": "Title: Example"})
    with pytest.raises(ToolCallException):
        BrowserSnapshotTool(SandboxBrowser(turn, response_id=1))._run(
            _invocation({"screenshot_path": "../out.png"}), MagicMock()
        )
    assert all(call.args[1] == "status" for call in sandbox.browser_call.call_args_list)


def test_evaluate_keeps_its_description_from_the_service() -> None:
    turn, sandbox = _turn({"tab": {"id": "t2"}, "value": 3})
    result = BrowserEvaluateTool(SandboxBrowser(turn, response_id=1))._run(
        _invocation({"description": "Count the links", "expression": "links()"}),
        MagicMock(),
    )
    assert sandbox.browser_call.call_args.args[1:] == (
        "evaluate",
        {"expression": "links()", "timeoutMs": 15_000, "origins": []},
    )
    assert result.content == '{"tab":{"id":"t2"},"value":3}'

    turn, sandbox = _turn({})
    with pytest.raises(ToolCallException) as refused:
        BrowserEvaluateTool(SandboxBrowser(turn, response_id=1))._run(
            _invocation({"expression": "links()"}), MagicMock()
        )
    assert "description" in refused.value.llm_facing_message
    sandbox.browser_call.assert_not_called()


def test_a_cut_result_keeps_its_full_text_for_the_sandbox_spill() -> None:
    text = "x" * BROWSER_RESULT_MAX_CHARS
    turn, _ = _turn({"tab": {"id": "t2"}, "text": text})
    result = BrowserSnapshotTool(SandboxBrowser(turn, response_id=1))._run(
        _invocation({}), MagicMock()
    )
    full = '{"tab":{"id":"t2"}}\n' + text
    assert result.full_value == full
    assert result.content.startswith(full[:BROWSER_RESULT_MAX_CHARS])
    assert result.content != full

    turn, _ = _turn({"tab": {"id": "t2"}, "text": "short"})
    result = BrowserSnapshotTool(SandboxBrowser(turn, response_id=1))._run(
        _invocation({}), MagicMock()
    )
    assert result.full_value is None


def test_a_refused_call_and_bad_arguments_become_tool_errors() -> None:
    message = "A human controls this tab. Open a new tab."
    turn, sandbox = _turn(HarnessSandboxError(message))
    with pytest.raises(ToolCallException) as raised:
        BrowserActTool(SandboxBrowser(turn, response_id=1))._run(
            _invocation({"action": "click", "ref": "e1_1"}), MagicMock()
        )
    assert raised.value.llm_facing_message == message
    assert [call.args[1] for call in sandbox.browser_call.call_args_list] == [
        "status",
        "act",
    ]

    turn, sandbox = _turn({})
    with pytest.raises(ToolCallException):
        BrowserNavigateTool(SandboxBrowser(turn, response_id=1))._run(
            _invocation({"url": "a.com", "history": "back"}), MagicMock()
        )
    with pytest.raises(ToolCallException):
        BrowserActTool(SandboxBrowser(turn, response_id=1))._run(
            _invocation({"action": "upload", "paths": ["../escape.txt"]}), MagicMock()
        )
    assert all(call.args[1] == "status" for call in sandbox.browser_call.call_args_list)


def _status_turn(
    tabs: list[dict[str, JsonValue]], current: str | None
) -> tuple[MagicMock, MagicMock]:
    """A turn whose running browser has `tabs`; other calls return a tab."""
    turn, sandbox = _turn({})
    sandbox.browser_running.return_value = True

    def browser_call(
        _ref: HarnessSandboxRef,
        method: str,
        _params: dict[str, JsonValue],
        *,
        timeout_seconds: float,  # noqa: ARG001
    ) -> dict[str, JsonValue]:
        if method == "status":
            return {"tabs": list(tabs), "current": current, "checksSites": True}
        return {"tab": {"id": "t1"}}

    sandbox.browser_call.side_effect = browser_call
    return turn, sandbox


def _sent_origins(sandbox: MagicMock) -> JsonValue:
    return sandbox.browser_call.call_args.args[2]["origins"]


def test_both_browsers_ask_per_site_with_their_own_scope() -> None:
    sandbox_tool = BrowserActTool(
        SandboxBrowser(_mock_turn(ToolFamily.OPENAI), response_id=1)
    )
    assert sandbox_tool.approval == SANDBOX_SITE_APPROVAL
    chrome_tool = BrowserActTool(
        ChromeBrowser(
            tenant_id="t", user_id=uuid4(), chat_session_id=uuid4(), response_id=1
        )
    )
    assert chrome_tool.approval == CHROME_SITE_APPROVAL
    assert SANDBOX_SITE_APPROVAL.action_id != CHROME_SITE_APPROVAL.action_id


def test_site_approval_follows_the_chrome_origin_rules(
    site_approvals: tuple[FakeCache, set[str]],
) -> None:
    _cache, approved = site_approvals
    turn, sandbox = _status_turn(
        [
            {"id": "t1", "url": "https://mail.example/inbox"},
            {"id": "t2", "url": "about:blank"},
        ],
        "t1",
    )
    browser = SandboxBrowser(turn, response_id=1)

    assert browser.site_approval("status", {}, call_id="call") is None
    assert (
        browser.site_approval("navigate", {"history": "back"}, call_id="call") is None
    )
    assert (
        browser.site_approval("navigate", {"history": "forward"}, call_id="call")
        is None
    )
    sandbox.browser_call.assert_not_called()

    opened = browser.site_approval("open", {"url": "docs.example/a"}, call_id="call")
    assert opened is not None
    assert opened.action_id == "onyx:browser.site:https://docs.example"
    assert opened.display_name == "Use docs.example in the sandbox browser"
    assert opened.payload == {"site": "https://docs.example"}

    # A call on an open tab asks about the site that the tab is on.
    current = browser.site_approval(
        "act", {"action": "click", "ref": "e1_1"}, call_id="call"
    )
    assert current is not None
    assert current.action_id == "onyx:browser.site:https://mail.example"
    assert browser.site_approval("snapshot", {"tab": "t2"}, call_id="call") is None
    assert browser.site_approval("snapshot", {"tab": "t9"}, call_id="call") is None

    approved.add("https://mail.example")
    assert browser.site_approval("snapshot", {}, call_id="call") is None


def test_a_stopped_browser_has_no_tab_to_ask_about() -> None:
    turn, sandbox = _turn({})
    assert (
        SandboxBrowser(turn, response_id=1).site_approval(
            "snapshot", {}, call_id="call"
        )
        is None
    )
    sandbox.browser_call.assert_not_called()


def test_approve_once_allows_the_site_for_its_response_only() -> None:
    turn, sandbox = _status_turn(
        [{"id": "t1", "url": "https://mail.example/inbox"}], "t1"
    )
    browser = SandboxBrowser(turn, response_id=1)
    params: dict[str, JsonValue] = {"tab": "t1"}
    assert browser.site_approval("snapshot", params, call_id="call") is not None

    # The user approved once, so the call runs and passes the site.
    browser.call("snapshot", params, timeout_seconds=5, call_id="call")
    assert _sent_origins(sandbox) == ["https://mail.example"]
    assert (
        browser.site_approval("act", {"action": "click", "ref": "e1_1"}, call_id="call")
        is None
    )

    later = SandboxBrowser(turn, response_id=2)
    assert later.site_approval("snapshot", params, call_id="call") is not None
    later_call = sandbox.browser_call.call_count
    later.call("status", {}, timeout_seconds=5, call_id="call")
    assert "origins" not in sandbox.browser_call.call_args.args[2]
    assert sandbox.browser_call.call_count == later_call + 1


def test_a_chat_approval_passes_the_chat_sites(
    site_approvals: tuple[FakeCache, set[str]],
) -> None:
    _cache, approved = site_approvals
    approved.update({"https://b.example", "https://a.example"})
    turn, sandbox = _status_turn([{"id": "t1", "url": "https://a.example/"}], "t1")
    browser = SandboxBrowser(turn, response_id=1)
    assert browser.site_approval("snapshot", {}, call_id="call") is None
    browser.call("snapshot", {}, timeout_seconds=5, call_id="call")
    assert _sent_origins(sandbox) == ["https://a.example", "https://b.example"]


@pytest.mark.parametrize("check", ["card", "approved", "failed", "other_call"])
def test_a_tab_on_a_site_that_its_check_did_not_see_is_refused(
    check: str, site_approvals: tuple[FakeCache, set[str]]
) -> None:
    """The tab moved after the check, which showed a card, saw an approved
    site, or could not read the tab. With "other_call", an identical call
    of another agent checked the moved tab before the first call ran."""
    _cache, approved = site_approvals
    if check == "approved":
        approved.add("https://mail.example")
    tabs: list[dict[str, JsonValue]] = [{"id": "t1", "url": "https://mail.example/"}]
    turn, sandbox = _status_turn(tabs, "t1")
    status = sandbox.browser_call.side_effect
    if check == "failed":
        sandbox.browser_call.side_effect = HarnessSandboxError("down")
    browser = SandboxBrowser(turn, response_id=1)
    params: dict[str, JsonValue] = {"action": "click", "ref": "e1_1"}
    assert (browser.site_approval("act", params, call_id="call") is None) == (
        check not in ("card", "other_call")
    )

    sandbox.browser_call.side_effect = status
    tabs[0] = {"id": "t1", "url": "https://admin.example/"}
    if check == "other_call":
        assert browser.site_approval("act", params, call_id="child") is not None
    with pytest.raises(ToolCallException) as refused:
        browser.call("act", params, timeout_seconds=5, call_id="call")
    assert "on admin.example" in refused.value.llm_facing_message
    assert all(call.args[1] == "status" for call in sandbox.browser_call.call_args_list)
    # The site did not become allowed.
    assert browser.site_approval("act", params, call_id="call") is not None


def test_a_new_blank_tab_and_a_dialog_ask_about_their_own_sites(
    site_approvals: tuple[FakeCache, set[str]],
) -> None:
    _cache, approved = site_approvals
    approved.add("https://mail.example")
    turn, sandbox = _status_turn(
        [
            {
                "id": "t1",
                "url": "https://mail.example/",
                "dialog": {
                    "type": "alert",
                    "message": "hi",
                    "origin": "https://ads.example",
                },
            }
        ],
        "t1",
    )
    browser = SandboxBrowser(turn, response_id=1)
    assert browser.site_approval("open", {"newTab": True}, call_id="call") is None
    assert browser.site_approval("snapshot", {}, call_id="call") is None
    dialog = browser.site_approval("dialog", {"accept": True}, call_id="call")
    assert dialog is not None
    assert dialog.payload == {"site": "https://ads.example"}


def test_a_turn_that_runs_without_asking_sends_no_site_list() -> None:
    turn, sandbox = _status_turn([{"id": "t1", "url": "https://a.example/"}], "t1")
    browser = SandboxBrowser(turn, response_id=1, guard_sites=False)
    browser.call("navigate", {"history": "back"}, timeout_seconds=5, call_id="call")
    assert "origins" not in sandbox.browser_call.call_args.args[2]


def test_a_call_whose_site_check_is_gone_does_not_allow_the_site() -> None:
    """The check's record expired or the cache lost it, so nothing shows
    which site the user approved."""
    turn, sandbox = _status_turn([{"id": "t1", "url": "https://mail.example/"}], "t1")
    browser = SandboxBrowser(turn, response_id=1)
    with pytest.raises(ToolCallException) as refused:
        browser.call("snapshot", {}, timeout_seconds=5, call_id="call")
    assert "on mail.example" in refused.value.llm_facing_message
    assert all(call.args[1] == "status" for call in sandbox.browser_call.call_args_list)
    assert browser.site_approval("snapshot", {}, call_id="call") is not None


def test_an_older_browser_that_does_not_check_sites_gets_no_guarded_call() -> None:
    turn, sandbox = _turn({}, status={"tabs": [], "current": None})
    browser = SandboxBrowser(turn, response_id=1)
    # No card asks about a site that the browser would not check.
    params: dict[str, JsonValue] = {"url": "https://mail.example/"}
    assert browser.site_approval("open", params, call_id="call") is None
    with pytest.raises(ToolCallException) as refused:
        browser.call("open", params, timeout_seconds=5, call_id="call")
    assert "older" in refused.value.llm_facing_message
    with pytest.raises(ToolCallException) as refused:
        browser.call("open", {"newTab": True}, timeout_seconds=5, call_id="call")
    assert "older" in refused.value.llm_facing_message
    assert all(call.args[1] == "status" for call in sandbox.browser_call.call_args_list)

    # A turn that runs without asking sends no site list, so it needs no check.
    SandboxBrowser(turn, response_id=1, guard_sites=False).call(
        "open", {"newTab": True}, timeout_seconds=5, call_id="call"
    )
    assert sandbox.browser_call.call_args.args[1] == "open"


def test_an_identical_call_of_another_run_keeps_its_own_check() -> None:
    """Call IDs are unique only in their run, and the agents of a response
    share its browser."""
    tabs: list[dict[str, JsonValue]] = [{"id": "t1", "url": "https://mail.example/"}]
    turn, _sandbox = _status_turn(tabs, "t1")
    tool = BrowserActTool(SandboxBrowser(turn, response_id=1))
    arguments: dict[str, JsonValue] = {"action": "click", "ref": "e1_1"}
    assert tool.approval_details_for_call("root", "call_0", arguments) is not None
    tabs[0] = {"id": "t1", "url": "https://admin.example/"}
    assert tool.approval_details_for_call("child", "call_0", arguments) is not None

    # The user approved the root call's card, which showed mail.example.
    with pytest.raises(ToolCallException) as refused:
        tool._run(_invocation(arguments, run_id="root", call_id="call_0"), MagicMock())
    assert "on admin.example" in refused.value.llm_facing_message
