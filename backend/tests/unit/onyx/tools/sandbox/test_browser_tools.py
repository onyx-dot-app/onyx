import json
from threading import Event, Thread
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
from onyx.tools.tool_implementations.code_mode.cells import CodeCells
from onyx.tools.tool_implementations.code_mode.code_mode_tool import CodeModeTool
from onyx.tools.tool_implementations.code_mode.models import SandboxLimits
from onyx.tools.tool_implementations.code_mode.shapes import OPENAI_CODE_MODE
from onyx.tools.tool_implementations.sandbox import browser_tools
from onyx.tools.tool_implementations.sandbox.browser_tools import (
    BROWSER_RESULT_MAX_CHARS,
    BROWSER_TOOLS,
    BrowserActTool,
    BrowserDialogTool,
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
    turn.start_warm_up_call.return_value = ref
    turn.sandbox = sandbox
    return turn, sandbox


def _invocation(
    arguments: dict[str, JsonValue], run_id: str | None = "run"
) -> ToolInvocation:
    return ToolInvocation(
        call_id="call",
        run_id=run_id,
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
        definition = tool(SandboxBrowser(turn, asks_sites=False)).tool_definition()
        assert definition.name == tool.NAME
    description = BrowserOpenTool(SandboxBrowser(turn, asks_sites=False)).description
    assert "take control" in description
    assert "`new_tab` true" in description
    assert "sign in" in description


def test_act_uploads_copies_that_the_daemon_staged_from_session_paths() -> None:
    """The browser user cannot read the chat's files, so an upload sends the
    service the copies that the daemon made for it. The call stages them on
    the instance that serves it: a copy is only on the VM that made it."""
    turn, sandbox = _turn({"tab": {"id": "t1"}})
    ref = turn.start_call.return_value
    result = BrowserActTool(SandboxBrowser(turn, asks_sites=False))._run(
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

    sandbox.browser_stage_upload.assert_not_called()
    sandbox.browser_call.assert_called_once()
    args, kwargs = sandbox.browser_call.call_args
    assert args[:2] == (ref, "act")
    assert args[2]["action"] == "upload"
    assert kwargs["upload_paths"] == ["a.pdf", "b/c.png"]
    assert args[2]["anySite"] is True
    assert kwargs["timeout_seconds"] > 30
    assert result.content == '{"tab":{"id":"t1"}}'


def test_an_upload_of_no_files_clears_the_input_without_staging() -> None:
    turn, sandbox = _turn({"tab": {"id": "t1"}})
    BrowserActTool(SandboxBrowser(turn, asks_sites=False))._run(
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
    args, kwargs = sandbox.browser_call.call_args
    assert args[2]["paths"] == []
    assert kwargs["upload_paths"] is None


@pytest.mark.parametrize("timeout_ms", [0, 60_001])
def test_a_timeout_out_of_range_is_a_tool_error(timeout_ms: int) -> None:
    turn, sandbox = _turn({})
    with pytest.raises(ToolCallException) as refused:
        BrowserWaitForTool(SandboxBrowser(turn, asks_sites=False))._run(
            _invocation({"text": "Done", "timeout_ms": timeout_ms}), MagicMock()
        )
    assert "timeout_ms" in refused.value.llm_facing_message
    sandbox.browser_call.assert_not_called()


def test_open_and_snapshot_map_their_arguments() -> None:
    turn, sandbox = _turn({"tab": {"id": "t2"}})
    BrowserOpenTool(SandboxBrowser(turn, asks_sites=False))._run(
        _invocation({"url": "example.com", "new_tab": True}), MagicMock()
    )
    assert sandbox.browser_call.call_args.args[1:] == (
        "open",
        {"url": "example.com", "newTab": True, "anySite": True},
    )

    turn, sandbox = _turn({"tab": {"id": "t2"}, "text": "Title: Example\n- link"})
    result = BrowserSnapshotTool(SandboxBrowser(turn, asks_sites=False))._run(
        _invocation({}), MagicMock()
    )
    assert result.content == '{"tab":{"id":"t2"}}\nTitle: Example\n- link'


def test_a_screenshot_goes_to_the_chat_folder_through_the_daemon() -> None:
    turn, sandbox = _turn(
        {"tab": {"id": "t2"}, "text": "Title: Example", "screenshot": "iVBORw0K"}
    )
    result = BrowserSnapshotTool(SandboxBrowser(turn, asks_sites=False))._run(
        _invocation({"screenshot_path": "shots/page.png"}), MagicMock()
    )
    assert sandbox.browser_call.call_args.args[1:] == (
        "snapshot",
        {"screenshot": True, "anySite": True},
    )
    _, path, data = sandbox.write_file.call_args.args
    assert (path, data) == ("shots/page.png", b"\x89PNG\r\n")
    # The write stays inside the call's time.
    write_timeout = sandbox.write_file.call_args.kwargs["timeout_seconds"]
    timeout = sandbox.browser_call.call_args.kwargs["timeout_seconds"]
    assert write_timeout == timeout
    assert result.content == '{"tab":{"id":"t2"}}\nTitle: Example'

    turn, sandbox = _turn({"tab": {"id": "t2"}, "text": "Title: Example"})
    with pytest.raises(ToolCallException):
        BrowserSnapshotTool(SandboxBrowser(turn, asks_sites=False))._run(
            _invocation({"screenshot_path": "page.png"}), MagicMock()
        )
    sandbox.write_file.assert_not_called()

    # A bad path takes no snapshot, which would replace the tab's refs.
    turn, sandbox = _turn({"tab": {"id": "t2"}, "text": "Title: Example"})
    with pytest.raises(ToolCallException):
        BrowserSnapshotTool(SandboxBrowser(turn, asks_sites=False))._run(
            _invocation({"screenshot_path": "../out.png"}), MagicMock()
        )
    sandbox.browser_call.assert_not_called()


def test_evaluate_keeps_its_description_from_the_service() -> None:
    turn, sandbox = _turn({"tab": {"id": "t2"}, "value": 3})
    result = BrowserEvaluateTool(SandboxBrowser(turn, asks_sites=False))._run(
        _invocation({"description": "Count the links", "expression": "links()"}),
        MagicMock(),
    )
    assert sandbox.browser_call.call_args.args[1:] == (
        "evaluate",
        {"expression": "links()", "timeoutMs": 15_000, "anySite": True},
    )
    assert result.content == '{"tab":{"id":"t2"},"value":3}'

    turn, sandbox = _turn({})
    with pytest.raises(ToolCallException) as refused:
        BrowserEvaluateTool(SandboxBrowser(turn, asks_sites=False))._run(
            _invocation({"expression": "links()"}), MagicMock()
        )
    assert "description" in refused.value.llm_facing_message
    sandbox.browser_call.assert_not_called()


def test_a_cut_result_keeps_its_full_text_for_the_sandbox_spill() -> None:
    text = "x" * BROWSER_RESULT_MAX_CHARS
    turn, _ = _turn({"tab": {"id": "t2"}, "text": text})
    result = BrowserSnapshotTool(SandboxBrowser(turn, asks_sites=False))._run(
        _invocation({}), MagicMock()
    )
    full = '{"tab":{"id":"t2"}}\n' + text
    assert result.full_value == full
    assert result.content.startswith(full[:BROWSER_RESULT_MAX_CHARS])
    assert result.content != full

    turn, _ = _turn({"tab": {"id": "t2"}, "text": "short"})
    result = BrowserSnapshotTool(SandboxBrowser(turn, asks_sites=False))._run(
        _invocation({}), MagicMock()
    )
    assert result.full_value is None


def test_a_refused_call_and_bad_arguments_become_tool_errors() -> None:
    message = "A human controls this tab. Open a new tab."
    turn, _ = _turn(HarnessSandboxError(message))
    with pytest.raises(ToolCallException) as raised:
        BrowserActTool(SandboxBrowser(turn, asks_sites=False))._run(
            _invocation({"action": "click", "ref": "e1_1"}), MagicMock()
        )
    assert raised.value.llm_facing_message == message

    turn, sandbox = _turn({})
    with pytest.raises(ToolCallException):
        BrowserNavigateTool(SandboxBrowser(turn, asks_sites=False))._run(
            _invocation({"url": "a.com", "history": "back"}), MagicMock()
        )
    with pytest.raises(ToolCallException):
        BrowserActTool(SandboxBrowser(turn, asks_sites=False))._run(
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
        _invocation({"browser": browser, "reason": reason}, run_id=None),
        ToolContext(),
    )
    assert isinstance(result, ToolResult) and result.is_error
    assert error in result.content


@pytest.mark.parametrize("target", list(BrowserTarget))
def test_status_names_the_active_browser(target: BrowserTarget) -> None:
    turn, _ = _turn({"tabs": []})
    backend = SandboxBrowser(turn, asks_sites=False)
    backend.target = target
    result = BrowserStatusTool(backend)._run(_invocation({}), ToolContext())
    assert json.loads(result.content) == {"browser": target.value, "tabs": []}


class _FakeService:
    """The browser service's site rules: `site` names the target's origin and
    reports the takeover flag, and a call with `origins` refuses a tab on
    another site, also after it opens a page. After a takeover, a call needs
    `origins` or `anySite`."""

    def __init__(self, url: str) -> None:
        self.signed_in = False
        self.url = url
        # The page that back goes to.
        self.back_url = url
        self.calls: list[tuple[str, dict[str, JsonValue]]] = []

    def __call__(
        self,
        ref: HarnessSandboxRef,  # noqa: ARG002
        method: str,
        params: dict[str, JsonValue],
        *,
        timeout_seconds: float,  # noqa: ARG002
        upload_paths: list[str] | None = None,  # noqa: ARG002
    ) -> dict[str, JsonValue]:
        self.calls.append((method, params))
        if method == "site":
            url = params.get("url", self.back_url if "history" in params else self.url)
            return {"signedIn": self.signed_in, "origin": _origin(str(url))}
        if method == "open":
            self.url = str(params["url"])
        origins = params.get("origins")
        if self.signed_in and origins is None and params.get("anySite") is not True:
            raise HarnessSandboxError("The user took control of the browser")
        if isinstance(origins, list) and _origin(self.url) not in origins:
            raise HarnessSandboxError("The tab is on a site that this chat may not use")
        return {"tab": {"id": "t1", "url": self.url}}


def _origin(url: str) -> str:
    return "/".join(url.split("/")[:3])


class _FakeCache:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}

    def set(self, key: str, value: str, ex: int) -> None:  # noqa: ARG002
        self.values[key] = value.encode()

    def get(self, key: str) -> bytes | None:
        return self.values.get(key)

    def delete(self, key: str) -> None:
        self.values.pop(key, None)


def test_the_sandbox_browser_asks_per_site_only_after_a_takeover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _FakeService("https://mail.example/inbox")
    turn, sandbox = _turn({})
    sandbox.browser_call.side_effect = service
    turn.tenant_id = "public"
    turn.chat_session_id = uuid4()
    granted: set[str] = set()
    cache = _FakeCache()
    monkeypatch.setattr(browser_tools, "granted_sites", lambda *_args: set(granted))
    monkeypatch.setattr(browser_tools, "get_cache_backend", lambda **_kw: cache)
    browser = SandboxBrowser(turn, asks_sites=True)
    snapshot = BrowserSnapshotTool(browser)
    act = BrowserActTool(browser)
    click: dict[str, JsonValue] = {"action": "click", "ref": "e1"}

    # Before a takeover, no call asks and the service gets no site list.
    assert snapshot.approval_details({}, run_id="run", call_id="call") is None
    snapshot._run(_invocation({}), MagicMock())
    assert "origins" not in service.calls[-1][1]

    # A check from before a takeover does not let the call run after it.
    assert act.approval_details(click, run_id="run", call_id="call") is None
    service.signed_in = True
    with pytest.raises(ToolCallException):
        act._run(_invocation(click), MagicMock())

    # A turn that does not ask runs any site, also after a takeover.
    BrowserActTool(SandboxBrowser(turn, asks_sites=False))._run(
        _invocation(click), MagicMock()
    )
    assert service.calls[-1][1]["anySite"] is True

    # After a takeover, a call on a site that the chat has not approved asks.
    service.signed_in = True
    card = act.approval_details(click, run_id="run", call_id="call")
    assert card is not None
    assert card.builtin_action == "onyx:browser.site:https://mail.example"
    assert card.display_name == "Sandbox browser actions on mail.example"
    assert card.payload == {"site": "https://mail.example"}

    docs = BrowserOpenTool(browser).approval_details(
        {"url": "https://docs.example/a"}, run_id="run", call_id="call"
    )
    assert docs is not None
    assert docs.builtin_action == "onyx:browser.site:https://docs.example"

    # A rejected card runs nothing, so the site stays unapproved and asks again.
    assert act.approval_details(click, run_id="run", call_id="call") is not None

    # An approved call runs with that site.
    act._run(_invocation(click), MagicMock())
    assert service.calls[-1][1]["origins"] == ["https://mail.example"]

    # "Approve for this chat" asks no more.
    granted.add("https://mail.example")
    assert act.approval_details(click, run_id="run", call_id="call") is None

    # A tab that moves to another site while the approval waits is refused.
    service.url = "https://bank.example/home"
    assert act.approval_details(click, run_id="run", call_id="call") is not None
    service.url = "https://evil.example/"
    with pytest.raises(ToolCallException):
        act._run(_invocation(click), MagicMock())
    assert service.calls[-1][1]["origins"] == [
        "https://bank.example",
        "https://mail.example",
    ]

    # A call that no check recorded does not run.
    cache.values.clear()
    with pytest.raises(ToolCallException):
        act._run(_invocation(click), MagicMock())


def test_a_site_check_belongs_to_one_tool_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two runs of a chat make the same call, with the same provider call ID.
    The approval of one call does not let it use the site that the check of
    the other call found."""
    service = _FakeService("https://mail.example/inbox")
    service.signed_in = True
    turn, sandbox = _turn({})
    sandbox.browser_call.side_effect = service
    turn.tenant_id = "public"
    turn.chat_session_id = uuid4()
    cache = _FakeCache()
    monkeypatch.setattr(browser_tools, "granted_sites", lambda *_args: set())
    monkeypatch.setattr(browser_tools, "get_cache_backend", lambda **_kw: cache)
    act = BrowserActTool(SandboxBrowser(turn, asks_sites=True))
    click: dict[str, JsonValue] = {"action": "click", "ref": "e1"}

    mail = act.approval_details(click, run_id="1", call_id="call")
    assert mail is not None
    assert mail.payload == {"site": "https://mail.example"}
    # The tab moves, and the other run's card asks about the new site. The
    # user does not approve that card.
    service.url = "https://bank.example/home"
    bank = act.approval_details(click, run_id="2", call_id="call")
    assert bank is not None
    assert bank.payload == {"site": "https://bank.example"}

    # The user approves the first card: that call may use mail.example only.
    with pytest.raises(ToolCallException):
        act._run(_invocation(click, run_id="1"), MagicMock())
    assert service.calls[-1] == (
        "act",
        {**click, "timeoutMs": 15_000, "origins": ["https://mail.example"]},
    )

    # A call that no check recorded sends nothing to the browser.
    sent = len(service.calls)
    with pytest.raises(ToolCallException):
        act._run(_invocation(click, run_id="3"), MagicMock())
    assert len(service.calls) == sent


def test_a_failed_site_check_gives_the_call_the_sandbox_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An older image cannot answer the check: the call refuses with the
    sandbox's message, which says that a restart updates it."""
    turn, sandbox = _turn({})
    methods: list[str] = []

    def older_service(
        ref: HarnessSandboxRef,  # noqa: ARG001
        method: str,
        params: dict[str, JsonValue],  # noqa: ARG001
        *,
        timeout_seconds: float,  # noqa: ARG001
    ) -> dict[str, JsonValue]:
        methods.append(method)
        if method == "site":
            raise HarnessSandboxError("This sandbox runs an older image")
        return {"tab": {"id": "t1"}}

    sandbox.browser_call.side_effect = older_service
    turn.tenant_id = "public"
    turn.chat_session_id = uuid4()
    cache = _FakeCache()
    monkeypatch.setattr(browser_tools, "granted_sites", lambda *_args: set())
    monkeypatch.setattr(browser_tools, "get_cache_backend", lambda **_kw: cache)
    snapshot = BrowserSnapshotTool(SandboxBrowser(turn, asks_sites=True))

    assert snapshot.approval_details({}, run_id="run", call_id="call") is None
    with pytest.raises(ToolCallException, match="older image"):
        snapshot._run(_invocation({}), MagicMock())
    # The service would take the snapshot, but the call never sends it.
    assert methods == ["site"]


def test_the_site_check_names_the_page_that_the_call_uses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _FakeService("https://mail.example/inbox")
    service.signed_in = True
    service.back_url = "https://bank.example/home"
    turn, sandbox = _turn({})
    sandbox.browser_call.side_effect = service
    turn.tenant_id = "public"
    turn.chat_session_id = uuid4()
    monkeypatch.setattr(browser_tools, "granted_sites", lambda *_args: set())
    monkeypatch.setattr(browser_tools, "get_cache_backend", lambda **_kw: _FakeCache())
    browser = SandboxBrowser(turn, asks_sites=True)

    # A blank new tab uses no site, so it asks about none.
    assert (
        BrowserOpenTool(browser).approval_details(
            {"new_tab": True}, run_id="run", call_id="call"
        )
        is None
    )
    # Reusing the current tab still asks about its site.
    reuse = BrowserOpenTool(browser).approval_details({}, run_id="run", call_id="call")
    assert reuse is not None
    assert reuse.builtin_action == "onyx:browser.site:https://mail.example"

    # Back asks about the page that it goes to, before the tab moves.
    back = BrowserNavigateTool(browser).approval_details(
        {"history": "back"}, run_id="run", call_id="call"
    )
    assert back is not None
    assert back.builtin_action == "onyx:browser.site:https://bank.example"
    assert service.calls[-1] == ("site", {"history": "back"})

    # A dialog answer asks about the page that shows the dialog.
    dialog = BrowserDialogTool(browser).approval_details(
        {"tab": "t1", "accept": True}, run_id="run", call_id="call"
    )
    assert dialog is not None
    assert dialog.builtin_action == "onyx:browser.site:https://mail.example"
    assert service.calls[-1] == ("site", {"tab": "t1"})


def test_code_mode_uses_fresh_refs_on_each_page() -> None:
    turn, sandbox = _turn({})
    sandbox.browser_call.side_effect = [
        {"tab": {"id": "t1"}, "text": 'button "Next" [ref=e1_1]'},
        {"text": 'button "Next" [ref=e2_2]'},
        {"text": 'button "Target" [ref=e3_3]'},
    ]
    browser = SandboxBrowser(turn, asks_sites=False)
    tool = CodeModeTool(
        [BrowserActTool(browser), BrowserSnapshotTool(browser)],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=SandboxLimits(),
    )
    code = """
text = await tools.browser_snapshot()
for _ in range(5):
    if 'button "Target"' in text or 'button "Next"' not in text:
        break
    ref = text.split("[ref=")[1].split("]")[0]
    result = await tools.browser_act(action="click", ref=ref, observe=True)
    text = result["text"]
print(text)
"""
    result = tool.run(_invocation({"code": code}, run_id=None), ToolContext())
    assert isinstance(result, ToolResult)
    assert not result.is_error, result.content
    assert "Target" in result.content
    snapshot, first, second = sandbox.browser_call.call_args_list
    assert snapshot.args[1] == "snapshot"
    assert first.args[2]["ref"] == "e1_1"
    assert second.args[2]["ref"] == "e2_2"
    assert (
        tool.functions.stubs.functions["browser_snapshot"].result.type_annotation
        == "str"
    )


def test_program_observes_only_at_decision_points() -> None:
    turn, sandbox = _turn({})
    sandbox.browser_call.side_effect = [
        {"tab": {"id": "t2"}, "text": "Search [ref=e1_1]"},
        {"tab": {"id": "t2"}},
        {"tab": {"id": "t2"}, "text": "Results: Onyx"},
    ]
    browser = SandboxBrowser(turn, asks_sites=False)
    tool = CodeModeTool(
        [BrowserOpenTool(browser), BrowserActTool(browser)],
        cells=CodeCells(OPENAI_CODE_MODE),
        limits=SandboxLimits(),
    )
    code = """
page = await tools.browser_open(url="example.com", observe=True)
tab = page["tab"]["id"]
ref = page["text"].split("[ref=")[1].split("]")[0]
await tools.browser_act(tab=tab, action="type", ref=ref, text="Onyx")
result = await tools.browser_act(tab=tab, action="press", key="Enter", wait_for_text="Results")
print(result["text"])
"""
    result = tool.run(_invocation({"code": code}, run_id=None), ToolContext())
    assert isinstance(result, ToolResult)
    assert not result.is_error, result.content
    assert "Results: Onyx" in result.content
    opened, typed, submitted = sandbox.browser_call.call_args_list
    assert opened.args[2]["observe"] is True
    assert typed.args[2]["ref"] == "e1_1"
    assert "observe" not in typed.args[2]
    assert submitted.args[2]["tab"] == "t2"
    assert submitted.args[2]["waitForText"] == "Results"


def test_old_browser_without_observations_does_not_repeat_a_write() -> None:
    turn, sandbox = _turn({"tab": {"id": "t2"}})
    result = BrowserActTool(SandboxBrowser(turn, asks_sites=False))._run(
        _invocation({"action": "click", "ref": "e1_1", "observe": True}),
        ToolContext(),
    )
    outcome = json.loads(result.content)
    assert outcome["actionCompleted"] is True
    assert outcome["observationStatus"] == "unavailable"
    assert "Action completed" in outcome["observationError"]
    sandbox.browser_call.assert_called_once()


@pytest.mark.parametrize(
    "message",
    [
        "Explain how to open https://example.org",
        "Do not open https://example.org",
        "Summarize this URL https://example.org",
    ],
)
def test_browser_start_requires_explicit_request(message: str) -> None:
    turn, sandbox = _turn({})
    browser = SandboxBrowser(turn, asks_sites=False)
    BrowserOpenTool(browser).prepare_browser(message, CancellationSignal())
    browser.call("status", {}, call_key="call", timeout_seconds=10)
    assert [c.args[1] for c in sandbox.browser_call.call_args_list] == ["status"]


@pytest.mark.parametrize(
    "message", ["Open https://example.org", "Use the sandbox browser at a page."]
)
def test_browser_start_warms_before_the_first_call(message: str) -> None:
    turn, sandbox = _turn({"signedIn": False, "origin": None})
    browser = SandboxBrowser(turn, asks_sites=False)
    BrowserOpenTool(browser).prepare_browser(message, CancellationSignal())
    browser.call(
        "open", {"url": "https://example.org"}, call_key="call", timeout_seconds=10
    )
    calls = sandbox.browser_call.call_args_list
    assert [c.args[1] for c in calls] == ["site", "open"]
    assert calls[1].args[2]["url"] == "https://example.org"


def test_a_failed_warm_up_does_not_fail_the_call() -> None:
    turn, sandbox = _turn({})
    sandbox.browser_call.side_effect = [RuntimeError("VM busy"), {"tab": {"id": "t1"}}]
    browser = SandboxBrowser(turn, asks_sites=False)
    BrowserOpenTool(browser).prepare_browser("Use the browser", CancellationSignal())
    browser.call("status", {}, call_key="call", timeout_seconds=10)
    assert [c.args[1] for c in sandbox.browser_call.call_args_list] == [
        "site",
        "status",
    ]


def _real_turn(monkeypatch: pytest.MonkeyPatch, sandbox: MagicMock) -> SandboxTurn:
    monkeypatch.setattr(
        "onyx.server.features.sandbox.harness_factory.get_harness_sandbox",
        lambda: sandbox,
    )
    turn = SandboxTurn(
        tenant_id="public",
        user_id=uuid4(),
        chat_session_id=uuid4(),
        vm_chat_files=[],
        copy_vm_chat_files=False,
        shell=SHELL_SHAPES[ToolFamily.OPENAI],
        takes_copy_generation=False,
    )
    turn._ref = HarnessSandboxRef(
        tenant_id="public", sandbox_id=uuid4(), session_id=uuid4()
    )
    return turn


def test_turn_end_does_not_wait_for_a_blocked_warm_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox = MagicMock(spec=HarnessSandbox)
    checking = Event()
    release = Event()

    def check(*_args: object, **_kwargs: object) -> dict[str, JsonValue]:
        checking.set()
        assert release.wait(10)
        return {"signedIn": False}

    sandbox.browser_call.side_effect = check
    turn = _real_turn(monkeypatch, sandbox)
    SandboxBrowser(turn, asks_sites=False).prepare_browser(
        "Open https://example.org", CancellationSignal()
    )
    assert checking.wait(10)
    turn.end()
    sandbox.end_turn.assert_called_once()
    release.set()
    assert turn.browser_start is not None
    turn.browser_start._future.result(timeout=10)
    sandbox.end_turn.assert_called_once()
    sandbox.begin_turn.assert_called_once()


def test_a_warm_up_after_the_turn_ended_takes_no_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox = MagicMock(spec=HarnessSandbox)
    turn = _real_turn(monkeypatch, sandbox)
    turn.end()
    SandboxBrowser(turn, asks_sites=False).prepare_browser(
        "Use the browser", CancellationSignal()
    )
    assert turn.browser_start is not None
    turn.browser_start._future.result(timeout=10)
    sandbox.begin_turn.assert_not_called()
    sandbox.browser_call.assert_not_called()


def test_a_call_after_the_turn_ended_still_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Approval resumes and background agents keep using the turn after `end`.
    sandbox = MagicMock(spec=HarnessSandbox)
    turn = _real_turn(monkeypatch, sandbox)
    turn.end()
    turn.start_call()
    sandbox.begin_turn.assert_called_once()


def test_a_cancelled_warm_up_does_not_fail_a_later_call() -> None:
    # The root turn ended; a resumed call or a background agent still calls.
    turn, sandbox = _turn({"tab": {"id": "t1"}})
    ended = CancellationSignal()
    ended.cancel()
    browser = SandboxBrowser(turn, asks_sites=False)
    BrowserOpenTool(browser).prepare_browser("Use the browser", ended)
    browser.call("status", {}, call_key="call", timeout_seconds=10)
    assert [c.args[1] for c in sandbox.browser_call.call_args_list] == ["status"]


def test_turn_end_does_not_wait_for_the_warm_up_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox = MagicMock(spec=HarnessSandbox)
    turn = _real_turn(monkeypatch, sandbox)
    ref = turn._ref
    looking = Event()
    release = Event()

    def slow_lookup() -> HarnessSandboxRef:
        looking.set()
        assert release.wait(10)
        assert ref is not None
        return ref

    monkeypatch.setattr(turn, "_resolve", slow_lookup)
    SandboxBrowser(turn, asks_sites=False).prepare_browser(
        "Use the browser", CancellationSignal()
    )
    assert looking.wait(10)
    ended = Event()
    Thread(target=lambda: (turn.end(), ended.set()), daemon=True).start()
    assert ended.wait(5)
    release.set()
    assert turn.browser_start is not None
    turn.browser_start._future.result(timeout=10)
    sandbox.begin_turn.assert_not_called()
