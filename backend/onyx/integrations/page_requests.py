"""The data requests of a hosted page. A request is one read action of one
integration with fixed arguments. The page asks for it by name, and it runs
on the login of the page's owner, whoever opens the page and whoever
published the list."""

import hashlib
import json
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from enum import Enum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, InstanceOf, JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolOutcome
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.db.chat import get_chat_artifact_file
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    IntegrationActionPolicyValue,
    IntegrationAuthMode,
    IntegrationKind,
)
from onyx.db.hosted_page import (
    get_page_shares,
    is_hosted_page,
    lock_page_and_owner__no_commit,
    user_can_edit_hosted_page,
)
from onyx.db.hosted_page_data import HOSTED_PAGE_DATA_MAX_DEPTH, is_deeper_than
from onyx.db.hosted_page_request import (
    NewPageRequest,
    PageRequestPins,
    get_page_owner_id,
    get_page_request,
    list_page_requests,
    page_requests_wait_for_owner,
    replace_page_requests__no_commit,
)
from onyx.db.integration import get_integration_action, list_integration_actions
from onyx.db.integration_access import (
    get_integration_enabled_at,
    load_user_integration_states,
)
from onyx.db.integration_connection import get_connection
from onyx.db.integration_policy import get_policy_rows
from onyx.db.models import HostedPageRequest, IntegrationAction, User
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.action_call import build_action_tool, run_action_tool
from onyx.integrations.call_credentials import resolve_call_credentials
from onyx.integrations.connections import ConnectionProblem
from onyx.integrations.models import (
    INTEGRATION_ENTRY_ID_PREFIX,
    ActionSettings,
    ApprovalMode,
    EffectivePolicy,
    PolicyRows,
)
from onyx.integrations.policy import resolve_action_policies
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.llm.models import ToolResult
from onyx.server.query_and_chat.models import HostedPageShares
from onyx.server.settings.store import load_page_data_requests_enabled
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CustomToolCallSummary,
    CustomToolUserFileSnapshot,
    ToolCallLimits,
)
from onyx.tools.tool_implementations.mcp.results import own_output
from onyx.tools.tool_implementations.sandbox.models import PublishedFileView
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_json_like
from onyx.utils.threadpool_concurrency import call_later

logger = setup_logger()

PAGE_REQUESTS_MAX = 20
PAGE_REQUEST_ARGUMENTS_MAX_BYTES = 16 * 1024
# The limit of a kept result, as its stored JSON, and of the body of an
# HTTP response that gives one.
PAGE_REQUEST_RESULT_MAX_BYTES = 1024 * 1024
PAGE_REQUEST_CALL_TIMEOUT_S = 60
# How long every viewer of a page gets the result of one call, or the answer
# that its result is too large.
PAGE_REQUEST_KEPT_S = 15 * 60
# How long every viewer gets the failure of one call, so that a request that
# fails does not call the app again for each run.
PAGE_REQUEST_FAILURE_KEPT_S = 60
# How long a run waits for the call of another run of the same request
# before it answers `in_progress`. A run that waits holds its thread, and a
# database connection only for each short read.
PAGE_REQUEST_WAIT_S = 3
_WAIT_POLL_S = 0.5
# The claim of a call outlasts the call's time limit and a slow connection.
_CALL_CLAIM_S = PAGE_REQUEST_CALL_TIMEOUT_S + 15
_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
# How many action names an error lists for the model to pick from.
_LISTED_ACTIONS = 30


class PageRequestStopCause(str, Enum):
    """Why a data request cannot run now."""

    OWNER_INACTIVE = "owner_inactive"
    ACTION_UNAVAILABLE = "action_unavailable"
    NOT_A_READ = "not_a_read"
    NO_ACCESS = "no_access"
    POLICY = "policy"
    NOT_CONNECTED = "not_connected"
    DEFINITION_CHANGED = "definition_changed"
    CONNECTION_CHANGED = "connection_changed"
    TURNED_OFF = "turned_off"
    OWNER_CHANGED = "owner_changed"


STOP_CAUSE_DETAIL: dict[PageRequestStopCause, str] = {
    PageRequestStopCause.OWNER_INACTIVE: "The artifact's owner is not an active user.",
    PageRequestStopCause.ACTION_UNAVAILABLE: (
        "The action is gone or not available now."
    ),
    PageRequestStopCause.NOT_A_READ: (
        "The integration does not mark the action as a read action."
    ),
    PageRequestStopCause.NO_ACCESS: (
        "The artifact's owner has no access to the integration, or turned it off."
    ),
    PageRequestStopCause.POLICY: (
        "A rule of an admin or of the artifact's owner blocks the action or "
        "requires approval for it."
    ),
    PageRequestStopCause.NOT_CONNECTED: (
        "The integration needs a sign-in before the artifact's owner can use it."
    ),
    PageRequestStopCause.DEFINITION_CHANGED: (
        "The action changed after the data requests were published."
    ),
    PageRequestStopCause.CONNECTION_CHANGED: (
        "The artifact's owner connected the integration again, or removed the "
        "connection, after the data requests were published."
    ),
    PageRequestStopCause.TURNED_OFF: (
        "An admin turned off the data requests of published artifacts."
    ),
    PageRequestStopCause.OWNER_CHANGED: (
        "The artifact has a new owner, who did not turn on the data requests yet."
    ),
}


class PageRequestSpec(BaseModel):
    """One data request as a publish declares it."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        pattern=_NAME_PATTERN,
        description="The name that the artifact asks for the request by: lower case "
        "letters, digits and `_`, such as `open_issues`.",
    )
    integration: str = Field(
        description=f"The id of the app, `{INTEGRATION_ENTRY_ID_PREFIX}<number>`, "
        "as its `server_id` or `connector_id` gives it."
    )
    action: str = Field(
        description="The name of one read action of the app, as the app names "
        "it, such as `list_issues`."
    )
    arguments: dict[str, JsonValue] = Field(
        default_factory=dict,
        description="The arguments that each run of the request sends.",
    )


class ApprovedPageRequest(BaseModel):
    name: str
    app: str
    action: str
    arguments: dict[str, JsonValue]
    integration_id: int
    action_id: int


class PageRequestsApproval(BaseModel):
    """What the approval card of a publish of data requests shows, and what
    the approved publish stores: the whole list of the page."""

    kind: Literal["hosted_page_requests"] = "hosted_page_requests"
    page: str
    requests: list[ApprovedPageRequest]
    artifact_id: UUID
    # The page's version when the card was made: the publish stores the list
    # only while this is still the newest version.
    version: int


def definition_hash(action: IntegrationAction) -> str:
    """A digest of what a call of the action sends and of its read mark. A
    new description or display name does not change it."""
    return hashlib.sha256(
        json.dumps(
            [
                action.key,
                action.mcp_server_id,
                action.read_only,
                action.input_schema,
                action.http_method,
                action.path_template,
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()


def page_request_pins(
    db_session: Session, owner: User, action: IntegrationAction
) -> PageRequestPins:
    integration = action.integration
    # A sign-in or a new key of the owner's own connection turns the
    # integration on again, which sets `enabled_at`. A token refresh does not.
    own_sign_in = integration.auth_mode is IntegrationAuthMode.INDIVIDUAL
    connection = (
        get_connection(db_session, integration.id, owner.id) if own_sign_in else None
    )
    return PageRequestPins(
        owner_id=owner.id,
        definition_hash=definition_hash(action),
        connection_id=connection.id if connection is not None else None,
        connection_enabled_at=(
            get_integration_enabled_at(db_session, owner.id, integration.id)
            if own_sign_in
            else None
        ),
    )


def page_request_problem(
    db_session: Session,
    owner: User,
    action: IntegrationAction | None,
    pinned: PageRequestPins | None,
) -> PageRequestStopCause | None:
    """The one rule of data requests: why a page of `owner` cannot run the
    action on the owner's login now, or None. With `pinned`, the pins of a
    request's publish, a request also stops when one of them differs now."""
    if not load_page_data_requests_enabled():
        return PageRequestStopCause.TURNED_OFF
    # The list was approved for the login of the owner at the publish. A new
    # owner's login reads nothing until that owner turns the list on.
    if pinned is not None and pinned.owner_id != owner.id:
        return PageRequestStopCause.OWNER_CHANGED
    if not owner.is_active:
        return PageRequestStopCause.OWNER_INACTIVE
    if action is None or not action.available:
        return PageRequestStopCause.ACTION_UNAVAILABLE
    if action.read_only is not True:
        return PageRequestStopCause.NOT_A_READ
    integration = action.integration
    states = load_user_integration_states([owner.id], db_session, [integration.id])
    if not states or not states[0].turned_on:
        return PageRequestStopCause.NO_ACCESS
    # No person approves a run, so only Allow runs. The owner's saved Always
    # allow does not count, as for a scheduled task: an admin's Ask stops the
    # request. The owner's own Ask or Blocked stops it too.
    rows = get_policy_rows(db_session, integration.id, owner.id)
    own = rows.user.get(action.id, rows.user.get(None))
    policy = resolve_action_policies(
        db_session,
        integration=integration,
        actions=[action],
        action_ids=[action.id],
        user_id=owner.id,
        link_settings=ActionSettings(),
        approval_mode=ApprovalMode.NO_APPROVER,
        chat_session_id=None,
        policy_rows=PolicyRows(
            admin=rows.admin,
            user={}
            if own is None or own is IntegrationActionPolicyValue.ALLOW
            else {action.id: own},
        ),
    )[action.id]
    if policy is not EffectivePolicy.ALLOW:
        return PageRequestStopCause.POLICY
    credentials = resolve_call_credentials(
        integration, owner, db_session, refresh=False
    )
    if isinstance(credentials, ConnectionProblem):
        return PageRequestStopCause.NOT_CONNECTED
    if pinned is None:
        return None
    current = page_request_pins(db_session, owner, action)
    if pinned.definition_hash != current.definition_hash:
        return PageRequestStopCause.DEFINITION_CHANGED
    if pinned != current:
        return PageRequestStopCause.CONNECTION_CHANGED
    return None


def same_json(left: JsonValue, right: JsonValue) -> bool:
    """Whether two JSON values are the same. `==` takes true for 1 and false
    for 0, also inside a list or an object, and this does not."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            same_json(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(same_json, left, right))
    return left == right


def stored_pins(request: HostedPageRequest) -> PageRequestPins:
    return PageRequestPins(
        owner_id=request.owner_id,
        definition_hash=request.definition_hash,
        connection_id=request.connection_id,
        connection_enabled_at=request.connection_enabled_at,
    )


def _page_not_found() -> OnyxError:
    return OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")


def _editable_page(
    db_session: Session, artifact_id: UUID, user: User
) -> PublishedFileView:
    """The newest version of a page that `user` may publish to, or of a
    file of the user's own that the same call hosts as a page."""
    found = get_chat_artifact_file(db_session, artifact_id, None)
    if found is None:
        raise _page_not_found()
    may_publish = (
        user_can_edit_hosted_page(db_session, artifact_id, user)
        if is_hosted_page(db_session, artifact_id)
        else found[0].user_id == user.id
    )
    if not may_publish:
        raise _page_not_found()
    return found[1]


def page_owner(db_session: Session, artifact_id: UUID, *, lock: bool = False) -> User:
    """The user whose login the page's data requests run on, also when
    another user publishes the list. With `lock`, the artifact is a hosted
    page, and it and its page stay locked until the transaction ends."""
    owner_id = (
        lock_page_and_owner__no_commit(db_session, artifact_id)
        if lock
        else get_page_owner_id(db_session, artifact_id)
    )
    owner = fetch_user_by_id(db_session, owner_id) if owner_id is not None else None
    if owner is None:
        raise _page_not_found()
    return owner


def _stored_action(
    db_session: Session, request: HostedPageRequest
) -> IntegrationAction | None:
    if request.integration_action_id is None:
        return None
    return get_integration_action(request.integration_action_id, db_session)


def _check_list(specs: Sequence[PageRequestSpec]) -> None:
    if len(specs) > PAGE_REQUESTS_MAX:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"An artifact can have at most {PAGE_REQUESTS_MAX} data requests.",
        )
    names = [spec.name for spec in specs]
    if len(names) != len(set(names)):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Each data request needs a name of its own."
        )
    for spec in specs:
        # First: a dump or a compare of deeper arguments can end in a RecursionError.
        if is_deeper_than(spec.arguments, HOSTED_PAGE_DATA_MAX_DEPTH):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"The arguments of the data request {spec.name!r} can have at "
                f"most {HOSTED_PAGE_DATA_MAX_DEPTH} levels of lists and objects.",
            )
        if len(json.dumps(spec.arguments).encode()) > PAGE_REQUEST_ARGUMENTS_MAX_BYTES:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"The arguments of the data request {spec.name!r} can have at "
                f"most {PAGE_REQUEST_ARGUMENTS_MAX_BYTES >> 10} KB.",
            )
        # The stored list must be the list that the approval card showed.
        if sanitize_json_like(spec.arguments) != spec.arguments:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                f"The arguments of the data request {spec.name!r} have text "
                "that Onyx cannot store.",
            )


def _declared_action(
    db_session: Session, owner: User, spec: PageRequestSpec
) -> IntegrationAction:
    """The one available action that the declared request names."""
    integration_id = spec.integration.removeprefix(INTEGRATION_ENTRY_ID_PREFIX)
    actions = (
        [
            action
            for action in list_integration_actions(int(integration_id), db_session)
            if action.available
        ]
        if integration_id.isdecimal()
        and load_user_integration_states([owner.id], db_session, [int(integration_id)])
        else []
    )
    if not actions:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Data request {spec.name!r}: {spec.integration!r} is not an app "
            "that the artifact's owner can use.",
        )
    matches = [action for action in actions if action.key == spec.action]
    if len(matches) == 1:
        return matches[0]
    read_actions = sorted(action.key for action in actions if action.read_only is True)
    raise OnyxError(
        OnyxErrorCode.INVALID_INPUT,
        f"Data request {spec.name!r}: {actions[0].integration.name} has no "
        f"single action {spec.action!r}. Its read actions: "
        f"{', '.join(read_actions[:_LISTED_ACTIONS]) or 'none'}.",
    )


def _listable_action(
    db_session: Session, owner: User, action: IntegrationAction | None, name: str
) -> IntegrationAction:
    cause = page_request_problem(db_session, owner, action, None)
    if cause is not None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Data request {name!r} cannot be published: {STOP_CAUSE_DETAIL[cause]}",
        )
    if action is None:
        raise RuntimeError("Bug: the rule passed a data request with no action")
    return action


def _is_live_list(
    db_session: Session,
    owner: User,
    live: Sequence[HostedPageRequest],
    wanted: Sequence[ApprovedPageRequest],
) -> bool:
    """Whether the page's stored requests are the wanted list, and each one
    can run."""
    stored = {row.name: row for row in live}
    if len(stored) != len(wanted) or not all(
        (row := stored.get(request.name)) is not None
        and row.integration_action_id == request.action_id
        and same_json(row.arguments, request.arguments)
        for request in wanted
    ):
        return False
    return all(
        page_request_problem(
            db_session, owner, _stored_action(db_session, row), stored_pins(row)
        )
        is None
        for row in live
    )


def plan_page_requests(
    db_session: Session,
    artifact_id: UUID,
    user: User,
    specs: Sequence[PageRequestSpec],
) -> PageRequestsApproval | None:
    """What `user` approves to make `specs` the data requests of the page's
    newest version. None when the page already has exactly this list and each
    request of it can run, so there is nothing to approve. Raises NOT_FOUND
    for a page that the user may not publish to, and INVALID_INPUT for a
    request that cannot be listed."""
    page = _editable_page(db_session, artifact_id, user)
    if page.version is None:
        raise _page_not_found()
    _check_list(specs)
    owner = page_owner(db_session, artifact_id)
    requests: list[ApprovedPageRequest] = []
    for spec in specs:
        action = _listable_action(
            db_session, owner, _declared_action(db_session, owner, spec), spec.name
        )
        requests.append(
            ApprovedPageRequest(
                name=spec.name,
                app=action.integration.name,
                action=action.display_name,
                arguments=spec.arguments,
                integration_id=action.integration_id,
                action_id=action.id,
            )
        )
    live = list_page_requests(db_session, artifact_id, page.version)
    if _is_live_list(db_session, owner, live, requests):
        return None
    return PageRequestsApproval(
        page=page.title or page.name,
        requests=requests,
        artifact_id=artifact_id,
        version=page.version,
    )


def publish_page_requests__no_commit(
    db_session: Session, approval: PageRequestsApproval, *, approver: User
) -> None:
    """Stores the list that `approver` approved for the page's newest version,
    to run on the owner's login. A list that waits for its owner still waits
    unless the owner approves. CONFLICT for a newer version than the card's."""
    # A stop of the hosting and a publish of a file version wait.
    owner = page_owner(db_session, approval.artifact_id, lock=True)
    page = _editable_page(db_session, approval.artifact_id, approver)
    if page.version != approval.version:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "The artifact has a newer version than the approved data requests. "
            "Publish them again.",
        )
    waits_for_owner = approver.id != owner.id and page_requests_wait_for_owner(
        db_session, approval.artifact_id, approval.version, owner.id
    )
    if waits_for_owner and not approval.requests:
        # With no request left, nothing would keep the page waiting.
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "The artifact's data requests wait for its owner, who turns them on "
            "or removes them.",
        )
    requests: list[NewPageRequest] = []
    for request in approval.requests:
        action = _listable_action(
            db_session,
            owner,
            get_integration_action(request.action_id, db_session),
            request.name,
        )
        requests.append(
            NewPageRequest(
                name=request.name,
                integration_action_id=action.id,
                arguments=request.arguments,
                pins=page_request_pins(db_session, owner, action).model_copy(
                    update={"owner_id": None if waits_for_owner else owner.id}
                ),
            )
        )
    replace_page_requests__no_commit(
        db_session, approval.artifact_id, approval.version, requests
    )


class PageRequestReview(BaseModel):
    """One data request of a page's newest version as its owner reviews it:
    what it reads, and why it does not run now."""

    name: str
    # None: the action is gone.
    app: str | None
    action: str | None
    arguments: dict[str, JsonValue]
    cause: PageRequestStopCause | None


class PageRequestsReview(BaseModel):
    """What a page's owner reviews before the owner's login reads data for
    the page (GET /chat/pages/{artifact_id}/requests)."""

    # The version that has these requests. A turn-on names it.
    version: int
    shares: HostedPageShares
    requests: list[PageRequestReview]
    # The page got this owner after the list was approved.
    waits_for_owner: bool


def review_page_requests(
    db_session: Session, artifact_id: UUID, owner: User
) -> PageRequestsReview:
    """The review of the hosted page of `owner`. The caller checks that the
    user owns the page."""
    page = _editable_page(db_session, artifact_id, owner)
    if page.version is None:
        raise _page_not_found()
    requests: list[PageRequestReview] = []
    for row in list_page_requests(db_session, artifact_id, page.version):
        action = _stored_action(db_session, row)
        cause = page_request_problem(db_session, owner, action, stored_pins(row))
        if cause is PageRequestStopCause.OWNER_CHANGED:
            # What else keeps the request off on this owner's login, if anything.
            cause = page_request_problem(db_session, owner, action, None) or cause
        requests.append(
            PageRequestReview(
                name=row.name,
                app=action.integration.name if action is not None else None,
                action=action.display_name if action is not None else None,
                arguments=row.arguments,
                cause=cause,
            )
        )
    return PageRequestsReview(
        version=page.version,
        shares=get_page_shares(db_session, [artifact_id])[artifact_id],
        requests=requests,
        waits_for_owner=page_requests_wait_for_owner(
            db_session, artifact_id, page.version, owner.id
        ),
    )


def turn_on_page_requests__no_commit(
    db_session: Session, artifact_id: UUID, owner: User, *, version: int
) -> bool:
    """`owner` approves the list of `version`, the one that the owner
    reviewed. It pins a list that waits for its owner, and only when the rule
    lists each request on this owner's login now. False: it changed nothing.
    CONFLICT when the page has a newer version, whose list can differ."""
    if page_owner(db_session, artifact_id, lock=True).id != owner.id:
        raise _page_not_found()
    page = _editable_page(db_session, artifact_id, owner)
    if page.version is None:
        raise _page_not_found()
    if page.version != version:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "The artifact has a newer version. Review its data requests again.",
        )
    rows = list_page_requests(db_session, artifact_id, page.version)
    if all(row.owner_id == owner.id for row in rows):
        return False
    requests: list[NewPageRequest] = []
    for row in rows:
        action = _stored_action(db_session, row)
        if (
            action is None
            or page_request_problem(db_session, owner, action, None) is not None
        ):
            return False
        requests.append(
            NewPageRequest(
                name=row.name,
                integration_action_id=action.id,
                arguments=row.arguments,
                pins=page_request_pins(db_session, owner, action),
            )
        )
    replace_page_requests__no_commit(db_session, artifact_id, page.version, requests)
    return True


class PageRequestErrorReason(str, Enum):
    """Why a run of a data request gave no result: the `reason` of its error.
    The error of a stopped request also has a `cause`, a
    PageRequestStopCause. After `in_progress` the caller asks again."""

    UNKNOWN_REQUEST = "unknown_request"
    STALE_VERSION = "stale_version"
    STOPPED = "stopped"
    FAILED = "failed"
    TOO_LARGE = "too_large"
    IN_PROGRESS = "in_progress"


class PageRequestData(BaseModel):
    """The result of one call of a data request."""

    result: JsonValue
    fetched_at: datetime


class _CallFailure(str, Enum):
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    TOO_LARGE = "too_large"


_FAILURE_ERRORS: dict[_CallFailure, tuple[OnyxErrorCode, PageRequestErrorReason]] = {
    _CallFailure.FAILED: (OnyxErrorCode.BAD_GATEWAY, PageRequestErrorReason.FAILED),
    _CallFailure.TIMED_OUT: (
        OnyxErrorCode.GATEWAY_TIMEOUT,
        PageRequestErrorReason.FAILED,
    ),
    _CallFailure.TOO_LARGE: (
        OnyxErrorCode.BAD_GATEWAY,
        PageRequestErrorReason.TOO_LARGE,
    ),
}


class _CallOutcome(BaseModel):
    """What Onyx keeps of one call: its result, or its failure with the
    text of the error."""

    data: PageRequestData | None = None
    failure: _CallFailure | None = None
    detail: str = ""

    @property
    def kept_seconds(self) -> int:
        # A call that failed can work the next time. A result that is too
        # large stays too large.
        if self.failure in (_CallFailure.FAILED, _CallFailure.TIMED_OUT):
            return PAGE_REQUEST_FAILURE_KEPT_S
        return PAGE_REQUEST_KEPT_S


class _CheckedRequest(BaseModel):
    """A stored request that the rule passed, with what its call needs."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    request: InstanceOf[HostedPageRequest]
    owner: InstanceOf[User]
    action: InstanceOf[IntegrationAction]


def _run_error(
    code: OnyxErrorCode,
    reason: PageRequestErrorReason,
    detail: str,
    cause: PageRequestStopCause | None = None,
) -> OnyxError:
    extra: dict[str, object] = {"reason": reason.value}
    if cause is not None:
        extra["cause"] = cause.value
    return OnyxError(code, detail, extra=extra)


def _stopped(cause: PageRequestStopCause) -> OnyxError:
    return _run_error(
        OnyxErrorCode.CONFLICT,
        PageRequestErrorReason.STOPPED,
        f"This data request is stopped. {STOP_CAUSE_DETAIL[cause]}",
        cause,
    )


def _in_progress() -> OnyxError:
    return _run_error(
        OnyxErrorCode.CONFLICT,
        PageRequestErrorReason.IN_PROGRESS,
        "Another run of this data request still waits for its answer. Ask again.",
    )


def _checked_request(
    db_session: Session, artifact_id: UUID, version: int, name: str
) -> _CheckedRequest:
    """The request `name` of the page's version, after the rule passed it
    with the pins of its publish."""
    request = get_page_request(db_session, artifact_id, version, name)
    if request is None:
        raise _run_error(
            OnyxErrorCode.NOT_FOUND,
            PageRequestErrorReason.UNKNOWN_REQUEST,
            f"The artifact has no data request {name!r}.",
        )
    owner = page_owner(db_session, artifact_id)
    action = _stored_action(db_session, request)
    cause = page_request_problem(db_session, owner, action, stored_pins(request))
    if cause is not None:
        raise _stopped(cause)
    if action is None:
        raise RuntimeError("Bug: the rule passed a data request with no action")
    return _CheckedRequest(request=request, owner=owner, action=action)


def kept_result_key(request: HostedPageRequest) -> str:
    """The cache key of what Onyx keeps of the request's call. It names what
    a call sends and the pins of the publish, so a request that a publish
    changed never gets the result of the request before it."""
    digest = hashlib.sha256(
        json.dumps(
            [
                request.integration_action_id,
                request.arguments,
                stored_pins(request).model_dump(mode="json"),
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return f"hosted_page_request:{request.artifact_id}:{digest}"


def _kept_outcome(cache: CacheBackend, key: str) -> _CallOutcome | None:
    kept = cache.get(key)
    return None if kept is None else _CallOutcome.model_validate_json(kept)


def _answer(outcome: _CallOutcome) -> PageRequestData:
    if outcome.data is not None:
        return outcome.data
    if outcome.failure is None:
        raise RuntimeError("Bug: a kept call has no result and no failure")
    code, reason = _FAILURE_ERRORS[outcome.failure]
    raise _run_error(code, reason, outcome.detail)


def _run_within_limit(
    tool: Tool, arguments: dict[str, JsonValue], call_id: str
) -> ToolOutcome | None:
    """The outcome of the call, or None when it did not end within
    PAGE_REQUEST_CALL_TIMEOUT_S. The call runs in the caller's thread. At the
    limit it is cancelled, and an HTTP request ends, because its waits and
    the read of its response stop there."""
    deadline = time.monotonic() + PAGE_REQUEST_CALL_TIMEOUT_S
    cancellation = CancellationSignal()
    stop_timer = call_later(
        PAGE_REQUEST_CALL_TIMEOUT_S, lambda: cancellation.cancel("deadline")
    )
    try:
        outcome = run_action_tool(
            tool,
            arguments,
            call_id=call_id,
            cancellation=cancellation,
            limits=ToolCallLimits(
                max_response_bytes=PAGE_REQUEST_RESULT_MAX_BYTES, deadline=deadline
            ),
        )
    except AgentCancelled:
        return None
    finally:
        stop_timer()
    failed = not isinstance(outcome, ToolResult) or outcome.is_error
    return None if failed and time.monotonic() >= deadline else outcome


def _failed_call(app: str) -> _CallOutcome:
    return _CallOutcome(
        failure=_CallFailure.FAILED, detail=f"The call to {app} failed."
    )


def _call_outcome(outcome: ToolOutcome | None, app: str) -> _CallOutcome:
    if outcome is None:
        return _CallOutcome(
            failure=_CallFailure.TIMED_OUT, detail=f"{app} did not answer in time."
        )
    too_large = _CallOutcome(
        failure=_CallFailure.TOO_LARGE,
        detail=f"The result of {app} is larger than "
        f"{PAGE_REQUEST_RESULT_MAX_BYTES >> 20} MiB.",
    )
    details = outcome.details if isinstance(outcome, ToolResult) else None
    if isinstance(details, CustomToolCallSummary) and details.response_too_large:
        return too_large
    if (
        not isinstance(outcome, ToolResult)
        or outcome.is_error
        or not isinstance(details, CustomToolCallSummary)
        # A page reads JSON: a file that the call returned is no result.
        or isinstance(details.tool_result, CustomToolUserFileSnapshot)
    ):
        return _failed_call(app)
    result = details.tool_result
    if details.integration_kind is IntegrationKind.MCP and isinstance(result, dict):
        result = own_output(result)
    data = PageRequestData(result=result, fetched_at=datetime.now(timezone.utc))
    if len(data.model_dump_json().encode()) > PAGE_REQUEST_RESULT_MAX_BYTES:
        return too_large
    return _CallOutcome(data=data)


def _call(artifact_id: UUID, version: int, name: str, key: str) -> _CallOutcome:
    """Checks the request again and makes its one call on the owner's
    login. Raises the error of a stopped request."""
    # A short session: the call to the integration holds no database
    # connection.
    with get_session_with_current_tenant() as db_session:
        checked = _checked_request(db_session, artifact_id, version, name)
        # A publish changed the request after the caller read it. The next
        # run reads the new request.
        if kept_result_key(checked.request) != key:
            raise _in_progress()
        integration = checked.action.integration
        app = integration.name
        credentials = resolve_call_credentials(integration, checked.owner, db_session)
        if isinstance(credentials, ConnectionProblem):
            raise _stopped(PageRequestStopCause.NOT_CONNECTED)
        try:
            tool = build_action_tool(
                checked.owner, integration, checked.action, credentials, db_session
            )
        except OnyxError:
            # The text names settings of the integration, which a viewer of
            # the page must not get.
            logger.warning(
                "Data request %s of page %s has no tool for its call",
                name,
                artifact_id,
                exc_info=True,
            )
            return _failed_call(app)
        if tool is None:
            raise _stopped(PageRequestStopCause.ACTION_UNAVAILABLE)
        arguments = dict(checked.request.arguments)
    outcome = _call_outcome(
        _run_within_limit(tool, arguments, f"page-request-{artifact_id}-{name}"), app
    )
    if outcome.failure is not None:
        logger.warning(
            "Data request %s of page %s got no result: %s",
            name,
            artifact_id,
            outcome.failure.value,
        )
    return outcome


def _checked_key(artifact_id: UUID, version: int, name: str) -> str:
    """The key of what Onyx keeps of the request, after the rule passed the
    request. Raises the error of a stopped request."""
    with get_session_with_current_tenant() as db_session:
        return kept_result_key(
            _checked_request(db_session, artifact_id, version, name).request
        )


def _check_again(artifact_id: UUID, version: int, name: str, key: str) -> None:
    """The request can stop, or a publish can change it, during a wait or a
    call: the rule runs again right before the answer."""
    if _checked_key(artifact_id, version, name) != key:
        raise _in_progress()


def run_page_request(
    artifact_id: UUID, name: str, *, version: int, newest_version: int
) -> PageRequestData:
    """The result of the data request `name` of a hosted page, for a caller
    who may open the page and whose page shows `version`. Only a request of
    the newest version runs, and only while the rule passes it. Onyx keeps
    what one call gave, also its failure, and every caller gets it. Callers
    of a request with nothing kept make one call between them: one caller
    makes it, and the others wait PAGE_REQUEST_WAIT_S for its answer and
    then get `in_progress`. Raises OnyxError with a `reason`, a
    PageRequestErrorReason."""
    if version != newest_version:
        raise _run_error(
            OnyxErrorCode.CONFLICT,
            PageRequestErrorReason.STALE_VERSION,
            "The artifact has a newer version. Load the artifact again.",
        )
    key = _checked_key(artifact_id, version, name)
    cache = get_cache_backend()
    claim = f"{key}:call"
    claimant = uuid4().hex
    wait_until = time.monotonic() + PAGE_REQUEST_WAIT_S
    waited = False
    while True:
        kept = _kept_outcome(cache, key)
        if kept is not None:
            if waited:
                _check_again(artifact_id, version, name, key)
            return _answer(kept)
        # A key with an expiry, not a lock: on the PostgreSQL cache a lock
        # holds a database connection for the length of the call.
        if cache.set_if_absent(claim, claimant, ex=_CALL_CLAIM_S):
            try:
                # Another run can end its call between the read and the claim.
                if not cache.exists(key):
                    outcome = _call(artifact_id, version, name, key)
                    _check_again(artifact_id, version, name, key)
                    cache.set(key, outcome.model_dump_json(), ex=outcome.kept_seconds)
                    return _answer(outcome)
            finally:
                cache.delete_if_value(claim, claimant.encode())
        elif time.monotonic() >= wait_until:
            raise _in_progress()
        else:
            time.sleep(_WAIT_POLL_S)
        waited = True
