"""Who controls the data requests of a hosted page: the admin's setting that
turns them off, each user's approval of the list that runs on that user's
login, and the rule that an automation's run never changes a list."""

from collections.abc import Callable, Generator
from uuid import UUID

import pytest
from fastapi import Response
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from onyx.agents.tools import PendingToolInput
from onyx.db import hosted_page
from onyx.db.enums import (
    HostedPageRole,
    IntegrationActionPolicyValue,
    ScheduledTaskRunStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.hosted_page import get_hosted_page_role, is_hosted_page
from onyx.db.hosted_page_data import get_page_data_value, write_page_data__no_commit
from onyx.db.integration_connection import delete_connection__no_commit
from onyx.db.models import (
    ChatArtifact,
    ChatSession,
    HostedPageRequest,
    HostedPageRequestApproval,
    Integration,
    ScheduledTask,
    User,
)
from onyx.db.scheduled_task import (
    create_scheduled_task,
    insert_run,
    mark_run_status,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import page_requests
from onyx.integrations.page_requests import (
    PageRequestReview,
    PageRequestSpec,
    PageRequestStopCause,
    approve_reviewed_requests__no_commit,
    page_request_problem,
    plan_page_requests,
)
from onyx.server.query_and_chat import chat_backend
from onyx.server.query_and_chat.chat_backend import (
    approve_hosted_page_requests,
    duplicate_hosted_page,
    review_hosted_page_requests,
    run_hosted_page_request,
)
from onyx.server.query_and_chat.models import (
    PageRequestResult,
    PageRequestRun,
    PageRequestsApprove,
)
from onyx.tools.tool_implementations.sandbox import page_tools
from onyx.tools.tool_implementations.sandbox.page_tools import RUN_REQUESTS_ERROR
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    set_policy,
    turn_off_integrations,
)
from tests.external_dependency_unit.integrations.test_hosted_page_request_runs import (
    OWNER_KEY,
    REQUEST,
    VIEWER_KEY,
    _Dashboard,
    _Server,
    _stopped,
)
from tests.external_dependency_unit.integrations.test_hosted_page_request_runs import (
    server as server,  # noqa: PLC0414
)
from tests.external_dependency_unit.integrations.test_hosted_page_requests import (
    READ,
    _action,
    _app,
    _approvals,
    _approve,
    _editor,
    _Page,
    _publish_file,
    _refresh_actions,
    _request,
    _spec,
)

pytestmark = pytest.mark.usefixtures("initialize_file_store")

ASK = IntegrationActionPolicyValue.ASK
Cause = PageRequestStopCause
_RRULE = "DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0"


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_request_controls_owner")


@pytest.fixture
def other(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_request_controls_other")


@pytest.fixture(autouse=True)
def hosted_pages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_tools, "load_hosted_pages_enabled", lambda: True)
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)


@pytest.fixture(autouse=True)
def cleanup(db_session: Session, owner: User, other: User) -> Generator[None]:
    try:
        yield
    finally:
        db_session.rollback()
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id.in_([owner.id, other.id]))
        )
        db_session.commit()


def _set_data_requests(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    monkeypatch.setattr(
        page_requests, "load_page_data_requests_enabled", lambda: enabled
    )


def _stored(db_session: Session, page: _Page, version: int = 1) -> HostedPageRequest:
    [stored] = page.requests(db_session, version)
    return stored


def test_the_setting_off_lists_no_request_and_stops_each_one(
    db_session: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app)])
    read = _action(db_session, app)
    published = _stored(db_session, page).definition_hash
    assert page_request_problem(db_session, owner, read, published) is None

    _set_data_requests(monkeypatch, False)
    assert page_request_problem(db_session, owner, read, None) is Cause.TURNED_OFF
    assert page_request_problem(db_session, owner, read, published) is Cause.TURNED_OFF
    # No card: the call runs and says why the list cannot be published.
    other_list = [_request(app, name="closed_issues")]
    assert page.ask(other_list) is None
    refused = page.run(other_list)
    assert refused.is_error and "turned off the data requests" in str(refused.content)
    assert [row.name for row in page.requests(db_session)] == ["open_issues"]

    _set_data_requests(monkeypatch, True)
    assert page_request_problem(db_session, owner, read, published) is None


def test_the_setting_off_still_removes_a_list_and_leaves_the_page_and_its_saved_data(
    db_session: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app)])

    _set_data_requests(monkeypatch, False)
    assert get_hosted_page_role(db_session, page.id, owner) is HostedPageRole.OWNER
    write_page_data__no_commit(
        db_session, page.id, "tasks", ["a"], revision=None, user_id=owner.id
    )
    db_session.commit()
    saved = get_page_data_value(db_session, page.id, "tasks")
    assert saved is not None and saved.value == ["a"]

    removed = page.publish(db_session, [])
    assert not removed.is_error
    assert page.requests(db_session) == []


def test_the_setting_off_stops_a_run_and_hides_its_kept_result(
    db_session: Session,
    owner: User,
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    assert dashboard.run().result == {"open": 3}

    _set_data_requests(monkeypatch, False)
    assert dashboard.refused() == _stopped(Cause.TURNED_OFF)
    _set_data_requests(monkeypatch, True)
    assert dashboard.run().result == {"open": 3}
    assert len(server.calls) == 1


def test_a_publish_is_the_publishers_approval_and_a_new_file_version_keeps_each_approval(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    dashboard.add_viewer(db_session, other)
    approved = page.approval_hash(db_session)
    assert _approvals(db_session, page.id) == {owner.id: approved, other.id: approved}

    _publish_file(page.chat)
    assert page.approval_hash(db_session, 2) == approved
    for user in (owner, other):
        assert dashboard.review(db_session, user).approved
        assert dashboard.run(user, version=2).result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == [OWNER_KEY, VIEWER_KEY]


def _hand_over(db_session: Session, page: _Page, new_owner: User) -> None:
    """What a change of the page's owner does to its rows: the page's file
    and its chat belong to the new owner."""
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id == page.chat.id)
        .values(user_id=new_owner.id)
    )
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == page.id)
        .values(user_id=new_owner.id)
    )
    db_session.commit()
    db_session.expire_all()


def test_a_new_owner_gets_no_data_until_that_owner_approves_the_list(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    dashboard.connect(db_session, other, "other-key")
    assert dashboard.run().result == {"open": 3}

    _hand_over(db_session, page, other)
    # The new owner could list the action, so only the approval is missing.
    read = _action(db_session, dashboard.app)
    published = _stored(db_session, page).definition_hash
    assert page_request_problem(db_session, other, read, published) is None
    # Not on the new owner's login, and not the result of the old owner's.
    assert dashboard.refused(other) == _stopped(Cause.NOT_APPROVED)
    assert len(server.calls) == 1

    # A new file version keeps the list as it is: still not approved.
    _publish_file(page.chat)
    assert dashboard.refused(other, version=2) == _stopped(Cause.NOT_APPROVED)

    # The page has this list, so its publish by the new owner approves nothing.
    assert (
        plan_page_requests(db_session, page.id, other, [_spec(dashboard.app)]) is None
    )
    assert dashboard.refused(other, version=2) == _stopped(Cause.NOT_APPROVED)
    dashboard.approve(db_session, other)
    assert dashboard.run(other, version=2).result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == [
        OWNER_KEY,
        "Bearer other-key",
    ]


def test_a_list_that_an_editor_publishes_runs_on_the_editors_login_and_asks_the_owner(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    _editor(db_session, page, other)
    dashboard.connect(db_session, other, "editor-key")

    closed = _spec(dashboard.app, name="closed_issues", arguments={"state": "closed"})
    dashboard.publish(db_session, [closed], publisher=other)
    # The publish is the editor's approval. The owner approved another list.
    assert dashboard.run(other, name="closed_issues").result == {"open": 3}
    assert dashboard.refused(owner, name="closed_issues") == _stopped(
        Cause.NOT_APPROVED
    )
    dashboard.approve(db_session, owner)
    assert dashboard.run(owner, name="closed_issues").result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == [
        "Bearer editor-key",
        OWNER_KEY,
    ]

    # An editor also removes the list.
    dashboard.publish(db_session, [], publisher=other)
    assert page.requests(db_session) == []


def test_a_request_runs_only_with_the_callers_approval_of_the_list_that_the_page_has(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    of_page = HostedPageRequestApproval.artifact_id == dashboard.page.id
    db_session.execute(
        update(HostedPageRequestApproval).where(of_page).values(approval_hash="0" * 64)
    )
    db_session.commit()
    assert dashboard.refused() == _stopped(Cause.NOT_APPROVED)

    db_session.execute(delete(HostedPageRequestApproval).where(of_page))
    db_session.commit()
    assert dashboard.refused() == _stopped(Cause.NOT_APPROVED)
    assert server.calls == []

    dashboard.approve(db_session, owner)
    assert dashboard.run().result == {"open": 3}


def _other_arguments(_db_session: Session, app: Integration) -> list[PageRequestSpec]:
    return [_spec(app, arguments={"state": "closed"})]


def _one_more_request(_db_session: Session, app: Integration) -> list[PageRequestSpec]:
    return [_spec(app), _spec(app, name="closed_issues")]


def _changed_action(db_session: Session, app: Integration) -> list[PageRequestSpec]:
    """The list that the page has, after the app changed the action."""
    schema = dict(_action(db_session, app).input_schema or {})
    _refresh_actions(
        db_session,
        app,
        input_schema={**schema, "required": []},
        description="The same words.",
    )
    return [_spec(app)]


@pytest.mark.parametrize(
    "another_list", [_other_arguments, _one_more_request, _changed_action]
)
def test_a_publish_of_another_list_asks_each_earlier_approver_again(
    db_session: Session,
    owner: User,
    other: User,
    server: _Server,
    another_list: Callable[[Session, Integration], list[PageRequestSpec]],
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    dashboard.add_viewer(db_session, other)
    assert dashboard.run(other).result == {"open": 3}
    approved = page.approval_hash(db_session)

    dashboard.publish(db_session, another_list(db_session, dashboard.app))

    published = page.approval_hash(db_session)
    assert published != approved
    assert _approvals(db_session, page.id) == {owner.id: published, other.id: approved}
    # The publish is the owner's approval of the new list.
    assert dashboard.run(owner).result == {"open": 3}
    assert dashboard.refused(other) == _stopped(Cause.NOT_APPROVED)
    assert not dashboard.review(db_session, other).approved
    assert dashboard.approve(db_session, other).approved
    assert dashboard.run(other).result == {"open": 3}


def test_an_approval_of_an_older_list_is_refused_and_stores_nothing(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    dashboard.add_viewer(db_session, other)
    first = page.approval_hash(db_session)
    dashboard.publish(db_session, _other_arguments(db_session, dashboard.app))
    reviewed = dashboard.review(db_session, other).approval_hash
    dashboard.publish(db_session, _one_more_request(db_session, dashboard.app))

    with pytest.raises(OnyxError) as refused:
        approve_reviewed_requests__no_commit(
            db_session, page.id, other, reviewed_hash=reviewed
        )
    assert refused.value.error_code is OnyxErrorCode.CONFLICT
    db_session.rollback()
    assert _approvals(db_session, page.id)[other.id] == first
    assert dashboard.refused(other) == _stopped(Cause.NOT_APPROVED)
    assert server.calls == []


def test_the_review_tells_a_reader_what_stops_each_request_on_that_readers_login(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    app = dashboard.app
    dashboard.share(db_session, other)
    listed = page.approval_hash(db_session)

    review = dashboard.review(db_session, owner)
    assert (review.approval_hash, review.approved) == (listed, True)
    assert review.requests == [
        PageRequestReview(
            name=REQUEST,
            integration_id=app.id,
            app=app.name,
            action=_action(db_session, app).display_name,
            arguments={"state": "open"},
            cause=None,
        )
    ]

    def on_viewers_login() -> tuple[bool, Cause | None]:
        review = dashboard.review(db_session, other)
        [request] = review.requests
        assert (review.approval_hash, request.name) == (listed, REQUEST)
        return review.approved, request.cause

    assert on_viewers_login() == (False, Cause.NO_ACCESS)
    give_access(db_session, [app], turned_on_for=[other.id])
    assert on_viewers_login() == (False, Cause.NOT_CONNECTED)
    dashboard.connect(db_session, other, "viewer-key")
    assert on_viewers_login() == (False, None)
    # The approval of the list and the rule are two answers.
    dashboard.approve(db_session, other)
    assert on_viewers_login() == (True, None)
    set_policy(db_session, app.id, READ, ASK, user_id=other.id)
    assert on_viewers_login() == (True, Cause.POLICY)
    assert dashboard.review(db_session, owner).requests[0].cause is None


def test_the_page_of_an_owner_who_left_stays_up_with_the_data_of_each_viewers_login(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    dashboard.add_viewer(db_session, other)

    # The owner is inactive, has no sign-in and turned the integration off.
    owner.is_active = False
    delete_connection__no_commit(db_session, dashboard.app.id, owner.id)
    turn_off_integrations(db_session, owner.id, [dashboard.app])
    assert (
        get_hosted_page_role(db_session, dashboard.page.id, other)
        is HostedPageRole.VIEWER
    )
    assert dashboard.run(other).result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == [VIEWER_KEY]


@pytest.mark.parametrize("by_owner", [True, False])
def test_a_duplicate_has_the_list_and_asks_its_owner_to_approve_it(
    db_session: Session,
    owner: User,
    other: User,
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
    by_owner: bool,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    dashboard.add_viewer(db_session, other)
    user, key = (owner, OWNER_KEY) if by_owner else (other, VIEWER_KEY)
    # The user approved the list of the page, and has a kept result of it.
    assert dashboard.run(user).result == {"open": 3}
    monkeypatch.setattr(
        chat_backend, "send_chat_artifact_index_tasks", lambda _ids: None
    )

    copy_id = duplicate_hosted_page(page.id, user=user).artifact_id

    def run_copy() -> PageRequestResult:
        return run_hosted_page_request(
            copy_id, REQUEST, PageRequestRun(version=1), Response(), user=user
        )

    assert _approvals(db_session, copy_id) == {}
    with pytest.raises(OnyxError) as refused:
        run_copy()
    assert (refused.value.extra or {}).get("cause") == Cause.NOT_APPROVED.value
    review = review_hosted_page_requests(copy_id, user=user, db_session=db_session)
    assert not review.approved
    assert review.requests == dashboard.review(db_session, user).requests

    approve_hosted_page_requests(
        copy_id,
        PageRequestsApprove(approval_hash=review.approval_hash),
        user=user,
        db_session=db_session,
    )
    assert run_copy().result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == [key, key]
    # The approval of the copy's list is for the copy only.
    assert _approvals(db_session, copy_id) == {user.id: review.approval_hash}


def _make_run_chat(db_session: Session, user: User, chat_id: UUID) -> None:
    """Makes the chat the chat of a run of an automation of `user`."""
    task = create_scheduled_task(
        db_session=db_session,
        user_id=user.id,
        name="Daily digest",
        prompt="Refresh the report",
        rrule=_RRULE,
        timezone="UTC",
        editor_mode="advanced",
    )
    run = insert_run(
        db_session=db_session,
        task_id=task.id,
        trigger_source=ScheduledTaskTriggerSource.SCHEDULED,
    )
    mark_run_status(
        db_session=db_session,
        run_id=run.id,
        status=ScheduledTaskRunStatus.RUNNING,
        chat_session_id=chat_id,
    )
    db_session.commit()


def test_a_run_of_an_automation_gets_no_card_and_publishes_no_list(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app)])
    _make_run_chat(db_session, owner, page.chat.id)

    for requests in ([_request(app, name="closed_issues")], []):
        # A run can wait for its owner, so only the tool keeps the card away.
        assert page.ask(requests) is None
        refused = page.run(requests)
        assert refused.is_error and RUN_REQUESTS_ERROR in str(refused.content)
    assert [row.name for row in page.requests(db_session)] == ["open_issues"]

    # The page as it is, with no list in the call, is no change.
    assert page.ask(None) is None
    assert not page.run(None).is_error


def test_an_approval_from_before_the_run_publishes_nothing_in_the_runs_chat(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    card = page.ask([_request(app)])
    assert isinstance(card, PendingToolInput)
    _approve(db_session, card.request_id)
    _make_run_chat(db_session, owner, page.chat.id)

    refused = page.run([_request(app)], card.request_id)
    assert refused.is_error and RUN_REQUESTS_ERROR in str(refused.content)
    assert page.requests(db_session) == []


def test_a_run_that_names_a_list_hosts_no_page(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    hosted_page.stop_hosting_chat_artifact__no_commit(db_session, page.id)
    db_session.commit()
    _make_run_chat(db_session, owner, page.chat.id)

    refused = page.run([_request(app)])
    assert refused.is_error and RUN_REQUESTS_ERROR in str(refused.content)
    assert not is_hosted_page(db_session, page.id)
    assert not page.run(None).is_error
    assert is_hosted_page(db_session, page.id)


def test_a_chat_of_another_users_run_is_no_run_chat_of_the_caller(
    db_session: Session, owner: User, other: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    other_page = _Page(db_session, other)
    _make_run_chat(db_session, other, other_page.chat.id)

    assert isinstance(page.ask([_request(app)]), PendingToolInput)
    with pytest.raises(OnyxError) as error:
        plan_page_requests(db_session, other_page.id, owner, [_spec(app)])
    assert error.value.error_code is OnyxErrorCode.NOT_FOUND
