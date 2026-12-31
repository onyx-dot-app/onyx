"""Who controls the data requests of a hosted page: the admin's setting that
turns them off, the owner whose login a list was approved for, and the rule
that an automation's run never changes a list."""

from collections.abc import Generator
from uuid import UUID

import pytest
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from onyx.agents.tools import PendingToolInput
from onyx.db import hosted_page
from onyx.db.enums import (
    HostedPageRole,
    ScheduledTaskRunStatus,
    ScheduledTaskTriggerSource,
)
from onyx.db.hosted_page import (
    get_hosted_page_role,
    is_hosted_page,
    set_page_user_share__no_commit,
)
from onyx.db.hosted_page_data import get_page_data_value, write_page_data__no_commit
from onyx.db.hosted_page_request import (
    page_requests_wait_for_owner,
    unpin_page_requests_owner__no_commit,
)
from onyx.db.models import (
    ChatArtifact,
    ChatSession,
    HostedPageRequest,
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
    PageRequestStopCause,
    page_request_problem,
    plan_page_requests,
    publish_page_requests__no_commit,
    stored_pins,
)
from onyx.tools.tool_implementations.sandbox import page_tools
from onyx.tools.tool_implementations.sandbox.page_tools import RUN_REQUESTS_ERROR
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import give_access
from tests.external_dependency_unit.integrations.conftest import add_connection
from tests.external_dependency_unit.integrations.test_hosted_page_request_runs import (
    _Dashboard,
    _Server,
    _stopped,
)
from tests.external_dependency_unit.integrations.test_hosted_page_request_runs import (
    server as server,  # noqa: PLC0414
)
from tests.external_dependency_unit.integrations.test_hosted_page_requests import (
    _action,
    _app,
    _approve,
    _key,
    _Page,
    _publish_file,
    _request,
    _spec,
)

pytestmark = pytest.mark.usefixtures("initialize_file_store")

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
    pins = stored_pins(_stored(db_session, page))
    assert page_request_problem(db_session, owner, read, pins) is None

    _set_data_requests(monkeypatch, False)
    assert page_request_problem(db_session, owner, read, None) is Cause.TURNED_OFF
    assert page_request_problem(db_session, owner, read, pins) is Cause.TURNED_OFF
    # No card: the call runs and says why the list cannot be published.
    other_list = [_request(app, name="closed_issues")]
    assert page.ask(other_list) is None
    refused = page.run(other_list)
    assert refused.is_error and "turned off the data requests" in str(refused.content)
    assert [row.name for row in page.requests(db_session)] == ["open_issues"]

    _set_data_requests(monkeypatch, True)
    assert page_request_problem(db_session, owner, read, pins) is None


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


def test_a_publish_pins_the_pages_owner_and_a_new_version_keeps_the_pin(
    db_session: Session, owner: User
) -> None:
    app = _app(db_session, owner)
    page = _Page(db_session, owner)
    page.publish(db_session, [_request(app)])
    assert _stored(db_session, page).owner_id == owner.id

    _publish_file(page.chat)
    assert _stored(db_session, page, version=2).owner_id == owner.id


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


def test_a_new_owner_gets_no_data_until_that_owner_publishes_the_list(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    give_access(db_session, [dashboard.app], turned_on_for=[other.id])
    add_connection(db_session, dashboard.app, other.id, _key("other-key"))
    db_session.commit()
    assert dashboard.run().result == {"open": 3}

    _hand_over(db_session, page, other)
    # The new owner could list the action, so nothing else stops the request.
    read = _action(db_session, dashboard.app)
    assert page_request_problem(db_session, other, read, None) is None
    pins = stored_pins(_stored(db_session, page))
    assert page_request_problem(db_session, other, read, pins) is Cause.OWNER_CHANGED
    # Not on the new owner's login, and not the result of the old owner's.
    assert dashboard.refused(other) == _stopped(Cause.OWNER_CHANGED)
    assert len(server.calls) == 1

    # A new file version keeps the list as it is: still not the new owner's.
    _publish_file(page.chat)
    assert dashboard.refused(other, version=2) == _stopped(Cause.OWNER_CHANGED)

    # The same list is not the page's live list, so the new owner gets a card.
    card = plan_page_requests(db_session, page.id, other, [_spec(dashboard.app)])
    assert card is not None
    publish_page_requests__no_commit(db_session, card, approver=other)
    db_session.commit()
    assert _stored(db_session, page, version=2).owner_id == other.id
    assert dashboard.run(other, version=2).result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == [
        "Bearer owner-key",
        "Bearer other-key",
    ]


def _editor(db_session: Session, page: _Page, user: User) -> None:
    set_page_user_share__no_commit(db_session, page.id, user.id, HostedPageRole.EDITOR)
    db_session.commit()


def test_a_list_that_waits_for_its_owner_still_waits_after_a_publish_of_an_editor(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    unpin_page_requests_owner__no_commit(db_session, page.id)
    db_session.commit()
    _editor(db_session, page, other)

    card = plan_page_requests(db_session, page.id, other, [_spec(dashboard.app)])
    assert card is not None
    publish_page_requests__no_commit(db_session, card, approver=other)
    db_session.commit()
    assert _stored(db_session, page).owner_id is None
    assert page_requests_wait_for_owner(db_session, page.id, 1, owner.id)
    assert dashboard.refused() == _stopped(Cause.OWNER_CHANGED)
    assert server.calls == []

    # An empty list would leave nothing that waits.
    no_requests = card.model_copy(update={"requests": []})
    with pytest.raises(OnyxError) as refused:
        publish_page_requests__no_commit(db_session, no_requests, approver=other)
    assert refused.value.error_code is OnyxErrorCode.INVALID_INPUT
    db_session.rollback()
    assert _stored(db_session, page).owner_id is None

    # The owner's own publish turns the list on.
    card = plan_page_requests(db_session, page.id, owner, [_spec(dashboard.app)])
    assert card is not None
    publish_page_requests__no_commit(db_session, card, approver=owner)
    db_session.commit()
    assert _stored(db_session, page).owner_id == owner.id
    assert dashboard.run().result == {"open": 3}


def test_a_list_that_an_editor_publishes_runs_on_the_login_of_the_pages_owner(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    _editor(db_session, page, other)

    card = plan_page_requests(
        db_session, page.id, other, [_spec(dashboard.app, name="closed_issues")]
    )
    assert card is not None
    publish_page_requests__no_commit(db_session, card, approver=other)
    db_session.commit()
    assert _stored(db_session, page).owner_id == owner.id
    assert not page_requests_wait_for_owner(db_session, page.id, 1, owner.id)
    assert dashboard.run(name="closed_issues").result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == ["Bearer owner-key"]

    # While nothing waits, an editor also removes the list.
    no_requests = card.model_copy(update={"requests": []})
    publish_page_requests__no_commit(db_session, no_requests, approver=other)
    db_session.commit()
    assert page.requests(db_session) == []


def test_a_request_with_no_pinned_owner_does_not_run(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    db_session.execute(
        update(HostedPageRequest)
        .where(HostedPageRequest.artifact_id == dashboard.page.id)
        .values(owner_id=None)
    )
    db_session.commit()
    assert dashboard.refused() == _stopped(Cause.OWNER_CHANGED)
    assert server.calls == []


def test_the_page_of_an_owner_who_left_stays_up_without_its_data(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    dashboard.share(db_session, other)
    assert dashboard.run(other).result == {"open": 3}

    owner.is_active = False
    db_session.commit()
    assert (
        get_hosted_page_role(db_session, dashboard.page.id, other)
        is HostedPageRole.VIEWER
    )
    assert dashboard.refused(other) == _stopped(Cause.OWNER_INACTIVE)
    assert len(server.calls) == 1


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
