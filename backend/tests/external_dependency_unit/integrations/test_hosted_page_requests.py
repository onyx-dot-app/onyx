"""The data requests of a hosted page: the one rule that lists a request and
stops it for a user, the approval card that publishes a list, and the list
that each version of the page keeps."""

import contextvars
import threading
from collections.abc import Callable, Sequence
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from onyx.agents.tools import PendingToolInput, ToolInvocation
from onyx.chat.tool_approvals import open_tool_approval
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db import hosted_page
from onyx.db.approval_request import record_approval_decision__no_commit
from onyx.db.chat import delete_chat_artifact_files, save_chat_artifact
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ApprovalDecidedVia,
    ApprovalDecision,
    HostedPageRole,
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationAuthMode,
)
from onyx.db.hosted_page import (
    host_own_chat_artifact__no_commit,
    is_hosted_page,
    set_page_user_share__no_commit,
    stop_hosting_chat_artifact__no_commit,
)
from onyx.db.hosted_page_data import HOSTED_PAGE_DATA_MAX_DEPTH
from onyx.db.hosted_page_request import list_page_requests
from onyx.db.integration import (
    list_integration_actions,
    replace_integration_actions__no_commit,
)
from onyx.db.integration_connection import (
    delete_connection__no_commit,
    mark_connection_needs_reconnect__no_commit,
    upsert_connection__no_commit,
)
from onyx.db.models import (
    ApprovalRequest,
    ChatMessage,
    ChatSession,
    FileRecord,
    HostedPageRequest,
    HostedPageRequestApproval,
    Integration,
    IntegrationAction,
    IntegrationActionPolicy,
    User,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import FILE_SIZE_MISSING_SENTINEL
from onyx.integrations import page_requests
from onyx.integrations.access import set_member_on__no_commit
from onyx.integrations.connection_models import ConnectionSecret
from onyx.integrations.connections import connect_with_fields__no_commit
from onyx.integrations.models import (
    INTEGRATION_ENTRY_ID_PREFIX,
    PAGE_HOST_ACTION,
    PAGE_REQUESTS_ACTION,
    IntegrationActionSpec,
)
from onyx.integrations.page_requests import (
    PAGE_REQUEST_ARGUMENTS_MAX_BYTES,
    PAGE_REQUESTS_MAX,
    PageRequestReview,
    PageRequestsApproval,
    PageRequestSpec,
    PageRequestStopCause,
    approval_hash,
    approve_reviewed_requests__no_commit,
    definition_hash,
    page_request_problem,
    plan_page_requests,
    publish_page_requests__no_commit,
    review_page_requests,
)
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import ToolResult
from onyx.tools.models import (
    CustomToolCallSummary,
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolContext,
)
from onyx.tools.plugin_hooks import ToolPreToolUse
from onyx.tools.tool_implementations.sandbox import page_tools
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    PublishedFile,
)
from onyx.tools.tool_implementations.sandbox.page_tools import HostPageTool
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_SHAPES
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    make_mcp_integration,
    set_policy,
    turn_off_integrations,
)
from tests.external_dependency_unit.integrations.conftest import add_connection

pytestmark = pytest.mark.usefixtures("initialize_file_store")

READ = "list_issues"
WRITE = "create_issue"
ALLOW = IntegrationActionPolicyValue.ALLOW
ASK = IntegrationActionPolicyValue.ASK
BLOCKED = IntegrationActionPolicyValue.BLOCKED
Cause = PageRequestStopCause


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_requests_owner")


@pytest.fixture
def other(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_requests_other")


@pytest.fixture
def user(make_test_user: MakeTestUser) -> User:
    """A user whose login a request would run on, who owns no page."""
    return make_test_user("page_requests_user")


@pytest.fixture(autouse=True)
def hosted_pages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_tools, "load_hosted_pages_enabled", lambda: True)
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)


def _app(
    db_session: Session,
    *users: User,
    own_sign_in: bool = False,
    shared_sign_in: bool = False,
    only_for: User | None = None,
) -> Integration:
    """An integration with a read action and a write action, on for `users`.
    `own_sign_in`: each user signs in with a key. `shared_sign_in`: one key
    for the workspace. `only_for`: no other user has access."""
    key = own_sign_in or shared_sign_in
    integration, _ = make_mcp_integration(
        db_session,
        tools=(READ, WRITE),
        read_only={READ: True, WRITE: False},
        auth_mode=IntegrationAuthMode.INDIVIDUAL
        if own_sign_in
        else IntegrationAuthMode.SHARED
        if shared_sign_in
        else IntegrationAuthMode.NONE,
        auth_method=IntegrationAuthMethod.API_KEY if key else None,
        header_template={"Authorization": "Bearer {api_key}"} if key else None,
    )
    give_access(
        db_session,
        [integration],
        for_everyone=only_for is None,
        owner_user_id=only_for.id if only_for is not None else None,
        turned_on_for=[user.id for user in users],
    )
    return integration


def _key(value: str) -> ConnectionSecret:
    return ConnectionSecret(fields={"api_key": value})


def _action(
    db_session: Session, integration: Integration, key: str = READ
) -> IntegrationAction:
    db_session.expire_all()
    [action] = [
        action
        for action in list_integration_actions(integration.id, db_session)
        if action.key == key
    ]
    return action


def _problem(
    db_session: Session,
    user: User,
    integration: Integration,
    published_definition: str | None = None,
) -> Cause | None:
    return page_request_problem(
        db_session, user, _action(db_session, integration), published_definition
    )


def _publish_file(chat: ChatSession) -> PublishedFile:
    return save_chat_artifact(
        b"<h1>Report</h1>",
        name="report.html",
        mime_type="text/html",
        target=ArtifactAtPath(chat_session_id=chat.id, path="/w/report.html"),
        title="Report",
        thumbnail=None,
        preview_pdf=None,
    )


class _Page:
    """A hosted page of a user's chat, and the response that its approval
    cards belong to."""

    def __init__(self, db_session: Session, user: User) -> None:
        self.chat = ChatSession(
            id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID
        )
        db_session.add(self.chat)
        db_session.flush()
        response = ChatMessage(
            chat_session_id=self.chat.id,
            message="",
            token_count=0,
            message_type=MessageType.ASSISTANT,
        )
        db_session.add(response)
        db_session.commit()
        self.response_id = response.id
        self.first_version = _publish_file(self.chat)
        assert self.first_version.artifact_id is not None
        self.id: UUID = self.first_version.artifact_id
        host_own_chat_artifact__no_commit(db_session, self.id, user.id, chat_id=None)
        db_session.commit()
        self.user = user

    def tool(self) -> HostPageTool:
        turn = MagicMock(spec=SandboxTurn)
        turn.shell = SHELL_SHAPES[ToolFamily.OPENAI]
        turn.user_id = self.user.id
        turn.chat_session_id = self.chat.id
        return HostPageTool(turn)

    def arguments(
        self,
        requests: Sequence[dict[str, JsonValue]] | None,
        extra: dict[str, JsonValue] | None = None,
    ) -> dict[str, JsonValue]:
        arguments: dict[str, JsonValue] = {"library_file_id": str(self.id)}
        if requests is not None:
            arguments["data_requests"] = list(requests)
        return {**arguments, **(extra or {})}

    def ask(
        self,
        requests: Sequence[dict[str, JsonValue]] | None,
        *,
        can_wait: bool = True,
        hook_asks: str | None = None,
        extra: dict[str, JsonValue] | None = None,
    ) -> PendingToolInput | ToolResult | None:
        """What the run does with a call before it runs, as
        `ChatRunStore.request_approval` does it: the open approval card, the
        refusal of a run that cannot ask, or None for a call that needs no
        approval. `hook_asks`: a plugin hook asks to confirm the call.
        `extra`: keys that the model adds to the call."""
        tool = self.tool()
        if hook_asks is not None:
            tool.pre_tool_use = MagicMock(spec=ToolPreToolUse)
            tool.pre_tool_use.ask_reason.return_value = hook_asks
        arguments = self.arguments(requests, extra)
        details = tool.call_approval_details("run", "call", arguments)
        if details is None:
            return None
        scope = tool.approval
        assert scope is not None
        if details.builtin_action is not None:
            scope = scope.model_copy(update={"builtin_action": details.builtin_action})
        return open_tool_approval(
            tenant_id=get_current_tenant_id(),
            chat_session_id=self.chat.id,
            response_id=self.response_id,
            user_id=self.user.id,
            tool_call_id="call",
            tool_name=tool.name,
            details=details,
            arguments=arguments,
            scope=scope,
            can_wait=can_wait,
        )

    def run(
        self,
        requests: Sequence[dict[str, JsonValue]] | None,
        approval_id: str | None = None,
        extra: dict[str, JsonValue] | None = None,
    ) -> ToolResult:
        result = self.tool().run(
            ToolInvocation(
                call_id="call",
                arguments=self.arguments(requests, extra),
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
                approval_id=approval_id,
            ),
            ToolContext(),
        )
        assert isinstance(result, ToolResult)
        return result

    def publish(
        self, db_session: Session, requests: Sequence[dict[str, JsonValue]]
    ) -> ToolResult:
        """The call with the user's approval of its card."""
        card = self.ask(requests)
        assert isinstance(card, PendingToolInput)
        _approve(db_session, card.request_id)
        return self.run(requests, card.request_id)

    def requests(
        self, db_session: Session, version: int = 1
    ) -> list[HostedPageRequest]:
        db_session.expire_all()
        return list_page_requests(db_session, self.id, version)

    def approval_hash(
        self, db_session: Session, version: int = 1, *, user: User | None = None
    ) -> str:
        """What the page's owner, or `user`, approves for the version."""
        return approval_hash(
            db_session,
            (user or self.user).id,
            self.id,
            version,
            self.requests(db_session, version),
        )


def _approve(db_session: Session, request_id: str) -> None:
    approval = db_session.get_one(ApprovalRequest, UUID(request_id))
    record_approval_decision__no_commit(
        db_session, approval, ApprovalDecision.APPROVED, ApprovalDecidedVia.USER
    )
    db_session.commit()


def _approvals(db_session: Session, page_id: UUID) -> dict[UUID, str]:
    """The digest of the list that each user approved for the page."""
    return dict(
        db_session.execute(
            select(
                HostedPageRequestApproval.user_id,
                HostedPageRequestApproval.approval_hash,
            ).where(HostedPageRequestApproval.artifact_id == page_id)
        )
        .tuples()
        .all()
    )


def _editor(db_session: Session, page: _Page, user: User) -> None:
    set_page_user_share__no_commit(db_session, page.id, user.id, HostedPageRole.EDITOR)
    db_session.commit()


def _request(
    integration: Integration,
    name: str = "open_issues",
    action: str = READ,
    arguments: dict[str, JsonValue] | None = None,
) -> dict[str, JsonValue]:
    return {
        "name": name,
        "integration": f"{INTEGRATION_ENTRY_ID_PREFIX}{integration.id}",
        "action": action,
        "arguments": arguments if arguments is not None else {"state": "open"},
    }


def _spec(integration: Integration, **fields: JsonValue) -> PageRequestSpec:
    return PageRequestSpec.model_validate({**_request(integration), **fields})


def test_only_an_available_read_action_can_be_listed(
    db_session: Session, user: User
) -> None:
    app = _app(db_session, user)
    assert _problem(db_session, user, app) is None
    assert (
        page_request_problem(db_session, user, _action(db_session, app, WRITE), None)
        is Cause.NOT_A_READ
    )
    assert page_request_problem(db_session, user, None, None) is (
        Cause.ACTION_UNAVAILABLE
    )

    # The integration no longer says that the action reads.
    read = _action(db_session, app)
    read.read_only = None
    db_session.commit()
    assert _problem(db_session, user, app) is Cause.NOT_A_READ
    read.read_only = True
    # No listing has confirmed the action since its server changed.
    read.available = False
    db_session.commit()
    assert _problem(db_session, user, app) is Cause.ACTION_UNAVAILABLE


def test_the_user_needs_access_to_the_integration_and_has_it_on(
    db_session: Session, user: User, other: User
) -> None:
    app = _app(db_session, user, other)
    assert _problem(db_session, user, app) is None
    turn_off_integrations(db_session, user.id, [app])
    assert _problem(db_session, user, app) is Cause.NO_ACCESS
    # The rule reads the choice of the user that it is asked for.
    assert _problem(db_session, other, app) is None

    not_given = _app(db_session, only_for=other)
    assert _problem(db_session, user, not_given) is Cause.NO_ACCESS


@pytest.mark.parametrize(
    ("admin", "own", "cause"),
    [
        (ASK, None, Cause.POLICY),
        (BLOCKED, None, Cause.POLICY),
        (None, ASK, Cause.POLICY),
        (None, BLOCKED, Cause.POLICY),
        (BLOCKED, ALLOW, Cause.POLICY),
        # The user's saved Always allow does not answer the admin's Ask.
        (ASK, ALLOW, Cause.POLICY),
        (ALLOW, None, None),
        (ALLOW, ALLOW, None),
    ],
)
def test_a_rule_of_an_admin_or_the_user_that_blocks_or_asks_stops_a_request(
    db_session: Session,
    owner: User,
    admin: IntegrationActionPolicyValue | None,
    own: IntegrationActionPolicyValue | None,
    cause: Cause | None,
) -> None:
    app = _app(db_session, owner)
    if admin is not None:
        set_policy(db_session, app.id, READ, admin)
    if own is not None:
        set_policy(db_session, app.id, READ, own, user_id=owner.id)
    assert _problem(db_session, owner, app) is cause
    # The publish of a list follows the same rule.
    page = _Page(db_session, owner)
    listed = page.ask([_request(app)])
    assert (listed is None) is (cause is not None)
    if cause is not None:
        assert "blocks the action or requires approval" in str(
            page.run([_request(app)]).content
        )

    # The request runs again when the rules no longer stop it.
    db_session.execute(
        delete(IntegrationActionPolicy).where(
            IntegrationActionPolicy.integration_id == app.id
        )
    )
    db_session.commit()
    assert _problem(db_session, owner, app) is None


def test_a_users_own_rule_stops_the_request_for_that_user_only(
    db_session: Session, user: User, other: User
) -> None:
    app = _app(db_session, user, other)
    set_policy(db_session, app.id, READ, BLOCKED, user_id=user.id)
    assert _problem(db_session, user, app) is Cause.POLICY
    assert _problem(db_session, other, app) is None


def test_the_users_rule_for_the_action_comes_before_the_users_default_rule(
    db_session: Session, user: User
) -> None:
    app = _app(db_session, user)
    set_policy(db_session, app.id, None, ASK, user_id=user.id)
    assert _problem(db_session, user, app) is Cause.POLICY
    set_policy(db_session, app.id, READ, ALLOW, user_id=user.id)
    assert _problem(db_session, user, app) is None


def test_the_user_needs_a_sign_in_that_works(
    db_session: Session, user: User, other: User
) -> None:
    own = _app(db_session, user, other, own_sign_in=True)
    # The sign-in of another user is no sign-in of this one.
    add_connection(db_session, own, other.id, _key("other-key"))
    assert _problem(db_session, user, own) is Cause.NOT_CONNECTED
    connection = add_connection(db_session, own, user.id, _key("k1"))
    assert _problem(db_session, user, own) is None
    mark_connection_needs_reconnect__no_commit(db_session, connection, "expired")
    db_session.commit()
    assert _problem(db_session, user, own) is Cause.NOT_CONNECTED
    assert _problem(db_session, other, own) is None

    # A workspace-wide connection serves each user.
    shared = _app(db_session, user, shared_sign_in=True)
    assert _problem(db_session, user, shared) is Cause.NOT_CONNECTED
    add_connection(db_session, shared, None, _key("org"))
    assert _problem(db_session, user, shared) is None
    # An admin connects the workspace account again.
    delete_connection__no_commit(db_session, shared.id, None)
    db_session.commit()
    assert _problem(db_session, user, shared) is Cause.NOT_CONNECTED
    add_connection(db_session, shared, None, _key("org-2"))
    assert _problem(db_session, user, shared) is None


def _refresh_actions(
    db_session: Session,
    integration: Integration,
    *,
    input_schema: dict[str, JsonValue],
    description: str,
) -> None:
    """A refresh of the integration's action list that gives the read action
    this schema and description."""
    read = _action(db_session, integration)
    replace_integration_actions__no_commit(
        integration.id,
        [IntegrationActionSource.MCP],
        [
            IntegrationActionSpec(
                key=READ,
                source=IntegrationActionSource.MCP,
                display_name=read.display_name,
                description=description,
                read_only=True,
                default_policy=ALLOW,
                input_schema=input_schema,
                mcp_server_id=read.mcp_server_id,
            )
        ],
        db_session,
        authoritative=False,
    )
    db_session.commit()


def test_a_changed_action_stops_a_request_and_a_new_description_does_not(
    db_session: Session, user: User
) -> None:
    app = _app(db_session, user)
    read = _action(db_session, app)
    published = definition_hash(read)
    schema = dict(read.input_schema or {})

    _refresh_actions(db_session, app, input_schema=schema, description="New words.")
    assert _action(db_session, app).description == "New words."
    assert _problem(db_session, user, app, published) is None

    _refresh_actions(
        db_session,
        app,
        input_schema={**schema, "required": ["name", "team"]},
        description="New words.",
    )
    assert _problem(db_session, user, app, published) is Cause.DEFINITION_CHANGED
    # A publish that sees the new action can list it.
    assert _problem(db_session, user, app) is None


def test_a_request_follows_the_sign_in_that_the_user_has_now(
    db_session: Session, user: User
) -> None:
    app = _app(db_session, user, own_sign_in=True)
    add_connection(db_session, app, user.id, _key("k1"))
    published = definition_hash(_action(db_session, app))
    assert _problem(db_session, user, app, published) is None

    # A refresh rewrites the row in place, as the token storage does.
    upsert_connection__no_commit(
        db_session,
        integration_id=app.id,
        user_id=user.id,
        secret=_key("k1-renewed").model_dump(mode="json"),
        expires_at=None,
        granted_scopes=None,
    )
    db_session.commit()
    assert _problem(db_session, user, app, published) is None

    # The user saves a key again: the same row, a new sign-in.
    connect_with_fields__no_commit(app, user, {"api_key": "k2"}, db_session)
    set_member_on__no_commit(user.id, app, True, db_session)
    db_session.commit()
    assert _problem(db_session, user, app, published) is None

    delete_connection__no_commit(db_session, app.id, user.id)
    db_session.commit()
    assert _problem(db_session, user, app, published) is Cause.NOT_CONNECTED
    add_connection(db_session, app, user.id, _key("k3"))
    assert _problem(db_session, user, app, published) is None


def test_a_new_list_waits_for_the_users_approval_and_the_card_is_what_is_stored(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner, own_sign_in=True)
    add_connection(db_session, app, owner.id, _key("k1"))
    page = _Page(db_session, owner)
    requests = [_request(app)]

    card = page.ask(requests)
    assert isinstance(card, PendingToolInput)
    # No approval for the whole chat: a person approves each list.
    assert card.can_approve_for_chat is False
    assert card.display_name == "Publish data requests"
    read = _action(db_session, app)
    assert card.display_arguments == {
        "kind": "hosted_page_requests",
        "page": "Report",
        "requests": [
            {
                "name": "open_issues",
                "app": app.name,
                "action": read.display_name,
                "arguments": {"state": "open"},
                "integration_id": app.id,
                "action_id": read.id,
            }
        ],
        "artifact_id": str(page.id),
        "version": 1,
    }
    request = db_session.get_one(ApprovalRequest, UUID(card.request_id))
    assert request.builtin_action == PAGE_REQUESTS_ACTION

    # A call that the user did not approve stores nothing.
    refused = page.run(requests)
    assert (refused.is_error, refused.content) == (
        True,
        "The user did not approve these data requests for this version of "
        "the artifact. A new call asks the user.",
    )
    assert page.requests(db_session) == []
    refused = page.run(requests, card.request_id)
    assert refused.is_error and page.requests(db_session) == []
    assert _approvals(db_session, page.id) == {}

    _approve(db_session, card.request_id)
    published = page.run(requests, card.request_id)
    assert not published.is_error
    assert str(published.content).endswith("Its data requests: open_issues.")
    [stored] = page.requests(db_session)
    assert (stored.name, stored.integration_action_id, stored.arguments) == (
        "open_issues",
        read.id,
        {"state": "open"},
    )
    assert stored.definition_hash == definition_hash(read)
    # The card is also the user's approval to run the list on the user's login.
    assert _approvals(db_session, page.id) == {owner.id: page.approval_hash(db_session)}

    # The page has this list, so a second call asks nothing and changes nothing.
    assert page.ask(requests) is None
    assert not page.run(requests).is_error
    assert [row.name for row in page.requests(db_session)] == ["open_issues"]
    # A call that names no list keeps it.
    assert page.ask(None) is None
    assert not page.run(None).is_error
    assert [row.name for row in page.requests(db_session)] == ["open_issues"]


def test_an_empty_list_removes_the_requests_after_an_approval(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app), _request(app, name="all_issues")])
    assert len(page.requests(db_session)) == 2

    assert page.run([]).is_error
    assert len(page.requests(db_session)) == 2
    removed = page.publish(db_session, [])
    assert str(removed.content).endswith("It has no data requests.")
    assert page.requests(db_session) == []
    assert page.ask([]) is None


def test_a_run_with_nobody_to_ask_cannot_publish_a_list(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    refused = page.ask([_request(app)], can_wait=False)
    assert isinstance(refused, ToolResult) and refused.is_error
    assert "cannot ask" in str(refused.content)
    assert page.requests(db_session) == []


def test_true_and_false_in_a_list_are_not_one_and_zero(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    numbers: dict[str, JsonValue] = {"draft": 0, "filter": {"flags": [1, {"all": 1}]}}
    booleans: dict[str, JsonValue] = {
        "draft": False,
        "filter": {"flags": [True, {"all": True}]},
    }
    for changed in (
        {**numbers, "draft": False},
        {**numbers, "filter": {"flags": [True, {"all": 1}]}},
        {**numbers, "filter": {"flags": [1, {"all": True}]}},
    ):
        assert not page_requests.same_json(numbers, changed)
    assert page_requests.same_json(booleans, dict(reversed(booleans.items())))
    # PostgreSQL gives a large float back as an integer.
    assert page_requests.same_json({"n": [1e20]}, {"n": [10**20]})

    with_numbers = [_request(app, arguments=numbers)]
    with_booleans = [_request(app, arguments=booleans)]
    card = page.ask(with_numbers)
    assert isinstance(card, PendingToolInput)
    _approve(db_session, card.request_id)
    # The card of the list with numbers approves no list with booleans.
    assert page.run(with_booleans, card.request_id).is_error
    assert page.requests(db_session) == []
    assert not page.run(with_numbers, card.request_id).is_error

    # The page has the numbers, so the booleans are a new list.
    assert isinstance(page.ask(with_booleans), PendingToolInput)
    assert page.run(with_booleans).is_error
    [stored] = page.requests(db_session)
    assert page_requests.same_json(stored.arguments, numbers)
    page.publish(db_session, with_booleans)
    [stored] = page.requests(db_session)
    assert page_requests.same_json(stored.arguments, booleans)
    assert page.ask(with_booleans) is None


def test_a_turn_that_runs_without_asking_hosts_the_page_and_publishes_no_new_list(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app)])
    longer = [_request(app), _request(app, name="all_issues")]

    def run_without_asking(requests: list[dict[str, JsonValue]]) -> ToolResult:
        tool = page.tool()
        # As `construct_chat_tools` builds it under RUN_WITHOUT_ASKING.
        tool.approval = None
        result = tool.run(
            ToolInvocation(
                call_id="call",
                arguments=page.arguments(requests),
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
            ),
            ToolContext(),
        )
        assert isinstance(result, ToolResult)
        return result

    hosted = run_without_asking(longer)
    assert not hosted.is_error
    assert str(hosted.content).endswith(page_tools.UNASKED_REQUESTS_NOTE)
    assert isinstance(hosted.details, CustomToolCallSummary)
    assert isinstance(hosted.details.tool_result, dict)
    assert "data_requests" not in hosted.details.tool_result
    assert [row.name for row in page.requests(db_session)] == ["open_issues"]
    # The list that the page has needs nobody's approval.
    same = run_without_asking([_request(app)])
    assert str(same.content).endswith("Its data requests: open_issues.")


def test_a_card_that_cannot_be_read_asks_nothing_and_publishes_nothing(
    db_session: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)

    def fails(*_args: object) -> None:
        raise RuntimeError("no database")

    with monkeypatch.context() as patch:
        patch.setattr(page_tools, "plan_page_requests", fails)
        assert page.ask([_request(app)]) is None
    refused = page.run([_request(app)])
    assert refused.is_error and "did not approve" in str(refused.content)
    assert page.requests(db_session) == []


def test_a_stopped_request_asks_again_for_the_same_list(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app)])
    assert page.ask([_request(app)]) is None

    schema = dict(_action(db_session, app).input_schema or {})
    _refresh_actions(
        db_session, app, input_schema={**schema, "required": []}, description="d"
    )
    [stored] = page.requests(db_session)
    read = _action(db_session, app)
    assert (
        page_request_problem(db_session, owner, read, stored.definition_hash)
        is Cause.DEFINITION_CHANGED
    )
    page.publish(db_session, [_request(app)])
    [stored] = page.requests(db_session)
    assert page_request_problem(db_session, owner, read, stored.definition_hash) is None


def test_a_request_that_cannot_be_listed_fails_the_call_with_the_reason(
    db_session: Session, owner: User, other: User
) -> None:
    app = _app(db_session, owner)
    not_given = _app(db_session, only_for=other)
    page = _Page(db_session, owner)

    def refusal(requests: list[dict[str, JsonValue]]) -> str:
        # No card: the call runs and reports what is wrong.
        assert page.ask(requests) is None
        result = page.run(requests)
        assert result.is_error and page.requests(db_session) == []
        return str(result.content)

    assert "does not mark the action as a read action" in refusal(
        [_request(app, action=WRITE)]
    )
    assert f"no single action 'nope'. Its read actions: {READ}." in refusal(
        [_request(app, action="nope")]
    )
    assert "is not an app that the user can use" in refusal([_request(not_given)])
    assert "is not an app that the user can use" in refusal(
        [{**_request(app), "integration": "linear"}]
    )
    assert "Each data request needs a name of its own." in refusal(
        [_request(app), _request(app)]
    )
    assert f"at most {PAGE_REQUESTS_MAX} data requests" in refusal(
        [_request(app, name=f"r{index}") for index in range(PAGE_REQUESTS_MAX + 1)]
    )
    assert "can have at most 16 KB" in refusal(
        [_request(app, arguments={"q": "x" * PAGE_REQUEST_ARGUMENTS_MAX_BYTES})]
    )
    assert "name" in refusal([_request(app, name="Open Issues")])


def test_only_a_user_who_may_edit_the_page_publishes_its_requests(
    db_session: Session, owner: User, other: User
) -> None:
    app = _app(db_session, owner, other)
    page = _Page(db_session, owner)
    with pytest.raises(OnyxError) as refused:
        plan_page_requests(db_session, page.id, other, [_spec(app)])
    assert refused.value.error_code is OnyxErrorCode.NOT_FOUND

    card = plan_page_requests(db_session, page.id, owner, [_spec(app)])
    assert card is not None
    with pytest.raises(OnyxError) as refused:
        publish_page_requests__no_commit(db_session, card, approver=other)
    assert refused.value.error_code is OnyxErrorCode.NOT_FOUND
    db_session.rollback()
    assert page.requests(db_session) == []


def test_a_list_is_checked_on_the_login_of_the_user_who_publishes_it(
    db_session: Session, owner: User, other: User
) -> None:
    """An editor of the page publishes a list. The rule and the approval are
    the editor's, not the owner's."""
    owners_app = _app(db_session, owner, own_sign_in=True, only_for=owner)
    add_connection(db_session, owners_app, owner.id, _key("k1"))
    editors_app = _app(db_session, other, own_sign_in=True, only_for=other)
    add_connection(db_session, editors_app, other.id, _key("k2"))
    page = _Page(db_session, owner)
    _editor(db_session, page, other)
    editors_action_id = _action(db_session, editors_app).id

    card = plan_page_requests(db_session, page.id, other, [_spec(editors_app)])
    assert card is not None
    publish_page_requests__no_commit(db_session, card, approver=other)
    db_session.commit()
    [stored] = page.requests(db_session)
    assert stored.integration_action_id == editors_action_id
    assert _approvals(db_session, page.id) == {
        other.id: page.approval_hash(db_session, user=other)
    }

    with pytest.raises(OnyxError) as refused:
        plan_page_requests(db_session, page.id, other, [_spec(owners_app)])
    assert refused.value.error_code is OnyxErrorCode.INVALID_INPUT
    # The owner's access gives the editor's list nothing, also at the store.
    forged = PageRequestsApproval(
        page="Report",
        requests=[
            card.requests[0].model_copy(
                update={
                    "integration_id": owners_app.id,
                    "action_id": _action(db_session, owners_app).id,
                }
            )
        ],
        artifact_id=page.id,
        version=1,
    )
    with pytest.raises(OnyxError) as refused:
        publish_page_requests__no_commit(db_session, forged, approver=other)
    assert refused.value.error_code is OnyxErrorCode.INVALID_INPUT
    db_session.rollback()
    [stored] = page.requests(db_session)
    assert stored.integration_action_id == editors_action_id


def test_a_publish_of_the_pages_own_list_asks_nothing_of_the_publisher(
    db_session: Session, owner: User, other: User
) -> None:
    """An editor who cannot use the app names the list that the page has.
    Nothing changes, so there is no card and no refusal."""
    owners_app = _app(db_session, owner, own_sign_in=True, only_for=owner)
    add_connection(db_session, owners_app, owner.id, _key("k1"))
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(owners_app)])
    _editor(db_session, page, other)

    assert plan_page_requests(db_session, page.id, other, [_spec(owners_app)]) is None
    assert _approvals(db_session, page.id) == {owner.id: page.approval_hash(db_session)}
    # Another list on that app is new, so the editor's own login must run it.
    with pytest.raises(OnyxError) as refused:
        plan_page_requests(
            db_session,
            page.id,
            other,
            [_spec(owners_app, arguments={"state": "closed"})],
        )
    assert refused.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_a_user_with_no_access_to_an_app_gets_only_the_names_of_its_requests(
    db_session: Session, owner: User, other: User
) -> None:
    private = _app(db_session, owner, own_sign_in=True, only_for=owner)
    add_connection(db_session, private, owner.id, _key("k1"))
    shared = _app(db_session, owner, other)
    page = _Page(db_session, owner)
    page.publish(
        db_session,
        [_request(private, name="private"), _request(shared, name="shared")],
    )

    review = review_page_requests(db_session, page.id, other)
    hidden, shown = review.requests
    assert hidden == PageRequestReview(
        name="private",
        integration_id=None,
        app=None,
        action=None,
        arguments={},
        cause=Cause.NO_ACCESS,
    )
    assert (shown.integration_id, shown.arguments, shown.cause) == (
        shared.id,
        {"state": "open"},
        None,
    )
    # The owner is shown both, so the two users approve different things.
    assert review.approval_hash != page.approval_hash(db_session)

    approve_reviewed_requests__no_commit(
        db_session, page.id, other, reviewed_hash=review.approval_hash
    )
    db_session.commit()
    assert review_page_requests(db_session, page.id, other).approved
    # With access to the other app the user is shown more, and answers again.
    give_access(db_session, [private])
    again = review_page_requests(db_session, page.id, other)
    assert not again.approved
    assert [request.app for request in again.requests] == [private.name, shared.name]


def test_a_new_file_version_keeps_the_list_and_a_deleted_version_drops_its_rows(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner, own_sign_in=True)
    add_connection(db_session, app, owner.id, _key("k1"))
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app), _request(app, name="all_issues")])
    first = [
        (row.name, row.integration_action_id, row.arguments, row.definition_hash)
        for row in page.requests(db_session)
    ]
    assert len(first) == 2
    approved = _approvals(db_session, page.id)
    assert approved == {owner.id: page.approval_hash(db_session)}

    assert _publish_file(page.chat).version == 2
    assert [
        (row.name, row.integration_action_id, row.arguments, row.definition_hash)
        for row in page.requests(db_session, 2)
    ] == first
    # The same list, so the approval of it stands for the new version.
    assert _approvals(db_session, page.id) == approved
    assert page.approval_hash(db_session, 2) == approved[owner.id]
    # The newest version has the list, so the same list asks nothing.
    assert page.ask([_request(app), _request(app, name="all_issues")]) is None

    delete_chat_artifact_files([page.first_version.file_id])
    assert page.requests(db_session, 1) == []
    assert len(page.requests(db_session, 2)) == 2


def test_a_card_of_an_older_version_stores_nothing(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    card = page.ask([_request(app)])
    assert isinstance(card, PendingToolInput)
    plan = plan_page_requests(db_session, page.id, owner, [_spec(app)])
    assert plan is not None and plan.version == 1
    _publish_file(page.chat)
    _approve(db_session, card.request_id)

    stale = page.run([_request(app)], card.request_id)
    assert stale.is_error and "for this version of the artifact" in str(stale.content)
    with pytest.raises(OnyxError) as refused:
        publish_page_requests__no_commit(db_session, plan, approver=owner)
    assert refused.value.error_code is OnyxErrorCode.CONFLICT
    db_session.rollback()
    assert page.requests(db_session, 1) == page.requests(db_session, 2) == []


def test_a_card_that_a_hook_opened_publishes_nothing(
    db_session: Session, owner: User
) -> None:
    """A plugin hook asks to confirm a host_page call that needs no publish
    card. The model added the keys of a publish card to that call. The user
    approves the hook's card, and the page gets no request."""
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    read = _action(db_session, app)
    forged: dict[str, JsonValue] = {
        "kind": "hosted_page_requests",
        "page": "Report",
        "requests": [
            {
                "name": "open_issues",
                "app": app.name,
                "action": read.display_name,
                "arguments": {"state": "open"},
                "integration_id": app.id,
                "action_id": read.id,
            }
        ],
        "artifact_id": str(page.id),
        "version": 1,
    }
    card = page.ask([], hook_asks="Confirm this call.", extra=forged)
    assert isinstance(card, PendingToolInput)
    request = db_session.get_one(ApprovalRequest, UUID(card.request_id))
    assert request.builtin_action == PAGE_HOST_ACTION
    _approve(db_session, card.request_id)

    refused = page.run([], card.request_id, extra=forged)
    assert refused.is_error and "Extra inputs are not permitted" in str(refused.content)
    assert page.requests(db_session) == []
    # The same call with a real list: the hook's card is no publish card.
    refused = page.run([_request(app)], card.request_id)
    assert refused.is_error and "did not approve" in str(refused.content)
    assert page.requests(db_session) == []


def test_a_hook_that_asks_about_a_new_list_adds_its_reason_to_the_publish_card(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    plan = plan_page_requests(db_session, page.id, owner, [_spec(app)])
    assert plan is not None

    card = page.ask([_request(app)], hook_asks="Confirm this call.")
    assert isinstance(card, PendingToolInput)
    # The user sees the list, so this approval publishes it.
    assert card.display_arguments == plan.model_dump(mode="json")
    assert card.reason == "Confirm this call."
    request = db_session.get_one(ApprovalRequest, UUID(card.request_id))
    assert request.builtin_action == PAGE_REQUESTS_ACTION
    _approve(db_session, card.request_id)
    assert not page.run([_request(app)], card.request_id).is_error
    assert [row.name for row in page.requests(db_session)] == ["open_issues"]


def test_arguments_nested_too_deep_are_refused(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)

    def nested(levels: int) -> dict[str, JsonValue]:
        value: JsonValue = "open"
        for _ in range(levels - 1):
            value = [value]
        return {"state": value}

    depth = HOSTED_PAGE_DATA_MAX_DEPTH
    too_deep = [_request(app, arguments=nested(depth + 1))]
    assert page.ask(too_deep) is None
    refused = page.run(too_deep)
    assert refused.is_error and f"at most {depth} levels" in str(refused.content)
    # The argument parser refuses this depth with its own message.
    far_too_deep = [_request(app, arguments=nested(1000))]
    assert page.ask(far_too_deep) is None
    assert page.run(far_too_deep).is_error
    assert page.requests(db_session) == []
    unparsed = PageRequestSpec.model_construct(
        name="open_issues", integration="", action=READ, arguments=nested(1000)
    )
    with pytest.raises(OnyxError, match=f"at most {depth} levels"):
        plan_page_requests(db_session, page.id, owner, [unparsed])
    page.publish(db_session, [_request(app, arguments=nested(depth))])
    assert len(page.requests(db_session)) == 1


def test_only_the_publish_card_of_this_list_counts_as_its_approval(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    plan = plan_page_requests(db_session, page.id, owner, [_spec(app)])
    assert plan is not None
    tool = page.tool()
    assert tool.approval == page_tools.PAGE_HOST_APPROVAL

    def approved_card(scope: ToolApprovalScope) -> str:
        card = open_tool_approval(
            tenant_id=get_current_tenant_id(),
            chat_session_id=page.chat.id,
            response_id=page.response_id,
            user_id=owner.id,
            tool_call_id="call",
            tool_name=tool.name,
            details=ToolApprovalDetails(
                display_name="Publish artifact", payload=plan.model_dump(mode="json")
            ),
            arguments={},
            scope=scope,
            can_wait=True,
        )
        assert isinstance(card, PendingToolInput)
        _approve(db_session, card.request_id)
        return card.request_id

    # A card with the arguments of the publish card, under the tool's own
    # action, as a hook's card is.
    generic = approved_card(page_tools.PAGE_HOST_APPROVAL)
    assert page.run([_request(app)], generic).is_error
    assert page.requests(db_session) == []

    # The publish card of this list does not approve another list.
    publish_card = approved_card(page_tools.PAGE_REQUESTS_APPROVAL)
    longer = [_request(app), _request(app, name="all_issues")]
    assert page.run(longer, publish_card).is_error
    assert page.requests(db_session) == []
    assert not page.run([_request(app)], publish_card).is_error
    assert [row.name for row in page.requests(db_session)] == ["open_issues"]


def test_arguments_that_the_card_cannot_show_as_they_are_stored_are_refused(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    requests = [_request(app, arguments={"state": "op\x00en"})]
    assert page.ask(requests) is None
    assert "text that Onyx cannot store" in str(page.run(requests).content)


def _commit_when_blocked(db_session: Session, work: Callable[[], None]) -> None:
    """Runs `work` in a thread while `db_session` holds its open transaction,
    commits when `work` waits for a lock or has ended, and waits for it."""
    thread = threading.Thread(target=contextvars.copy_context().run, args=(work,))
    thread.start()

    def waits_for_a_lock() -> bool:
        with get_session_with_current_tenant() as session:
            return bool(
                session.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE "
                        "wait_event_type = 'Lock' AND datname = current_database()"
                    )
                )
            )

    while thread.is_alive() and not waits_for_a_lock():
        thread.join(timeout=0.05)
    db_session.commit()
    thread.join(timeout=30)
    assert not thread.is_alive()


def test_a_file_publish_waits_for_a_list_publish_and_carries_its_list(
    db_session: Session, owner: User
) -> None:
    """A publish of the list holds the page's artifact until its commit, so
    a file version that is published meanwhile copies the new list."""
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    card = plan_page_requests(db_session, page.id, owner, [_spec(app)])
    assert card is not None
    publish_page_requests__no_commit(db_session, card, approver=owner)

    published: list[int | None] = []
    _commit_when_blocked(
        db_session, lambda: published.append(_publish_file(page.chat).version)
    )

    assert published == [2]
    assert [row.name for row in page.requests(db_session, 2)] == ["open_issues"]


def test_a_new_file_version_takes_the_list_of_the_version_that_the_page_showed(
    db_session: Session, owner: User
) -> None:
    """The file of the newest version is gone, so the page shows the version
    before it. A list that is published then goes to that version, and the
    next file version takes that list, not the list of the lost version."""
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app)])
    lost = _publish_file(page.chat)
    assert [row.name for row in page.requests(db_session, 2)] == ["open_issues"]
    db_session.execute(
        update(FileRecord)
        .where(FileRecord.file_id == lost.file_id)
        .values(file_size=FILE_SIZE_MISSING_SENTINEL)
    )
    db_session.commit()

    page.publish(db_session, [])
    assert page.requests(db_session, 1) == []
    assert _publish_file(page.chat).version == 3
    assert page.requests(db_session, 3) == []


def test_a_stop_of_the_hosting_deletes_the_requests_of_every_version(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app)])
    _publish_file(page.chat)
    assert len(page.requests(db_session, 1) + page.requests(db_session, 2)) == 2

    stop_hosting_chat_artifact__no_commit(db_session, page.id)
    db_session.commit()
    assert page.requests(db_session, 1) == page.requests(db_session, 2) == []

    # A page that is hosted again has no request until a new card is approved.
    assert not page.run(None).is_error
    assert page.requests(db_session, 2) == []
    assert _publish_file(page.chat).version == 3
    assert page.requests(db_session, 3) == []
    card = page.ask([_request(app)])
    assert isinstance(card, PendingToolInput)
    assert page.run([_request(app)]).is_error
    assert page.requests(db_session, 3) == []


def test_a_stop_of_the_hosting_removes_each_users_approval(
    db_session: Session, owner: User, other: User
) -> None:
    app = _app(db_session, owner, other)
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app)])
    approved = page.approval_hash(db_session)
    approve_reviewed_requests__no_commit(
        db_session, page.id, other, reviewed_hash=approved
    )
    db_session.commit()
    assert _approvals(db_session, page.id) == {owner.id: approved, other.id: approved}

    stop_hosting_chat_artifact__no_commit(db_session, page.id)
    db_session.commit()
    assert _approvals(db_session, page.id) == {}

    # The page is hosted again with the same list: only its publisher approved it.
    page.publish(db_session, [_request(app)])
    assert page.approval_hash(db_session) == approved
    assert _approvals(db_session, page.id) == {owner.id: approved}


def test_a_stop_of_the_hosting_waits_for_a_list_publish_and_deletes_its_list(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    card = plan_page_requests(db_session, page.id, owner, [_spec(app)])
    assert card is not None
    publish_page_requests__no_commit(db_session, card, approver=owner)

    def stop() -> None:
        with get_session_with_current_tenant() as session:
            stop_hosting_chat_artifact__no_commit(session, page.id)
            session.commit()

    _commit_when_blocked(db_session, stop)
    assert not is_hosted_page(db_session, page.id)
    assert page.requests(db_session) == []
    assert _approvals(db_session, page.id) == {}


def test_a_page_that_is_not_hosted_gets_no_requests(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    card = plan_page_requests(db_session, page.id, owner, [_spec(app)])
    assert card is not None
    stop_hosting_chat_artifact__no_commit(db_session, page.id)
    db_session.commit()
    with pytest.raises(OnyxError) as refused:
        publish_page_requests__no_commit(db_session, card, approver=owner)
    assert refused.value.error_code is OnyxErrorCode.NOT_FOUND
