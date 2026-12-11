"""Tools that drive the chat's browser tabs through a `BrowserBackend`: the
browser service in the sandbox VM (`SandboxBrowser`), or the user's own
Chrome through the Onyx extension (`onyx/browser_extension/relay.py:ChromeBrowser`).
Both take the same methods and params and give the same result shapes, so the
tools do not know which browser answers. Each chat sees and acts on its own
tabs only. A tab that the user controls refuses agent writes with a message
that tells the model what to do.

A turn offers them when the admin setting `browser_enabled` is on
(`ChatTurnSetup.browser_target`). The web panel opens itself on the start
packet of a `browser_open` call, so that name must stay.
"""

import abc
import base64
import json
import time
from typing import ClassVar
from urllib.parse import urlsplit

from pydantic import JsonValue

from onyx.agents.tools import ToolExecutionMode, ToolInvocation
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.llm.models import ToolDefinition, ToolResult
from onyx.prompts.browser_tools import (
    BROWSER_ACT_DESCRIPTION,
    BROWSER_DIALOG_DESCRIPTION,
    BROWSER_EVALUATE_DESCRIPTION,
    BROWSER_NAVIGATE_DESCRIPTION,
    BROWSER_OPEN_DESCRIPTION,
    BROWSER_OPEN_DESCRIPTION_CHROME,
    BROWSER_SNAPSHOT_DESCRIPTION,
    BROWSER_SNAPSHOT_DESCRIPTION_CHROME,
    BROWSER_STATUS_DESCRIPTION,
    BROWSER_WAIT_FOR_DESCRIPTION,
)
from onyx.server.features.sandbox.harness_base import (
    HarnessSandboxError,
    session_relative_path,
)
from onyx.server.features.sandbox.models import HarnessSandboxRef
from onyx.tools.interface import (
    Tool,
    parse_tool_arguments,
    tool_definition_from_arguments,
)
from onyx.tools.models import (
    CodeModeExposure,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.sandbox import browser_sites
from onyx.tools.tool_implementations.sandbox.errors import (
    sandbox_errors_as_tool_errors,
    tool_error,
)
from onyx.tools.tool_implementations.sandbox.models import (
    BROWSER_DEFAULT_TIMEOUT_MS,
    BrowserActArguments,
    BrowserArguments,
    BrowserDialogArguments,
    BrowserEvaluateArguments,
    BrowserNavigateArguments,
    BrowserOpenArguments,
    BrowserSnapshotArguments,
    BrowserStatusArguments,
    BrowserTarget,
    BrowserTimeoutArguments,
    BrowserWaitForArguments,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.tools.tool_implementations.utils import truncate_output
from onyx.utils.logger import setup_logger

logger = setup_logger()

# Time that a call gets beyond the browser's own wait: the hop to it.
_CALL_MARGIN_SECONDS = 15.0
BROWSER_RESULT_MAX_CHARS = 80_000

# Each browser asks once per site; the call's details name the site's action
# (`site_approval`). The two browsers keep separate approvals, since each has
# its own sign-ins. A turn that runs without asking builds the tools without
# them (chat/execution.py).
CHROME_SITE_APPROVAL = ToolApprovalScope(
    integration_id=None, action_id="onyx:chrome.site"
)
SANDBOX_SITE_APPROVAL = ToolApprovalScope(
    integration_id=None, action_id="onyx:browser.site"
)
SANDBOX_SITE_ACTION_PREFIX = f"{SANDBOX_SITE_APPROVAL.action_id}:"
_STATUS_SECONDS = 15.0
_OLDER_BROWSER_MESSAGE = (
    "This sandbox runs an older browser that does not check sites, so Onyx "
    "does not use it. It updates after the sandbox restarts."
)

_INTERRUPTED_BROWSER_MESSAGE = (
    "The call was interrupted before it returned and was not run again. "
    "Check the page with browser_status or browser_snapshot before you retry."
)


class BrowserBackend(abc.ABC):
    """One browser that answers the browser tools' calls."""

    target: BrowserTarget
    # The approval scope of the browser's sites; None asks for no site.
    site_scope: ClassVar[ToolApprovalScope | None] = None

    @abc.abstractmethod
    def call(
        self,
        method: str,
        params: dict[str, JsonValue],
        *,
        timeout_seconds: float,
        call_id: str,
    ) -> dict[str, JsonValue]:
        """The result of the tool call `call_id`. Raises ToolCallException
        with a message for the model when the browser refuses or does not
        answer."""
        raise NotImplementedError

    def site_approval(
        self,
        method: str,  # noqa: ARG002
        params: dict[str, JsonValue],  # noqa: ARG002
        *,
        call_id: str,  # noqa: ARG002
    ) -> ToolApprovalDetails | None:
        """The approval card of the tool call `call_id` when it acts on a site
        that the user has not allowed yet, or None when it needs none."""
        return None


class SandboxBrowser(BrowserBackend):
    """The browser service in the user's sandbox VM. Its profile keeps the
    user's sign-ins across chats, so it asks once per site, as the user's
    Chrome does. Each call passes the sites that it may use, and the service
    refuses a tab that is on another site when the call acts."""

    target = BrowserTarget.SANDBOX
    site_scope = SANDBOX_SITE_APPROVAL

    def __init__(
        self, turn: SandboxTurn, *, response_id: int, guard_sites: bool = True
    ) -> None:
        """`guard_sites` False (a turn that runs without asking) sends no
        site list, so the service acts on any site."""
        self._turn = turn
        self._response_id = response_id
        self._guard_sites = guard_sites
        self._checks_sites = False

    def _cache(self) -> CacheBackend:
        return get_cache_backend(tenant_id=self._turn.tenant_id)

    def _key(self, *parts: object) -> str:
        return ":".join(
            map(str, ("sandbox_browser", self._turn.chat_session_id, *parts))
        )

    def _asked_key(
        self, call_id: str, method: str, params: dict[str, JsonValue]
    ) -> str:
        digest = browser_sites.call_digest(call_id, method, params)
        return self._key("asked", self._response_id, digest)

    def _allowed_origins(self) -> set[str]:
        """The chat's approved sites, and the sites that "Approve once"
        allowed in this response."""
        allowed = browser_sites.session_origins(
            self._turn.tenant_id,
            self._turn.chat_session_id,
            SANDBOX_SITE_ACTION_PREFIX,
        )
        allowed.update(
            _unexpired(self._cache().get(self._key("once", self._response_id)))
        )
        return allowed

    def _record_once(self, origin: str) -> None:
        """Allow `origin` for ONCE_SECONDS. Each site keeps its own deadline
        in one key, which expires on every cache backend. A concurrent write
        can drop a site, and then a later call asks again."""
        key = self._key("once", self._response_id)
        sites = _unexpired(self._cache().get(key))
        sites[origin] = time.time() + browser_sites.ONCE_SECONDS
        self._cache().set(key, json.dumps(sites), ex=browser_sites.ONCE_SECONDS)

    def _tab_origin(
        self, ref: HarnessSandboxRef, tab_id: str | None, *, dialog: bool = False
    ) -> str | None:
        """The site of a chat's tab (None: the current tab), from the
        service, or with `dialog` the site of the frame that opened its
        dialog. A stopped browser has no tabs."""
        sandbox = self._turn.sandbox
        if not sandbox.browser_running(ref):
            return None
        status = sandbox.browser_call(
            ref, "status", {}, timeout_seconds=_STATUS_SECONDS
        )
        wanted = status.get("current") if tab_id is None else tab_id
        tabs = status.get("tabs")
        for tab in tabs if isinstance(tabs, list) else []:
            if isinstance(tab, dict) and tab.get("id") == wanted:
                pending = tab.get("dialog")
                url = (
                    pending.get("origin")
                    if dialog and isinstance(pending, dict)
                    else tab.get("url")
                )
                return (
                    browser_sites.normalize_origin(url)
                    if isinstance(url, str)
                    else None
                )
        return None

    def _target_origin(
        self, ref: HarnessSandboxRef, method: str, params: dict[str, JsonValue]
    ) -> str | None:
        return browser_sites.target_origin(
            method,
            params,
            lambda tab_id: self._tab_origin(ref, tab_id, dialog=method == "dialog"),
        )

    def site_approval(
        self, method: str, params: dict[str, JsonValue], *, call_id: str
    ) -> ToolApprovalDetails | None:
        asked = self._asked_key(call_id, method, params)
        try:
            ref = self._turn.start_call()
            origin = self._target_origin(ref, method, params)
            allowed = origin is None or origin in self._allowed_origins()
            if not allowed:
                # No card for a site that the browser would not check.
                self._require_site_checks(ref)
        except Exception:
            logger.exception(
                "sandbox_browser_site_check_failed session=%s",
                self._turn.chat_session_id,
            )
            # The call refuses to run, since no card showed its site.
            self._cache().set(asked, "", ex=browser_sites.ONCE_SECONDS)
            return None
        # The call checks that it still acts on the site that this check saw,
        # also when that site needs no card.
        self._cache().set(
            asked, origin or browser_sites.NO_SITE, ex=browser_sites.ONCE_SECONDS
        )
        if allowed or origin is None:
            return None
        return ToolApprovalDetails(
            display_name=f"Use {urlsplit(origin).netloc} in the sandbox browser",
            payload={"site": origin},
            action_id=f"{SANDBOX_SITE_ACTION_PREFIX}{origin}",
        )

    def call(
        self,
        method: str,
        params: dict[str, JsonValue],
        *,
        timeout_seconds: float,
        call_id: str,
    ) -> dict[str, JsonValue]:
        with sandbox_errors_as_tool_errors():
            ref = self._turn.start_call()
            screenshot_path = params.get("screenshotPath")
            guarded = method != "status" and self._guard_sites
            if guarded:
                self._require_site_checks(ref)
            origins = (
                self._allowed_call_origins(ref, call_id, method, params)
                if guarded
                else None
            )
            params = _with_session_paths(ref, params)
            if isinstance(screenshot_path, str):
                # Checked before the snapshot, which replaces the tab's refs.
                screenshot_path = _session_path(ref, screenshot_path)
                # The browser user may not write in the chat's folder.
                del params["screenshotPath"]
                params["screenshot"] = True
            if origins is not None:
                params["origins"] = sorted(origins)
            result = self._turn.sandbox.browser_call(
                ref, method, params, timeout_seconds=timeout_seconds
            )
            if not isinstance(screenshot_path, str):
                return result
            png = result.pop("screenshot", None)
            if not isinstance(png, str):
                raise HarnessSandboxError(
                    "The browser returned no screenshot: this sandbox runs an "
                    "older image. The snapshot text is still valid."
                )
            self._turn.sandbox.write_file(ref, screenshot_path, base64.b64decode(png))
            return result

    def _require_site_checks(self, ref: HarnessSandboxRef) -> None:
        """A sandbox that runs an older image until it restarts has a browser
        service that ignores `origins` and acts on any site."""
        if self._checks_sites:
            return
        status = self._turn.sandbox.browser_call(
            ref, "status", {}, timeout_seconds=_STATUS_SECONDS
        )
        if status.get("checksSites") is not True:
            raise HarnessSandboxError(_OLDER_BROWSER_MESSAGE)
        self._checks_sites = True

    def _allowed_call_origins(
        self,
        ref: HarnessSandboxRef,
        call_id: str,
        method: str,
        params: dict[str, JsonValue],
    ) -> set[str]:
        """The sites that the call may use. A site that the chat has not
        approved got here because the user approved it once for this call:
        it stays allowed for this response."""
        allowed = self._allowed_origins()
        origin = self._target_origin(ref, method, params)
        if origin is None or origin in allowed:
            return allowed
        # No record (expired or lost) does not show which site the user saw.
        asked = self._cache().get(self._asked_key(call_id, method, params))
        if asked is None or asked.decode() != origin:
            raise tool_error(
                f"The tab is on {urlsplit(origin).netloc}, a site that Onyx did "
                "not check before the call. Call again, so Onyx asks the user "
                "about that site."
            )
        self._record_once(origin)
        return allowed | {origin}


def _call_key(run_id: str | None, call_id: str) -> str:
    """The backends' ID of a call: call IDs are unique only in their run,
    and the agents of a response share its browser."""
    return f"{run_id}:{call_id}"


def _unexpired(value: bytes | None) -> dict[str, float]:
    """The sites in a once-approval key whose deadline has not passed."""
    sites = json.loads(value) if value else {}
    now = time.time()
    return {site: deadline for site, deadline in sites.items() if deadline > now}


def _session_path(ref: HarnessSandboxRef, path: str) -> str:
    """A path in the chat session directory, as the service takes it."""
    relative = session_relative_path(ref.session_id, path)
    if not relative:
        raise HarnessSandboxError(f"{path!r} is the working directory, not a file")
    return relative


def _with_session_paths(
    ref: HarnessSandboxRef, params: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    """The params with their working-directory paths made session-relative."""
    update: dict[str, JsonValue] = {}
    paths = params.get("paths")
    if isinstance(paths, list):
        update["paths"] = [_session_path(ref, str(path)) for path in paths]
    return {**params, **update}


class BrowserTool[ArgumentsT: BrowserArguments](Tool):
    """What the browser tools share: one browser call per tool call, taken
    in turns, since the calls of one step act on the same tabs. A read runs
    again after a lost server (RUNS_AGAIN); a call that changes a tab does
    not."""

    id = None
    rank = ToolRank.BROWSER
    sequence_group = "sandbox_browser"
    NAME: str
    DESCRIPTION: str
    # The description for the user's Chrome, when it differs.
    CHROME_DESCRIPTION: str | None = None
    ARGUMENTS: type[ArgumentsT]
    METHOD: str
    DISPLAY_NAME: str
    RUNS_AGAIN = False

    def __init__(self, backend: BrowserBackend) -> None:
        self._backend = backend
        self.approval = backend.site_scope
        if not self.RUNS_AGAIN:
            self.interrupted_result = ToolResult(
                content=_INTERRUPTED_BROWSER_MESSAGE, is_error=True
            )

    @property
    def target(self) -> BrowserTarget:
        return self._backend.target

    @property
    def name(self) -> str:
        return self.NAME

    @property
    def description(self) -> str:
        return self.describe_for(self._backend.target)

    @classmethod
    def describe_for(cls, target: BrowserTarget) -> str:
        if target is BrowserTarget.CHROME and cls.CHROME_DESCRIPTION is not None:
            return cls.CHROME_DESCRIPTION
        return cls.DESCRIPTION

    @property
    def display_name(self) -> str:
        return self.DISPLAY_NAME

    @property
    def code_mode_exposure(self) -> CodeModeExposure:
        return CodeModeExposure.IMMEDIATE

    @property
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.ARGUMENTS, strict=True
        )

    def _params(self, arguments: ArgumentsT) -> tuple[dict[str, JsonValue], int]:
        """The browser params of a call (the set arguments, in camelCase),
        and the browser's wait in ms."""
        wait_ms = BROWSER_DEFAULT_TIMEOUT_MS
        update: dict[str, object] = {}
        if isinstance(arguments, BrowserTimeoutArguments):
            if arguments.timeout_ms is not None:
                wait_ms = arguments.timeout_ms
            update["timeout_ms"] = wait_ms
        params = arguments.model_copy(update=update).model_dump(
            mode="json", by_alias=True, exclude_none=True
        )
        return params, wait_ms

    def approval_details_for_call(
        self, run_id: str, call_id: str, arguments: dict[str, JsonValue]
    ) -> ToolApprovalDetails | None:
        try:
            parsed = parse_tool_arguments(self.ARGUMENTS, arguments)
        except ToolCallException:
            return None
        params, _ = self._params(parsed)
        return self._backend.site_approval(
            self.METHOD, params, call_id=_call_key(run_id, call_id)
        )

    def _content(self, result: dict[str, JsonValue]) -> str:
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"))

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(self.ARGUMENTS, invocation.arguments)
        params, wait_ms = self._params(arguments)
        result = self._backend.call(
            self.METHOD,
            params,
            timeout_seconds=wait_ms / 1000 + _CALL_MARGIN_SECONDS,
            call_id=_call_key(invocation.run_id, invocation.call_id),
        )
        content = self._content(result)
        return ToolResult(
            content=truncate_output(content, BROWSER_RESULT_MAX_CHARS, self.NAME),
            # The spill keeps what the cut left out.
            full_value=content if len(content) > BROWSER_RESULT_MAX_CHARS else None,
        )


class BrowserStatusTool(BrowserTool[BrowserStatusArguments]):
    NAME = "browser_status"
    DISPLAY_NAME = "Browser Status"
    DESCRIPTION = BROWSER_STATUS_DESCRIPTION
    ARGUMENTS = BrowserStatusArguments
    METHOD = "status"
    RUNS_AGAIN = True


class BrowserOpenTool(BrowserTool[BrowserOpenArguments]):
    NAME = "browser_open"
    DISPLAY_NAME = "Open Page"
    DESCRIPTION = BROWSER_OPEN_DESCRIPTION
    CHROME_DESCRIPTION = BROWSER_OPEN_DESCRIPTION_CHROME
    ARGUMENTS = BrowserOpenArguments
    METHOD = "open"


class BrowserNavigateTool(BrowserTool[BrowserNavigateArguments]):
    NAME = "browser_navigate"
    DISPLAY_NAME = "Navigate Page"
    DESCRIPTION = BROWSER_NAVIGATE_DESCRIPTION
    ARGUMENTS = BrowserNavigateArguments
    METHOD = "navigate"


class BrowserSnapshotTool(BrowserTool[BrowserSnapshotArguments]):
    NAME = "browser_snapshot"
    DISPLAY_NAME = "Read Page"
    DESCRIPTION = BROWSER_SNAPSHOT_DESCRIPTION
    CHROME_DESCRIPTION = BROWSER_SNAPSHOT_DESCRIPTION_CHROME
    ARGUMENTS = BrowserSnapshotArguments
    METHOD = "snapshot"
    RUNS_AGAIN = True

    def _content(self, result: dict[str, JsonValue]) -> str:
        """The snapshot text as it is; the tab's other fields as JSON."""
        text = result.get("text")
        if not isinstance(text, str):
            return super()._content(result)
        rest = {key: value for key, value in result.items() if key != "text"}
        return f"{super()._content(rest)}\n{text}"


class BrowserActTool(BrowserTool[BrowserActArguments]):
    NAME = "browser_act"
    DISPLAY_NAME = "Use Page"
    DESCRIPTION = BROWSER_ACT_DESCRIPTION
    ARGUMENTS = BrowserActArguments
    METHOD = "act"


class BrowserWaitForTool(BrowserTool[BrowserWaitForArguments]):
    NAME = "browser_wait_for"
    DISPLAY_NAME = "Wait For Page"
    DESCRIPTION = BROWSER_WAIT_FOR_DESCRIPTION
    ARGUMENTS = BrowserWaitForArguments
    METHOD = "waitFor"
    RUNS_AGAIN = True


class BrowserEvaluateTool(BrowserTool[BrowserEvaluateArguments]):
    NAME = "browser_evaluate"
    DISPLAY_NAME = "Run Page Script"
    DESCRIPTION = BROWSER_EVALUATE_DESCRIPTION
    ARGUMENTS = BrowserEvaluateArguments
    METHOD = "evaluate"


class BrowserDialogTool(BrowserTool[BrowserDialogArguments]):
    NAME = "browser_dialog"
    DISPLAY_NAME = "Answer Page Dialog"
    DESCRIPTION = BROWSER_DIALOG_DESCRIPTION
    ARGUMENTS = BrowserDialogArguments
    METHOD = "dialog"


# The browser tools; browser_open carries the use. Within their rank the
# turn orders them by name (onyx/tools/ordering.py).
BROWSER_TOOLS: tuple[type[BrowserTool], ...] = (
    BrowserOpenTool,
    BrowserNavigateTool,
    BrowserSnapshotTool,
    BrowserActTool,
    BrowserWaitForTool,
    BrowserEvaluateTool,
    BrowserStatusTool,
    BrowserDialogTool,
)


def browser_tools_for(target: BrowserTarget) -> tuple[type[BrowserTool], ...]:
    """The tools that a browser offers. The user's Chrome runs no page
    scripts: the extension refuses them, so the model does not get the tool."""
    if target is BrowserTarget.CHROME:
        return tuple(tool for tool in BROWSER_TOOLS if tool is not BrowserEvaluateTool)
    return BROWSER_TOOLS


def build_browser_tools(backend: BrowserBackend) -> list[Tool]:
    return [tool(backend) for tool in browser_tools_for(backend.target)]
