"""An editor of a hosted page publishes a version with other data requests.
They run on the editor's login at once, the page asks each other user to
approve them, and the owner is told."""

import json
from collections.abc import Generator
from uuid import UUID

import pytest
from pydantic import JsonValue
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.agents.tools import PendingToolInput, ToolInvocation
from onyx.chat.tool_approvals import open_tool_approval
from onyx.configs.constants import MessageType, NotificationType
from onyx.db.enums import HostedPageRole
from onyx.db.hosted_page import set_page_user_share__no_commit
from onyx.db.models import ApprovalRequest, ChatMessage, Notification, User
from onyx.integrations.models import PAGE_REQUESTS_ACTION
from onyx.integrations.page_requests import PageRequestStopCause
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolResult
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.sandbox.page_tools import (
    UNASKED_REQUESTS_NOTE,
    PublishPageVersionTool,
)
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.hosted_page_helpers import (
    _chat,
    _set_hosted_pages,
    _turn,
    _versions,
)
from tests.external_dependency_unit.integrations.test_hosted_page_request_runs import (
    OWNER_KEY,
    REQUEST,
    _Dashboard,
    _Server,
    _stopped,
)
from tests.external_dependency_unit.integrations.test_hosted_page_request_runs import (
    server as server,  # noqa: PLC0414
)
from tests.external_dependency_unit.integrations.test_hosted_page_requests import (
    _approvals,
    _approve,
    _request,
)

pytestmark = pytest.mark.usefixtures("initialize_file_store")

OTHER = "closed_issues"
EDITOR_KEY = "Bearer editor-key"
NOT_APPROVED = _stopped(PageRequestStopCause.NOT_APPROVED)


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_editor_requests_owner")


@pytest.fixture
def editor(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_editor_requests_editor")


@pytest.fixture(autouse=True)
def hosted_pages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_hosted_pages(monkeypatch, True)


@pytest.fixture(autouse=True)
def cleanup(db_session: Session, owner: User, editor: User) -> Generator[None]:
    try:
        yield
    finally:
        db_session.rollback()
        db_session.execute(
            delete(Notification).where(Notification.user_id.in_([owner.id, editor.id]))
        )
        db_session.commit()


class _Publisher:
    """A chat of `user` whose agent publishes versions of the page with
    `publish_page_version`, and the response that its cards belong to."""

    def __init__(self, db_session: Session, user: User, page: UUID) -> None:
        self.user = user
        self.page = page
        self.chat_id = _chat(db_session, user).id
        response = ChatMessage(
            chat_session_id=self.chat_id,
            message="",
            token_count=0,
            message_type=MessageType.ASSISTANT,
        )
        db_session.add(response)
        db_session.commit()
        self.response_id = response.id

    def _tool(self) -> PublishPageVersionTool:
        return PublishPageVersionTool(_turn(self.user, self.chat_id))

    def _arguments(
        self, version: int, requests: list[dict[str, JsonValue]] | None
    ) -> dict[str, JsonValue]:
        arguments: dict[str, JsonValue] = {
            "page_id": str(self.page),
            "file": "out/report.html",
            "expected_current_version": version,
        }
        if requests is not None:
            arguments["data_requests"] = list(requests)
        return arguments

    def ask(
        self, version: int, requests: list[dict[str, JsonValue]] | None
    ) -> PendingToolInput | None:
        """The card that the call waits for, or None for a call that runs
        with no approval."""
        tool = self._tool()
        arguments = self._arguments(version, requests)
        details = tool.call_approval_details("run", "call", arguments)
        if details is None:
            return None
        assert details.builtin_action == PAGE_REQUESTS_ACTION
        assert tool.approval is not None
        card = open_tool_approval(
            tenant_id=get_current_tenant_id(),
            chat_session_id=self.chat_id,
            response_id=self.response_id,
            user_id=self.user.id,
            tool_call_id="call",
            tool_name=tool.name,
            details=details,
            arguments=arguments,
            scope=tool.approval.model_copy(
                update={"builtin_action": details.builtin_action}
            ),
            can_wait=True,
        )
        assert isinstance(card, PendingToolInput)
        return card

    def run(
        self,
        version: int,
        requests: list[dict[str, JsonValue]] | None,
        approval_id: str | None = None,
    ) -> ToolResult:
        result = self._tool().run(
            ToolInvocation(
                call_id="call",
                arguments=self._arguments(version, requests),
                cancellation=CancellationSignal(),
                update=lambda _progress: None,
                approval_id=approval_id,
            ),
            ToolContext(),
        )
        assert isinstance(result, ToolResult)
        return result

    def publish(
        self, db_session: Session, version: int, requests: list[dict[str, JsonValue]]
    ) -> ToolResult:
        """The call with the user's approval of its card."""
        card = self.ask(version, requests)
        assert card is not None
        _approve(db_session, card.request_id)
        return self.run(version, requests, card.request_id)


def _told(db_session: Session, user: User) -> list[Notification]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(Notification)
            .where(
                Notification.user_id == user.id,
                Notification.notif_type
                == NotificationType.HOSTED_PAGE_REQUESTS_CHANGED,
            )
            .order_by(Notification.id)
        )
    )


def _editor_of(db_session: Session, dashboard: _Dashboard, editor: User) -> _Publisher:
    """Makes the user an editor of the page, with a sign-in of their own to
    the page's integration."""
    set_page_user_share__no_commit(
        db_session, dashboard.page.id, editor.id, HostedPageRole.EDITOR
    )
    db_session.commit()
    dashboard.connect(db_session, editor, "editor-key")
    return _Publisher(db_session, editor, dashboard.page.id)


def test_an_editors_list_runs_on_the_editors_login_at_once_and_the_owner_is_told(
    db_session: Session, owner: User, editor: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    publisher = _editor_of(db_session, dashboard, editor)
    other_list = [_request(dashboard.app, name=OTHER, arguments={"state": "closed"})]

    # A list that the editor did not approve publishes no version.
    refused = publisher.run(1, other_list)
    assert refused.is_error and "did not approve" in str(refused.content)
    assert _versions(db_session, page.id) == [1]

    card = publisher.ask(1, other_list)
    assert card is not None and card.display_name == "Publish data requests"
    request = db_session.get_one(ApprovalRequest, UUID(card.request_id))
    assert request.builtin_action == PAGE_REQUESTS_ACTION
    _approve(db_session, card.request_id)
    published = publisher.run(1, other_list, card.request_id)

    assert not published.is_error, published.content
    assert json.loads(str(published.content))["data_requests"] == [OTHER]
    assert _versions(db_session, page.id) == [1, 2]
    assert [stored.name for stored in page.requests(db_session, 2)] == [OTHER]
    # The card was the editor's approval, so the list runs for the editor.
    assert dashboard.run(editor, name=OTHER, version=2).result == {"open": 3}
    # The owner approved the list before it, and is asked like any other user.
    assert dashboard.refused(owner, name=OTHER, version=2) == NOT_APPROVED
    assert [call["authorization"] for call in server.calls] == [EDITOR_KEY]
    assert dashboard.approve(db_session, owner).approved
    assert dashboard.run(owner, name=OTHER, version=2).result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == [EDITOR_KEY, OWNER_KEY]

    [told] = _told(db_session, owner)
    assert told.title == 'The data requests of your artifact "Report" changed'
    assert told.description is not None and editor.email in told.description
    assert "Each person who opens the artifact is asked to allow" in told.description
    assert told.additional_data == {
        "artifact_id": str(page.id),
        "link": f"/artifacts/{page.id}",
        "version": 2,
    }
    assert _told(db_session, editor) == []

    # Each later change tells the owner again, also a removal of the list.
    assert not publisher.publish(db_session, 2, []).is_error
    assert page.requests(db_session, 3) == []
    assert len(_told(db_session, owner)) == 2


def test_an_editors_version_that_keeps_the_list_asks_each_user_again_and_tells_nobody(
    db_session: Session, owner: User, editor: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    publisher = _editor_of(db_session, dashboard, editor)
    same_list = [_request(dashboard.app)]
    approved = _approvals(db_session, page.id)
    assert approved == {owner.id: page.approval_hash(db_session)}

    # A call that names no list, and one that names the list that the page has.
    assert publisher.ask(1, None) is None
    assert not publisher.run(1, None).is_error
    assert publisher.ask(2, same_list) is None
    named = publisher.run(2, same_list)

    assert not named.is_error, named.content
    assert json.loads(str(named.content))["data_requests"] == [REQUEST]
    assert _versions(db_session, page.id) == [1, 2, 3]
    # The owner approved the list under a version of the owner's own. The
    # code of the page is the editor's now, so the owner answers again.
    assert _approvals(db_session, page.id) == approved
    assert page.approval_hash(db_session, 3) != approved[owner.id]
    assert dashboard.refused(owner, version=3) == NOT_APPROVED
    dashboard.approve(db_session, owner)
    assert dashboard.run(owner, version=3).result == {"open": 3}
    # The editor got no card for the list that the page has, so approved nothing.
    assert dashboard.refused(editor, version=3) == NOT_APPROVED
    assert _told(db_session, owner) == []


def test_the_owners_own_version_with_another_list_runs_at_once_and_tells_nobody(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    publisher = _Publisher(db_session, owner, page.id)

    published = publisher.publish(db_session, 1, [_request(dashboard.app, name=OTHER)])

    assert not published.is_error, published.content
    assert [stored.name for stored in page.requests(db_session, 2)] == [OTHER]
    assert dashboard.run(name=OTHER, version=2).result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == [OWNER_KEY]
    assert _told(db_session, owner) == []


def test_a_version_from_a_turn_that_cannot_ask_keeps_the_list_and_says_so(
    db_session: Session, owner: User, editor: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    publisher = _editor_of(db_session, dashboard, editor)
    before = [stored.name for stored in page.requests(db_session, 1)]
    tool = PublishPageVersionTool(_turn(editor, publisher.chat_id))
    tool.approval = None

    result = tool.run(
        ToolInvocation(
            call_id="call",
            arguments=publisher._arguments(
                1, [_request(dashboard.app, name=OTHER, arguments={"state": "closed"})]
            ),
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
            approval_id=None,
        ),
        ToolContext(),
    )

    assert isinstance(result, ToolResult)
    assert not result.is_error, result.content
    told = json.loads(str(result.content))
    assert told["note"] == UNASKED_REQUESTS_NOTE and "data_requests" not in told
    assert _versions(db_session, page.id) == [1, 2]
    assert [stored.name for stored in page.requests(db_session, 2)] == before
    assert _told(db_session, owner) == []
