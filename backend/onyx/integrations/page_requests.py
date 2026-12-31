"""The data requests of a hosted page. A request is one read action of one
integration with fixed arguments. The page asks for it by name, and it runs
on the login of the user who has the page open, after that user approved the
page's list."""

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
    get_page_publisher_id,
    is_hosted_page,
    lock_hosted_page__no_commit,
    lock_page_and_owner__no_commit,
    user_can_edit_hosted_page,
)
from onyx.db.hosted_page_data import HOSTED_PAGE_DATA_MAX_DEPTH, is_deeper_than
from onyx.db.hosted_page_request import (
    NewPageRequest,
    approve_page_requests__no_commit,
    get_approval_hash,
    get_page_request,
    get_page_request_integration_ids,
    list_page_requests,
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
from onyx.oauth.authorization_attempt import canonical_json_fingerprint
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
# How long a user gets the result of one call on that user's login, or the
# answer that its result is too large.
PAGE_REQUEST_KEPT_S = 15 * 60
# How long a user gets the failure of one call, so that a request that fails
# does not call the app again for each run.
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
    """Why a data request cannot run now for a user."""

    ACTION_UNAVAILABLE = "action_unavailable"
    NOT_A_READ = "not_a_read"
    NO_ACCESS = "no_access"
    POLICY = "policy"
    NOT_CONNECTED = "not_connected"
    DEFINITION_CHANGED = "definition_changed"
    TURNED_OFF = "turned_off"
    NOT_APPROVED = "not_approved"


STOP_CAUSE_DETAIL: dict[PageRequestStopCause, str] = {
    PageRequestStopCause.ACTION_UNAVAILABLE: (
        "The action is gone or not available now."
    ),
    PageRequestStopCause.NOT_A_READ: (
        "The integration does not mark the action as a read action."
    ),
    PageRequestStopCause.NO_ACCESS: (
        "The user has no access to the integration, or turned it off."
    ),
    PageRequestStopCause.POLICY: (
        "A rule of an admin or of the user blocks the action or requires "
        "approval for it."
    ),
    PageRequestStopCause.NOT_CONNECTED: (
        "The integration needs a sign-in before the user can use it."
    ),
    PageRequestStopCause.DEFINITION_CHANGED: (
        "The action changed after the data requests were published."
    ),
    PageRequestStopCause.TURNED_OFF: (
        "An admin turned off the data requests of published artifacts."
    ),
    PageRequestStopCause.NOT_APPROVED: (
        "The user did not approve the artifact's data requests."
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
    new description or display name does not change it. Stored with each
    request: a change of its inputs stops every request until a new publish."""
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


def page_request_problem(
    db_session: Session,
    user: User,
    action: IntegrationAction | None,
    published_definition: str | None,
) -> PageRequestStopCause | None:
    """The one rule of data requests: why a page cannot run the action on
    the login of `user` now, or None. With `published_definition`, the digest
    that a request's publish stored, a request also stops when its action is
    not what the publish saw."""
    if not load_page_data_requests_enabled():
        return PageRequestStopCause.TURNED_OFF
    if action is None or not action.available:
        return PageRequestStopCause.ACTION_UNAVAILABLE
    if action.read_only is not True:
        return PageRequestStopCause.NOT_A_READ
    integration = action.integration
    states = load_user_integration_states([user.id], db_session, [integration.id])
    if not states or not states[0].turned_on:
        return PageRequestStopCause.NO_ACCESS
    # The user approves the page's list once, not each run, so only Allow
    # runs. The user's saved Always allow does not count, as for a scheduled
    # task: an admin's Ask stops the request. The user's own Ask or Blocked
    # stops it too.
    rows = get_policy_rows(db_session, integration.id, user.id)
    own = rows.user.get(action.id, rows.user.get(None))
    policy = resolve_action_policies(
        db_session,
        integration=integration,
        actions=[action],
        action_ids=[action.id],
        user_id=user.id,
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
    credentials = resolve_call_credentials(integration, user, db_session, refresh=False)
    if isinstance(credentials, ConnectionProblem):
        return PageRequestStopCause.NOT_CONNECTED
    if published_definition not in (None, definition_hash(action)):
        return PageRequestStopCause.DEFINITION_CHANGED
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


def _shown_requests(
    db_session: Session, user_id: UUID, artifact_id: UUID, version: int
) -> set[str]:
    """The names of the version's requests on an integration that the user
    has access to. A user learns only the name of each other request."""
    integration_ids = get_page_request_integration_ids(db_session, artifact_id, version)
    usable = {
        state.integration_id
        for state in load_user_integration_states(
            [user_id], db_session, set(integration_ids.values())
        )
    }
    return {
        name
        for name, integration_id in integration_ids.items()
        if integration_id in usable
    }


def approval_hash(
    db_session: Session,
    user_id: UUID,
    artifact_id: UUID,
    version: int,
    requests: Sequence[HostedPageRequest],
) -> str:
    """A digest of what a user approves for a page: who published the
    version, and what each request that the user is shown reads. Stored with
    each approval: a change of its inputs asks the user again."""
    shown = _shown_requests(db_session, user_id, artifact_id, version)
    publisher = get_page_publisher_id(db_session, artifact_id, version)
    return canonical_json_fingerprint(
        [
            str(publisher) if publisher is not None else None,
            [
                [
                    request.name,
                    request.integration_action_id,
                    request.arguments,
                    request.definition_hash,
                ]
                for request in sorted(requests, key=lambda request: request.name)
                if request.name in shown
            ],
        ]
    )


def _is_approved(
    db_session: Session,
    user_id: UUID,
    artifact_id: UUID,
    version: int,
    requests: Sequence[HostedPageRequest],
) -> bool:
    return get_approval_hash(db_session, artifact_id, user_id) == approval_hash(
        db_session, user_id, artifact_id, version, requests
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
    db_session: Session, user: User, spec: PageRequestSpec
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
        and load_user_integration_states([user.id], db_session, [int(integration_id)])
        else []
    )
    if not actions:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Data request {spec.name!r}: {spec.integration!r} is not an app "
            "that the user can use.",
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
    db_session: Session, user: User, action: IntegrationAction | None, name: str
) -> IntegrationAction:
    cause = page_request_problem(db_session, user, action, None)
    if cause is not None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Data request {name!r} cannot be published: {STOP_CAUSE_DETAIL[cause]}",
        )
    if action is None:
        raise RuntimeError("Bug: the rule passed a data request with no action")
    return action


def _has_list(
    db_session: Session,
    live: Sequence[HostedPageRequest],
    specs: Sequence[PageRequestSpec],
) -> bool:
    """Whether the page's stored requests are exactly `specs`, each with its
    action as the publish saw it, so a publish of them changes nothing. It
    asks nothing of the publisher's own access: an editor who cannot use an
    app can still name the list that the page has."""
    stored = {row.name: row for row in live}
    if len(stored) != len(specs):
        return False
    for spec in specs:
        row = stored.get(spec.name)
        action = _stored_action(db_session, row) if row is not None else None
        if (
            row is None
            or action is None
            or not action.available
            or action.read_only is not True
            or row.definition_hash != definition_hash(action)
            or spec.integration.removeprefix(INTEGRATION_ENTRY_ID_PREFIX)
            != str(action.integration_id)
            or spec.action != action.key
            or not same_json(row.arguments, spec.arguments)
        ):
            return False
    return True


def plan_page_requests(
    db_session: Session,
    artifact_id: UUID,
    user: User,
    specs: Sequence[PageRequestSpec],
) -> PageRequestsApproval | None:
    """What `user` approves to make `specs` the data requests of the page's
    newest version. None when the page already has exactly this list, so
    there is nothing to approve. Raises NOT_FOUND for a page that the user
    may not publish to, and INVALID_INPUT for a request of a new list that
    the user's login cannot run."""
    page = _editable_page(db_session, artifact_id, user)
    if page.version is None:
        raise _page_not_found()
    _check_list(specs)
    if _has_list(
        db_session, list_page_requests(db_session, artifact_id, page.version), specs
    ):
        return None
    requests: list[ApprovedPageRequest] = []
    for spec in specs:
        action = _listable_action(
            db_session, user, _declared_action(db_session, user, spec), spec.name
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
    return PageRequestsApproval(
        page=page.title or page.name,
        requests=requests,
        artifact_id=artifact_id,
        version=page.version,
    )


def publish_page_requests__no_commit(
    db_session: Session, approval: PageRequestsApproval, *, approver: User
) -> None:
    """Stores the list that `approver` approved for the page's newest
    version, and that approval, which lets the list run on the approver's
    login. CONFLICT for a newer version than the card's."""
    # A stop of the hosting, a publish of a file version and another publish
    # of the page's list wait.
    if lock_page_and_owner__no_commit(db_session, approval.artifact_id) is None:
        raise _page_not_found()
    page = _editable_page(db_session, approval.artifact_id, approver)
    if page.version != approval.version:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "The artifact has a newer version than the approved data requests. "
            "Publish them again.",
        )
    requests: list[NewPageRequest] = []
    for request in approval.requests:
        action = _listable_action(
            db_session,
            approver,
            get_integration_action(request.action_id, db_session),
            request.name,
        )
        requests.append(
            NewPageRequest(
                name=request.name,
                integration_action_id=action.id,
                arguments=request.arguments,
                definition_hash=definition_hash(action),
            )
        )
    replace_page_requests__no_commit(
        db_session, approval.artifact_id, approval.version, requests
    )
    approve_page_requests__no_commit(
        db_session,
        approval.artifact_id,
        approver.id,
        approval_hash(
            db_session,
            approver.id,
            approval.artifact_id,
            approval.version,
            list_page_requests(db_session, approval.artifact_id, approval.version),
        ),
    )


class PageRequestReview(BaseModel):
    """One data request of a page's newest version as a user reviews it:
    what it reads, and why it does not run on that user's login now."""

    name: str
    # None for a request on an integration that the user has no access to,
    # and for one whose action is gone: the user gets only its name.
    integration_id: int | None
    app: str | None
    action: str | None
    arguments: dict[str, JsonValue]
    cause: PageRequestStopCause | None


class PageRequestsReview(BaseModel):
    """What a user reviews before that user's login reads data for a page
    (GET /chat/pages/{artifact_id}/requests)."""

    # An approval names it.
    approval_hash: str
    approved: bool
    requests: list[PageRequestReview]


def _newest_version(db_session: Session, artifact_id: UUID) -> int:
    found = get_chat_artifact_file(db_session, artifact_id, None)
    if found is None or found[1].version is None:
        raise _page_not_found()
    return found[1].version


def review_page_requests(
    db_session: Session, artifact_id: UUID, user: User
) -> PageRequestsReview:
    """The review of the hosted page for `user`. The caller checks that the
    user can open the page."""
    version = _newest_version(db_session, artifact_id)
    rows = list_page_requests(db_session, artifact_id, version)
    shown = _shown_requests(db_session, user.id, artifact_id, version)
    requests: list[PageRequestReview] = []
    for row in rows:
        action = _stored_action(db_session, row)
        if action is None or row.name not in shown:
            requests.append(
                PageRequestReview(
                    name=row.name,
                    integration_id=None,
                    app=None,
                    action=None,
                    arguments={},
                    cause=PageRequestStopCause.ACTION_UNAVAILABLE
                    if action is None
                    else PageRequestStopCause.NO_ACCESS,
                )
            )
            continue
        requests.append(
            PageRequestReview(
                name=row.name,
                integration_id=action.integration_id,
                app=action.integration.name,
                action=action.display_name,
                arguments=row.arguments,
                cause=page_request_problem(
                    db_session, user, action, row.definition_hash
                ),
            )
        )
    current = approval_hash(db_session, user.id, artifact_id, version, rows)
    return PageRequestsReview(
        approval_hash=current,
        approved=get_approval_hash(db_session, artifact_id, user.id) == current,
        requests=requests,
    )


def approve_reviewed_requests__no_commit(
    db_session: Session, artifact_id: UUID, user: User, *, reviewed_hash: str
) -> None:
    """`user` approves the review with the digest `reviewed_hash`, which
    lets its list run on the user's login. The caller checks that the user
    can open the page. CONFLICT when the user's review differs now."""
    # A stop of the hosting waits, so the approval's page is there.
    if not lock_hosted_page__no_commit(db_session, artifact_id):
        raise _page_not_found()
    version = _newest_version(db_session, artifact_id)
    current = approval_hash(
        db_session,
        user.id,
        artifact_id,
        version,
        list_page_requests(db_session, artifact_id, version),
    )
    if current != reviewed_hash:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "The artifact has other data requests now. Review them again.",
        )
    approve_page_requests__no_commit(db_session, artifact_id, user.id, reviewed_hash)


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
    """A stored request that the rule passed for a user who approved the
    page's list, with what its call needs."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    request: InstanceOf[HostedPageRequest]
    user: InstanceOf[User]
    action: InstanceOf[IntegrationAction]
    # The key of what Onyx keeps of the request's call for the user.
    key: str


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
    db_session: Session, artifact_id: UUID, version: int, name: str, user_id: UUID
) -> _CheckedRequest:
    """The request `name` of the page's version for a run on the user's
    login, after the rule passed it and the user approved the version's
    list."""
    request = get_page_request(db_session, artifact_id, version, name)
    if request is None:
        raise _run_error(
            OnyxErrorCode.NOT_FOUND,
            PageRequestErrorReason.UNKNOWN_REQUEST,
            f"The artifact has no data request {name!r}.",
        )
    user = fetch_user_by_id(db_session, user_id)
    if user is None:
        raise _page_not_found()
    action = _stored_action(db_session, request)
    cause = page_request_problem(db_session, user, action, request.definition_hash)
    if cause is not None:
        raise _stopped(cause)
    if action is None:
        raise RuntimeError("Bug: the rule passed a data request with no action")
    if not _is_approved(
        db_session,
        user_id,
        artifact_id,
        version,
        list_page_requests(db_session, artifact_id, version),
    ):
        raise _stopped(PageRequestStopCause.NOT_APPROVED)
    return _CheckedRequest(
        request=request,
        user=user,
        action=action,
        key=kept_result_key(db_session, request, user, action),
    )


def kept_result_key(
    db_session: Session,
    request: HostedPageRequest,
    user: User,
    action: IntegrationAction,
) -> str:
    """The cache key of what Onyx keeps of the request's call on the user's
    login. It names what a call sends, what the publish saw of the action,
    and the user's own sign-in, so no result outlives a publish that changed
    the request or a sign-in with another account."""
    integration = action.integration
    own_sign_in: list[JsonValue] = []
    if integration.auth_mode is IntegrationAuthMode.INDIVIDUAL:
        connection = get_connection(db_session, integration.id, user.id)
        # A sign-in or a new key turns the integration on again, which sets
        # `enabled_at`. A token refresh does not.
        enabled_at = get_integration_enabled_at(db_session, user.id, integration.id)
        own_sign_in = [
            connection.id if connection is not None else None,
            enabled_at.isoformat() if enabled_at is not None else None,
        ]
    digest = canonical_json_fingerprint(
        [
            request.integration_action_id,
            request.arguments,
            request.definition_hash,
            own_sign_in,
        ]
    )
    return f"hosted_page_request:{request.artifact_id}:{user.id}:{digest}"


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


def _call(
    artifact_id: UUID, version: int, name: str, user_id: UUID, key: str
) -> _CallOutcome:
    """Checks the request again and makes its one call on the user's login.
    Raises the error of a stopped request."""
    # A short session: the call to the integration holds no database
    # connection.
    with get_session_with_current_tenant() as db_session:
        checked = _checked_request(db_session, artifact_id, version, name, user_id)
        # A publish or a sign-in changed the request after the caller read
        # it. The next run reads the new request.
        if checked.key != key:
            raise _in_progress()
        integration = checked.action.integration
        app = integration.name
        credentials = resolve_call_credentials(integration, checked.user, db_session)
        if isinstance(credentials, ConnectionProblem):
            raise _stopped(PageRequestStopCause.NOT_CONNECTED)
        try:
            tool = build_action_tool(
                checked.user, integration, checked.action, credentials, db_session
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


def _checked_key(artifact_id: UUID, version: int, name: str, user_id: UUID) -> str:
    """The key of what Onyx keeps of the request for the user, after the
    rule passed the request. Raises the error of a stopped request."""
    with get_session_with_current_tenant() as db_session:
        return _checked_request(db_session, artifact_id, version, name, user_id).key


def _check_again(
    artifact_id: UUID, version: int, name: str, user_id: UUID, key: str
) -> None:
    """The request can stop, or a publish can change it, during a wait or a
    call: the rule runs again right before the answer."""
    if _checked_key(artifact_id, version, name, user_id) != key:
        raise _in_progress()


def run_page_request(
    artifact_id: UUID, name: str, *, user_id: UUID, version: int, newest_version: int
) -> PageRequestData:
    """The result of the data request `name` on the login of the user, whose
    page shows `version`. One user's runs with nothing kept make one call
    between them. Raises OnyxError with a `reason`, a PageRequestErrorReason."""
    if version != newest_version:
        raise _run_error(
            OnyxErrorCode.CONFLICT,
            PageRequestErrorReason.STALE_VERSION,
            "The artifact has a newer version. Load the artifact again.",
        )
    key = _checked_key(artifact_id, version, name, user_id)
    cache = get_cache_backend()
    claim = f"{key}:call"
    claimant = uuid4().hex
    wait_until = time.monotonic() + PAGE_REQUEST_WAIT_S
    waited = False
    while True:
        kept = _kept_outcome(cache, key)
        if kept is not None:
            if waited:
                _check_again(artifact_id, version, name, user_id, key)
            return _answer(kept)
        # A key with an expiry, not a lock: on the PostgreSQL cache a lock
        # holds a database connection for the length of the call.
        if cache.set_if_absent(claim, claimant, ex=_CALL_CLAIM_S):
            try:
                # Another run can end its call between the read and the claim.
                if not cache.exists(key):
                    outcome = _call(artifact_id, version, name, user_id, key)
                    _check_again(artifact_id, version, name, user_id, key)
                    cache.set(key, outcome.model_dump_json(), ex=outcome.kept_seconds)
                    return _answer(outcome)
            finally:
                cache.delete_if_value(claim, claimant.encode())
        elif time.monotonic() >= wait_until:
            raise _in_progress()
        else:
            time.sleep(_WAIT_POLL_S)
        waited = True
