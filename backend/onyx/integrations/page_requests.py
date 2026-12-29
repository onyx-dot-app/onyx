"""The data requests of a hosted page. A request is one read action of one
integration with fixed arguments. The page asks for it by name, and it runs
on the login of the page's owner, whoever opens the page and whoever
published the list."""

import hashlib
import json
from collections.abc import Sequence
from enum import Enum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy.orm import Session

from onyx.db.chat import get_chat_artifact_file
from onyx.db.enums import IntegrationActionPolicyValue, IntegrationAuthMode
from onyx.db.hosted_page import (
    is_hosted_page,
    lock_hosted_page__no_commit,
    user_can_edit_hosted_page,
)
from onyx.db.hosted_page_data import HOSTED_PAGE_DATA_MAX_DEPTH, is_deeper_than
from onyx.db.hosted_page_request import (
    NewPageRequest,
    PageRequestPins,
    get_page_owner_id,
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
from onyx.tools.tool_implementations.sandbox.models import PublishedFileView
from onyx.utils.postgres_sanitization import sanitize_json_like

PAGE_REQUESTS_MAX = 20
PAGE_REQUEST_ARGUMENTS_MAX_BYTES = 16 * 1024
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


STOP_CAUSE_DETAIL: dict[PageRequestStopCause, str] = {
    PageRequestStopCause.OWNER_INACTIVE: "The page's owner is not an active user.",
    PageRequestStopCause.ACTION_UNAVAILABLE: (
        "The action is gone or not available now."
    ),
    PageRequestStopCause.NOT_A_READ: (
        "The integration does not mark the action as a read action."
    ),
    PageRequestStopCause.NO_ACCESS: (
        "The page's owner has no access to the integration, or turned it off."
    ),
    PageRequestStopCause.POLICY: (
        "A rule of an admin or of the page's owner blocks the action or "
        "requires approval for it."
    ),
    PageRequestStopCause.NOT_CONNECTED: (
        "The integration needs a sign-in before the page's owner can use it."
    ),
    PageRequestStopCause.DEFINITION_CHANGED: (
        "The action changed after the data requests were published."
    ),
    PageRequestStopCause.CONNECTION_CHANGED: (
        "The page's owner connected the integration again, or removed the "
        "connection, after the data requests were published."
    ),
}


class PageRequestSpec(BaseModel):
    """One data request as a publish declares it."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        pattern=_NAME_PATTERN,
        description="The name that the page asks for the request by: lower case "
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
    action on the owner's login now, or None. A publish asks with no pins:
    can the action be listed? A run asks with the pins of the request's
    publish, so a request also stops when its action or the owner's own
    sign-in is not what the publish saw. Only a new publish clears that."""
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
        definition_hash=request.definition_hash,
        connection_id=request.connection_id,
        connection_enabled_at=request.connection_enabled_at,
    )


def _page_not_found() -> OnyxError:
    return OnyxError(OnyxErrorCode.NOT_FOUND, "Page not found")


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
    another user publishes the list. With `lock`, the page's artifact stays
    locked until the transaction ends."""
    owner_id = get_page_owner_id(db_session, artifact_id, lock=lock)
    owner = fetch_user_by_id(db_session, owner_id) if owner_id is not None else None
    if owner is None:
        raise _page_not_found()
    return owner


def _check_list(specs: Sequence[PageRequestSpec]) -> None:
    if len(specs) > PAGE_REQUESTS_MAX:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"A page can have at most {PAGE_REQUESTS_MAX} data requests.",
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
            "that the page's owner can use.",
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
            db_session,
            owner,
            get_integration_action(row.integration_action_id, db_session)
            if row.integration_action_id is not None
            else None,
            stored_pins(row),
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
    db_session: Session, approval: PageRequestsApproval, user: User
) -> None:
    """Stores the list of an approved card as the data requests of the
    hosted page's newest version. `user` is the person who approved it. The
    rule runs for the page's owner again, and the pins are the owner's.
    Raises CONFLICT when the page got a newer version after the card."""
    # The page's row, then the artifact's, as a delete of the page takes
    # them. A stop of the hosting and a publish of a file version wait.
    if not lock_hosted_page__no_commit(db_session, approval.artifact_id):
        raise _page_not_found()
    owner = page_owner(db_session, approval.artifact_id, lock=True)
    page = _editable_page(db_session, approval.artifact_id, user)
    if page.version != approval.version:
        raise OnyxError(
            OnyxErrorCode.CONFLICT,
            "The page has a newer version than the approved data requests. "
            "Publish them again.",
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
                pins=page_request_pins(db_session, owner, action),
            )
        )
    replace_page_requests__no_commit(
        db_session, approval.artifact_id, approval.version, requests
    )
