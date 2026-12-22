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
import hashlib
import json
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import JsonValue

from onyx.agents.tools import ToolExecutionMode, ToolInvocation, ToolProgress
from onyx.cache.factory import get_cache_backend
from onyx.db.browser_sites import get_browser_allowed_sites
from onyx.db.engine.sql_engine import (
    get_session_with_current_tenant,
    get_session_with_tenant,
)
from onyx.db.integration_policy import get_session_granted_builtin_actions
from onyx.db.question_request import offer_browser_switch__no_commit
from onyx.integrations.models import SANDBOX_SITE_ACTION_PREFIX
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
    BROWSER_SWITCH_ASKED_MESSAGE,
    BROWSER_SWITCH_DESCRIPTION,
    BROWSER_SWITCH_NO_RUN_MESSAGE,
    BROWSER_SWITCH_SAME_BROWSER_MESSAGE,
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
    CodeModeResultKind,
    CodeModeResultSpec,
    CustomToolCallSummary,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolCallException,
    ToolContext,
)
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.connectors.models import OpenedConnectRequests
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
    BrowserSwitchArguments,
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
CHROME_SITE_APPROVAL = ToolApprovalScope(builtin_action="onyx:chrome.site")
SANDBOX_SITE_APPROVAL = ToolApprovalScope(builtin_action="onyx:browser.site")
_SITE_CHECK_SECONDS = 15.0
# A run can wait for its approval for days, as a parked scheduled task does.
_CHECKED_SECONDS = 7 * 24 * 3600
_NOT_CHECKED_MESSAGE = (
    "Onyx could not check the tab's site before the call. Call again, so "
    "Onyx asks the user about that site."
)

_INTERRUPTED_BROWSER_MESSAGE = (
    "The call was interrupted before it returned and was not run again. "
    "Check the page with browser_status or browser_snapshot before you retry."
)


class BrowserBackend(abc.ABC):
    """One browser that answers the browser tools' calls."""

    target: BrowserTarget
    # The approval scope of the browser's sites; None asks for no site.
    site_scope: ToolApprovalScope | None = None

    @abc.abstractmethod
    def call(
        self,
        method: str,
        params: dict[str, JsonValue],
        *,
        call_key: str,
        timeout_seconds: float,
    ) -> dict[str, JsonValue]:
        """The result of the tool call `call_key` (`browser_call_key`).
        Raises ToolCallException with a message for the model when the
        browser refuses or does not answer."""
        raise NotImplementedError

    def site_approval(
        self,
        method: str,  # noqa: ARG002
        params: dict[str, JsonValue],  # noqa: ARG002
        *,
        call_key: str,  # noqa: ARG002
    ) -> ToolApprovalDetails | None:
        """The approval card of the tool call `call_key` (`browser_call_key`)
        when it acts on a site that the user has not allowed yet, or None
        when it needs none."""
        return None


def granted_sites(tenant_id: str, chat_session_id: UUID, prefix: str) -> set[str]:
    """The sites that "Approve for this chat" allowed in the chat, for the
    actions that start with `prefix`."""
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        actions = get_session_granted_builtin_actions(db_session, chat_session_id)
    return {
        action.removeprefix(prefix) for action in actions if action.startswith(prefix)
    }


def allowed_sites(tenant_id: str, chat_session_id: UUID) -> set[str]:
    """The sites that the user, or the automation of the chat's run, always
    allows in the sandbox browser."""
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        return get_browser_allowed_sites(db_session, chat_session_id)


def browser_call_key(run_id: str | None, call_id: str) -> str:
    """The key of one tool call, the same for its approval and for its run.
    Provider call IDs can repeat in other runs of the chat."""
    return f"{run_id}:{call_id}"


def call_digest(method: str, params: dict[str, JsonValue]) -> str:
    """A key for a call's method and params, the same for its approval and
    for its run. Two tool calls can have the same digest, so a record of one
    tool call also names its `browser_call_key`."""
    call = json.dumps([method, params], sort_keys=True)
    return hashlib.sha256(call.encode()).hexdigest()


class SandboxBrowser(BrowserBackend):
    """The browser service in the user's sandbox VM. After a takeover, the
    profile can hold the user's sign-ins, so the browser asks once per site,
    as the user's Chrome does. The service reports the takeover until the
    user clears the browser data. Each call then passes the sites that it may
    use, and the service refuses a tab on another site and hides its URL.

    `site_approval` keeps the sites that the call may use in the cache, and
    the call reads them: an approval can wait in another process."""

    target = BrowserTarget.SANDBOX

    def __init__(self, turn: SandboxTurn, *, asks_sites: bool, auto: bool) -> None:
        self._turn = turn
        # False when the turn runs without asking: no call is checked.
        self._asks_sites = asks_sites
        # In a chat in the Auto mode, the Auto Approve Model decides each
        # site call first.
        self.site_scope = SANDBOX_SITE_APPROVAL.model_copy(update={"auto": auto})

    def _checked_key(
        self, call_key: str, method: str, params: dict[str, JsonValue]
    ) -> str:
        digest = call_digest(method, params)
        chat = self._turn.chat_session_id
        return f"sandbox_browser:checked:{chat}:{call_key}:{digest}"

    def site_approval(
        self, method: str, params: dict[str, JsonValue], *, call_key: str
    ) -> ToolApprovalDetails | None:
        cache = get_cache_backend(tenant_id=self._turn.tenant_id)
        key = self._checked_key(call_key, method, params)
        try:
            origin, allowed, acts_on, binding = self._check(method, params)
            usable = (
                None if allowed is None else allowed | ({origin} if origin else set())
            )
            asks = allowed is not None and origin is not None and origin not in allowed
            # An approved call acts only on the elements that its card named.
            # A key of its own: an API server of the last release reads the
            # record of the sites as a list. Written first, so that no call
            # reads the sites without it.
            cache.set(
                f"{key}:binding",
                json.dumps(binding if asks else None),
                ex=_CHECKED_SECONDS,
            )
            cache.set(
                key,
                json.dumps(None if usable is None else sorted(usable)),
                ex=_CHECKED_SECONDS,
            )
        except Exception as e:
            logger.exception(
                "sandbox_browser_site_check_failed session=%s",
                self._turn.chat_session_id,
            )
            # The call refuses to run: with the sandbox's own message, such as
            # an older image that a restart updates, else with no record.
            try:
                if isinstance(e, HarnessSandboxError):
                    cache.set(key, json.dumps({"error": str(e)}), ex=_CHECKED_SECONDS)
                else:
                    cache.delete(key)
            except Exception:
                logger.exception("sandbox_browser_site_check_cleanup_failed")
            return None
        if allowed is None or origin is None or origin in allowed:
            return None
        return ToolApprovalDetails(
            display_name=f"Sandbox browser actions on {urlsplit(origin).netloc}",
            payload={"site": origin, **acts_on},
            builtin_action=f"{SANDBOX_SITE_ACTION_PREFIX}{origin}",
        )

    def _check(
        self, method: str, params: dict[str, JsonValue]
    ) -> tuple[str | None, set[str] | None, dict[str, JsonValue], str | None]:
        """The site that the call acts on, the chat's approved sites (None for
        those when the profile holds no sign-in), the page and elements that
        the call acts on, as the browser names them, and the browser's ID for
        these elements."""
        site_params: dict[str, JsonValue] = {}
        url = params.get("url")
        tab = params.get("tab")
        history = params.get("history")
        if method in ("open", "navigate") and isinstance(url, str):
            site_params["url"] = url
        else:
            if isinstance(tab, str):
                site_params["tab"] = tab
            # The service names the page that back or forward goes to.
            if method == "navigate" and history in ("back", "forward"):
                site_params["history"] = history
            for key in ("ref", "selector", "targetRef"):
                if isinstance(params.get(key), str):
                    site_params[key] = params[key]
        site = self._turn.sandbox.browser_call(
            self._turn.start_call(),
            "site",
            site_params,
            timeout_seconds=_SITE_CHECK_SECONDS,
        )
        if site.get("signedIn") is not True:
            return None, None, {}, None
        origin = site.get("origin")
        # Status reads no page, and a new tab with no URL opens a blank page.
        if (
            method == "status"
            or (method == "open" and url is None and params.get("newTab") is True)
            or not isinstance(origin, str)
        ):
            origin = None
        allowed = granted_sites(
            self._turn.tenant_id,
            self._turn.chat_session_id,
            SANDBOX_SITE_ACTION_PREFIX,
        ) | allowed_sites(self._turn.tenant_id, self._turn.chat_session_id)
        acts_on = {
            key: site[key]
            for key in ("page", "target", "dropTarget")
            if site.get(key) is not None
        }
        binding = site.get("binding")
        return (
            origin,
            allowed,
            acts_on,
            binding if method == "act" and isinstance(binding, str) else None,
        )

    def _checked(
        self, call_key: str, method: str, params: dict[str, JsonValue]
    ) -> tuple[list[str] | None, str | None]:
        """The sites that `site_approval` let the call use, and the browser's
        ID of the elements that an approved call must act on. A call gets here
        only when the user approved its site, so that site is in the list."""
        if not self._asks_sites:
            return None, None
        cache = get_cache_backend(tenant_id=self._turn.tenant_id)
        key = self._checked_key(call_key, method, params)
        checked = cache.get(key)
        if checked is None:
            raise tool_error(_NOT_CHECKED_MESSAGE)
        origins = json.loads(checked)
        if isinstance(origins, dict):
            raise tool_error(str(origins.get("error")))
        # None also for a check of an API server of the last release.
        saved = cache.get(f"{key}:binding")
        binding = json.loads(saved) if saved is not None else None
        return (
            origins if isinstance(origins, list) else None,
            binding if isinstance(binding, str) else None,
        )

    def call(
        self,
        method: str,
        params: dict[str, JsonValue],
        *,
        call_key: str,
        timeout_seconds: float,
    ) -> dict[str, JsonValue]:
        origins, binding = self._checked(call_key, method, params)
        with sandbox_errors_as_tool_errors():
            ref = self._turn.start_call()
            params = _with_session_paths(ref, params)
            paths = params.get("paths")
            # An empty list clears the input's files: there is nothing to
            # stage. The browser user may not read the chat's files: the
            # daemon of the instance that serves the call copies them to a
            # folder that only the browser can open.
            upload_paths = (
                [str(path) for path in paths]
                if isinstance(paths, list) and paths
                else None
            )
            if origins is not None:
                params["origins"] = list(origins)
                if binding is not None:
                    params["binding"] = binding
            elif not self._asks_sites:
                # Without it, the service refuses a call after a takeover: a
                # check from before the takeover found no sign-in.
                params["anySite"] = True
            screenshot_path = params.pop("screenshotPath", None)
            if not isinstance(screenshot_path, str):
                return self._turn.sandbox.browser_call(
                    ref,
                    method,
                    params,
                    timeout_seconds=timeout_seconds,
                    upload_paths=upload_paths,
                )
            # The browser user may not write in the chat's folder.
            result = self._turn.sandbox.browser_call(
                ref,
                method,
                {**params, "screenshot": True},
                timeout_seconds=timeout_seconds,
                upload_paths=upload_paths,
            )
            png = result.pop("screenshot", None)
            if not isinstance(png, str):
                raise HarnessSandboxError("The browser returned no screenshot.")
            self._turn.sandbox.write_file(
                ref,
                screenshot_path,
                base64.b64decode(png),
                timeout_seconds=timeout_seconds,
            )
            return result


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
    screenshot_path = params.get("screenshotPath")
    if isinstance(screenshot_path, str):
        update["screenshotPath"] = _session_path(ref, screenshot_path)
    return {**params, **update}


class _BrowserFunction[ArgumentsT: BrowserArguments](Tool):
    id = None
    rank = ToolRank.BROWSER
    # The Chrome switch and the extension's connection can change during a
    # chat, and with them the browser tools.
    code_mode_exposure = CodeModeExposure.DEFERRED
    code_mode_namespace = "browser"
    code_mode_namespace_description = (
        "Open and use pages. Click links by ref. Use observe=True on open and "
        "each page change. Check the new text and refs before the next action."
    )
    ARGUMENTS: type[ArgumentsT]

    def tool_definition(self) -> ToolDefinition:
        return tool_definition_from_arguments(
            self.name, self.description, self.ARGUMENTS, strict=True
        )


class BrowserSwitchTool(_BrowserFunction[BrowserSwitchArguments]):
    """A card changes the next turn's browser only when the user accepts."""

    root_agent_only = True
    name = "browser_switch"
    display_name = "Switch Browser"
    description = BROWSER_SWITCH_DESCRIPTION
    ARGUMENTS = BrowserSwitchArguments
    code_mode_result = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)

    def __init__(self, chat_session_id: UUID, active: BrowserTarget) -> None:
        self.chat_session_id = chat_session_id
        self.active = active

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        args = parse_tool_arguments(self.ARGUMENTS, invocation.arguments)
        if args.browser == self.active:
            return self._result(
                {
                    "error": BROWSER_SWITCH_SAME_BROWSER_MESSAGE.format(
                        browser=args.browser
                    )
                }
            )
        if invocation.run_id is None:
            return self._result({"error": BROWSER_SWITCH_NO_RUN_MESSAGE})
        call_id = invocation.call_id
        if invocation.in_program:
            call_id = call_id.rpartition(":")[0]
        with get_session_with_current_tenant() as db_session:
            cards, superseded = offer_browser_switch__no_commit(
                db_session,
                chat_session_id=self.chat_session_id,
                response_id=int(invocation.run_id),
                tool_call_id=call_id,
                browser=BrowserTarget(args.browser),
                reason=args.reason,
            )
            db_session.commit()
        opened = OpenedConnectRequests(
            tool_call_id=call_id, requests=cards, superseded=superseded
        )
        invocation.update(ToolProgress(details=opened))
        return self._result(
            {
                "status": "asked",
                "browser": args.browser,
                "message": BROWSER_SWITCH_ASKED_MESSAGE.format(browser=args.browser),
            }
        )

    def _result(self, value: dict[str, JsonValue]) -> ToolResult:
        return ToolResult(
            content=json.dumps(value),
            is_error="error" in value,
            details=CustomToolCallSummary(
                tool_name=self.name, response_type="json", tool_result=value
            ),
        )


class BrowserTool[ArgumentsT: BrowserArguments](_BrowserFunction[ArgumentsT]):
    """What the browser tools share: one browser call per tool call, taken
    in turns, since the calls of one step act on the same tabs. A read runs
    again after a lost server (RUNS_AGAIN); a call that changes a tab does
    not."""

    sequence_group = "sandbox_browser"
    NAME: str
    DESCRIPTION: str
    # The description for the user's Chrome, when it differs.
    CHROME_DESCRIPTION: str | None = None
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
    def execution_mode(self) -> ToolExecutionMode:
        return ToolExecutionMode.SEQUENTIAL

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

    def approval_details(
        self, arguments: dict[str, JsonValue], *, run_id: str, call_id: str
    ) -> ToolApprovalDetails | None:
        try:
            parsed = parse_tool_arguments(self.ARGUMENTS, arguments)
        except ToolCallException:
            return None
        params, _ = self._params(parsed)
        return self._backend.site_approval(
            self.METHOD, params, call_key=browser_call_key(run_id, call_id)
        )

    def _content(self, result: dict[str, JsonValue]) -> str:
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"))

    def _run(self, invocation: ToolInvocation, context: ToolContext) -> ToolResult:  # noqa: ARG002
        arguments = parse_tool_arguments(self.ARGUMENTS, invocation.arguments)
        params, wait_ms = self._params(arguments)
        result = self._backend.call(
            self.METHOD,
            params,
            call_key=browser_call_key(invocation.run_id, invocation.call_id),
            timeout_seconds=wait_ms / 1000 + _CALL_MARGIN_SECONDS,
        )
        # Older sandbox images and extensions ignore observation parameters.
        if params.get("observe") or params.get("waitForText"):
            result.setdefault("actionCompleted", True)
            if "text" not in result:
                result.setdefault(
                    "observationError",
                    "Action completed. Read the page with browser_snapshot before acting again.",
                )
            result.setdefault(
                "observationStatus",
                "unavailable" if "observationError" in result else "observed",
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

    def _content(self, result: dict[str, JsonValue]) -> str:
        """The result with the browser that this chat uses."""
        return super()._content({"browser": self.target.value, **result})


class BrowserOpenTool(BrowserTool[BrowserOpenArguments]):
    code_mode_result = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)
    NAME = "browser_open"
    DISPLAY_NAME = "Open Page"
    DESCRIPTION = BROWSER_OPEN_DESCRIPTION
    CHROME_DESCRIPTION = BROWSER_OPEN_DESCRIPTION_CHROME
    ARGUMENTS = BrowserOpenArguments
    METHOD = "open"


class BrowserNavigateTool(BrowserTool[BrowserNavigateArguments]):
    code_mode_result = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)
    NAME = "browser_navigate"
    DISPLAY_NAME = "Navigate Page"
    DESCRIPTION = BROWSER_NAVIGATE_DESCRIPTION
    ARGUMENTS = BrowserNavigateArguments
    METHOD = "navigate"


class BrowserSnapshotTool(BrowserTool[BrowserSnapshotArguments]):
    code_mode_result = CodeModeResultSpec(
        kind=CodeModeResultKind.TEXT, annotation="str"
    )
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
    code_mode_result = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)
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
    code_mode_result = CodeModeResultSpec(kind=CodeModeResultKind.JSON_OBJECT)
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
