"""An admin hands a hosted page to a new owner: what moves with the page,
what the old owner loses, who is refused, and how the new owner reviews the
page's data requests and turns them on."""

from collections.abc import Callable, Generator
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import Response
from sqlalchemy import delete, event, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from onyx.access.access import user_can_access_chat_file
from onyx.agents.tools import PendingToolInput
from onyx.configs.constants import NotificationType
from onyx.db import hosted_page
from onyx.db.chat import (
    find_chat_artifact_file_messages,
    get_chat_published_files,
    get_user_published_file,
    save_chat_artifact,
)
from onyx.db.enums import ChatArtifactIndexStatus, HostedPageRole, ScheduledTaskStatus
from onyx.db.hosted_page import (
    get_hosted_page_role,
    is_hosted_page,
    list_hosted_pages,
    list_pages_editable_by_user,
    stop_hosting_chat_artifact__no_commit,
)
from onyx.db.hosted_page_data import get_page_data_value, write_page_data__no_commit
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
    ChatMessage,
    ChatSession,
    HostedPage,
    Notification,
    ScheduledTask,
    User,
)
from onyx.db.scheduled_task import (
    create_scheduled_task,
    pause_tasks_whose_page_is_gone__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.models import ChatFileType, FileDescriptor
from onyx.integrations import page_requests
from onyx.integrations.page_requests import (
    PageRequestsReview,
    PageRequestStopCause,
    plan_page_requests,
    publish_page_requests__no_commit,
)
from onyx.server.query_and_chat import chat_backend
from onyx.server.query_and_chat.chat_backend import (
    get_chat_artifact,
    get_hosted_page,
    hand_over_hosted_page_as_admin,
    review_hosted_page_requests,
    share_hosted_page_with_group,
    stop_hosting_chat_artifact,
    turn_on_hosted_page_requests,
)
from onyx.server.query_and_chat.models import (
    HostedPageHandOver,
    HostedPageShareRequest,
    PageRequestsTurnOn,
)
from onyx.tools.tool_implementations.sandbox import page_tools
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactAtPath,
    ArtifactById,
    published_path,
)
from tests.external_dependency_unit.background.test_hosted_page_retention import (
    _set_page_times,
)
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.db.test_hosted_page_shares import (
    MakeGroup,
)
from tests.external_dependency_unit.db.test_hosted_page_shares import (
    enterprise as enterprise,  # noqa: PLC0414
)
from tests.external_dependency_unit.db.test_hosted_page_shares import (
    make_group as make_group,  # noqa: PLC0414
)
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    turn_off_integrations,
)
from tests.external_dependency_unit.integrations.conftest import add_connection
from tests.external_dependency_unit.integrations.test_hosted_page_request_runs import (
    REQUEST,
    _Dashboard,
    _Server,
    _stopped,
)
from tests.external_dependency_unit.integrations.test_hosted_page_request_runs import (
    server as server,  # noqa: PLC0414
)
from tests.external_dependency_unit.integrations.test_hosted_page_requests import (
    _action,
    _approve,
    _key,
    _Page,
    _refresh_actions,
    _request,
    _spec,
)

pytestmark = pytest.mark.usefixtures("initialize_file_store")

Cause = PageRequestStopCause
_RRULE = "DTSTART:20260101T000000\nRRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0"


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_hand_over_owner")


@pytest.fixture
def heir(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_hand_over_heir")


@pytest.fixture
def viewer(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_hand_over_viewer")


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_hand_over_admin")


@pytest.fixture(autouse=True)
def hosted_pages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_tools, "load_hosted_pages_enabled", lambda: True)
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)


@pytest.fixture(autouse=True)
def index(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The search index's two calls of a hand-over, in their order."""
    calls = MagicMock()
    monkeypatch.setattr(chat_backend, "delete_chat_artifacts_from_index", calls.delete)
    monkeypatch.setattr(chat_backend, "send_chat_artifact_index_tasks", calls.send)
    return calls


@pytest.fixture(autouse=True)
def cleanup(db_session: Session, owner: User, heir: User) -> Generator[None]:
    try:
        yield
    finally:
        db_session.rollback()
        users = [owner.id, heir.id]
        db_session.execute(
            delete(ScheduledTask).where(ScheduledTask.user_id.in_(users))
        )
        db_session.execute(delete(Notification).where(Notification.user_id.in_(users)))
        db_session.commit()


def _hand_over(
    db_session: Session, admin: User, page_id: UUID, new_owner_id: UUID
) -> None:
    hand_over_hosted_page_as_admin(
        page_id,
        HostedPageHandOver(user_id=new_owner_id),
        user=admin,
        db_session=db_session,
    )
    db_session.expire_all()


def _refused(
    db_session: Session, attempt: Callable[[], object], code: OnyxErrorCode
) -> None:
    with pytest.raises(OnyxError) as error:
        attempt()
    assert error.value.error_code is code
    db_session.rollback()


def _artifact(db_session: Session, page_id: UUID) -> ChatArtifact:
    db_session.expire_all()
    return db_session.get_one(ChatArtifact, page_id)


def _notifications(
    db_session: Session, user: User, notif_type: NotificationType
) -> list[Notification]:
    return list(
        db_session.scalars(
            select(Notification).where(
                Notification.user_id == user.id, Notification.notif_type == notif_type
            )
        )
    )


def _review(db_session: Session, page_id: UUID, user: User) -> PageRequestsReview:
    db_session.expire_all()
    return review_hosted_page_requests(page_id, user=user, db_session=db_session)


def _turn_on(
    db_session: Session, page_id: UUID, user: User, version: int = 1
) -> PageRequestsReview:
    """The turn-on of the list that the user reviewed at `version`."""
    return turn_on_hosted_page_requests(
        page_id, PageRequestsTurnOn(version=version), user=user, db_session=db_session
    )


def _connect(db_session: Session, dashboard: _Dashboard, user: User) -> None:
    give_access(db_session, [dashboard.app], turned_on_for=[user.id])
    add_connection(db_session, dashboard.app, user.id, _key("heir-key"))
    db_session.commit()


def test_a_hand_over_moves_the_page_to_a_new_chat_of_the_new_owner(
    db_session: Session, owner: User, heir: User, viewer: User, admin: User
) -> None:
    page = _Page(db_session, owner)
    old_chat_id = page.chat.id
    for user in (heir, viewer):
        hosted_page.set_page_user_share__no_commit(
            db_session, page.id, user.id, HostedPageRole.VIEWER
        )
    write_page_data__no_commit(
        db_session, page.id, "tasks", ["a"], revision=None, user_id=owner.id
    )
    db_session.commit()

    _hand_over(db_session, admin, page.id, heir.id)

    artifact = _artifact(db_session, page.id)
    assert artifact.user_id == heir.id
    assert artifact.chat_session_id != old_chat_id
    chat = db_session.get_one(ChatSession, artifact.chat_session_id)
    # A chat of the new owner with the page's name and nothing of the old chat.
    assert (chat.user_id, chat.description, chat.deleted) == (heir.id, "Report", False)
    assert (
        db_session.scalars(
            select(ChatMessage.id).where(ChatMessage.chat_session_id == chat.id)
        ).all()
        == []
    )
    assert db_session.get_one(ChatSession, old_chat_id).user_id == owner.id

    assert get_hosted_page_role(db_session, page.id, heir) is HostedPageRole.OWNER
    assert get_hosted_page_role(db_session, page.id, owner) is None
    assert get_hosted_page_role(db_session, page.id, viewer) is HostedPageRole.VIEWER
    # The new owner's own share is gone: an owner needs none.
    shares = hosted_page.get_page_shares(db_session, [page.id])[page.id]
    assert [share.user_id for share in shares.users] == [viewer.id]
    saved = get_page_data_value(db_session, page.id, "tasks")
    assert saved is not None and saved.value == ["a"]

    view = get_hosted_page(page.id, Response(), user=heir)
    assert (view.chat_id, view.version, view.owner_email) == (chat.id, 1, heir.email)
    _refused(
        db_session,
        lambda: get_hosted_page(page.id, Response(), user=owner),
        OnyxErrorCode.NOT_FOUND,
    )


def test_the_old_owner_loses_the_pages_files_and_the_new_owner_gets_them(
    db_session: Session, owner: User, heir: User, admin: User
) -> None:
    page = _Page(db_session, owner)
    old_chat_id = page.chat.id
    second = save_chat_artifact(
        b"<h1>Report 2</h1>",
        name="report.html",
        mime_type="text/html",
        target=ArtifactById(artifact_id=page.id),
        title="Report",
        thumbnail=b"jpeg",
        preview_pdf=None,
    )
    assert second.thumbnail_file_id is not None
    file_ids = [page.first_version.file_id, second.file_id, second.thumbnail_file_id]
    # The old chat's response keeps its published files, as a saved one does.
    response = db_session.get_one(ChatMessage, page.response_id)
    kept = FileDescriptor(id="another-file", type=ChatFileType.DOC)
    response.files = [
        FileDescriptor(id=file_ids[0], type=ChatFileType.DOC),
        kept,
        FileDescriptor(id=file_ids[1], type=ChatFileType.DOC),
        FileDescriptor(id=file_ids[2], type=ChatFileType.IMAGE),
    ]
    db_session.commit()
    assert all(user_can_access_chat_file(f, owner, db_session) for f in file_ids)
    assert not any(user_can_access_chat_file(f, heir, db_session) for f in file_ids)

    _hand_over(db_session, admin, page.id, heir.id)

    assert not any(user_can_access_chat_file(f, owner, db_session) for f in file_ids)
    assert all(user_can_access_chat_file(f, heir, db_session) for f in file_ids)
    assert db_session.get_one(ChatMessage, page.response_id).files == [kept]
    # Each version went with the page.
    assert db_session.scalars(
        select(ChatArtifactVersion.version)
        .where(ChatArtifactVersion.artifact_id == page.id)
        .order_by(ChatArtifactVersion.version)
    ).all() == [1, 2]

    new_chat_id = _artifact(db_session, page.id).chat_session_id
    assert get_chat_published_files(old_chat_id, db_session) == []
    assert [
        file.artifact_id for file in get_chat_published_files(new_chat_id, db_session)
    ] == [page.id]
    for version in (None, 1):
        _refused(
            db_session,
            lambda version=version: get_chat_artifact(
                page.id, version, user=owner, db_session=db_session
            ),
            OnyxErrorCode.NOT_FOUND,
        )
        assert (
            get_chat_artifact(page.id, version, user=heir, db_session=db_session).access
            == "owner"
        )
    # The library of each user, which the agent's file tools read.
    assert get_user_published_file(db_session, owner.id, artifact_id=page.id) is None
    assert get_user_published_file(db_session, heir.id, artifact_id=page.id) is not None
    assert list_pages_editable_by_user(db_session, owner.id, offset=0, limit=10)[1] == 0
    assert [
        listed.artifact_id
        for listed in list_pages_editable_by_user(
            db_session, heir.id, offset=0, limit=10
        )[0]
    ] == [page.id]


def test_the_new_owner_publishes_and_stops_the_page_and_the_old_owner_cannot(
    db_session: Session, owner: User, heir: User, admin: User
) -> None:
    page = _Page(db_session, owner)
    _hand_over(db_session, admin, page.id, heir.id)

    published = save_chat_artifact(
        b"<h1>By the new owner</h1>",
        name="report.html",
        mime_type="text/html",
        target=ArtifactById(artifact_id=page.id),
        title="Report",
        thumbnail=None,
        preview_pdf=None,
        expected_version=1,
    )
    assert published.version == 2
    assert published.chat_id == _artifact(db_session, page.id).chat_session_id
    assert get_hosted_page(page.id, Response(), user=heir).version == 2

    _refused(
        db_session,
        lambda: stop_hosting_chat_artifact(page.id, user=owner, db_session=db_session),
        OnyxErrorCode.NOT_FOUND,
    )
    assert is_hosted_page(db_session, page.id)
    stop_hosting_chat_artifact(page.id, user=heir, db_session=db_session)
    assert not is_hosted_page(db_session, page.id)


def test_a_publish_of_the_file_in_the_new_chat_saves_a_version_of_the_page(
    db_session: Session, owner: User, heir: User, admin: User
) -> None:
    page = _Page(db_session, owner)
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == page.id)
        .values(path=published_path(page.chat.id, "pages/report.html"))
    )
    db_session.commit()

    _hand_over(db_session, admin, page.id, heir.id)

    new_chat_id = _artifact(db_session, page.id).chat_session_id
    published = save_chat_artifact(
        b"<h1>By the new owner</h1>",
        name="report.html",
        mime_type="text/html",
        target=ArtifactAtPath(
            chat_session_id=new_chat_id,
            path=published_path(new_chat_id, "pages/report.html"),
        ),
        title="Report",
        thumbnail=None,
        preview_pdf=None,
    )
    assert (published.artifact_id, published.version) == (page.id, 2)


def test_a_hand_over_tells_the_new_owner_and_ends_the_old_owners_warning(
    db_session: Session,
    owner: User,
    heir: User,
    admin: User,
    index: MagicMock,
) -> None:
    page = _Page(db_session, owner)
    _set_page_times(db_session, page.id, unused_days=91, warned_days_ago=1)
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == page.id)
        .values(index_status=ChatArtifactIndexStatus.INDEXED)
    )
    assert hosted_page.notify_page_owner__no_commit(db_session, page.id)
    db_session.commit()
    expiring = NotificationType.HOSTED_PAGE_EXPIRING
    assert len(_notifications(db_session, owner, expiring)) == 1

    _hand_over(db_session, admin, page.id, heir.id)

    assert _notifications(db_session, owner, expiring) == []
    assert db_session.get_one(HostedPage, page.id).expiry_warned_at is None
    [told] = _notifications(db_session, heir, NotificationType.HOSTED_PAGE_HANDED_OVER)
    assert told.title == 'You now own the artifact "Report"'
    assert told.additional_data == {
        "artifact_id": str(page.id),
        "link": f"/artifacts/{page.id}",
    }
    assert (
        _notifications(db_session, owner, NotificationType.HOSTED_PAGE_HANDED_OVER)
        == []
    )

    # The index's document named the old owner: it goes, then the page is
    # indexed for the new one.
    assert (
        _artifact(db_session, page.id).index_status is ChatArtifactIndexStatus.PENDING
    )
    assert [call[0] for call in index.mock_calls] == ["delete", "send"]
    index.delete.assert_called_once_with([page.id])
    index.send.assert_called_once_with([page.id])


def test_a_hand_over_is_refused_for_a_user_who_cannot_take_the_page(
    db_session: Session,
    owner: User,
    heir: User,
    admin: User,
    index: MagicMock,
) -> None:
    page = _Page(db_session, owner)
    not_hosted = _Page(db_session, owner)
    stop_hosting_chat_artifact__no_commit(db_session, not_hosted.id)
    heir.is_active = False
    db_session.commit()

    def refused(page_id: UUID, user_id: UUID, code: OnyxErrorCode) -> None:
        _refused(
            db_session, lambda: _hand_over(db_session, admin, page_id, user_id), code
        )

    refused(page.id, owner.id, OnyxErrorCode.INVALID_INPUT)
    refused(page.id, heir.id, OnyxErrorCode.INVALID_INPUT)
    refused(page.id, uuid4(), OnyxErrorCode.NOT_FOUND)
    refused(uuid4(), admin.id, OnyxErrorCode.NOT_FOUND)
    refused(not_hosted.id, admin.id, OnyxErrorCode.NOT_FOUND)

    for unchanged in (page, not_hosted):
        artifact = _artifact(db_session, unchanged.id)
        assert (artifact.user_id, artifact.chat_session_id) == (
            owner.id,
            unchanged.chat.id,
        )
    assert (
        db_session.scalars(
            select(ChatSession.id).where(ChatSession.user_id.in_([heir.id, admin.id]))
        ).all()
        == []
    )
    assert index.mock_calls == []


def test_a_user_with_no_access_to_onyx_cannot_take_a_page(
    db_session: Session, owner: User, admin: User, make_test_user: MakeTestUser
) -> None:
    page = _Page(db_session, owner)
    # In no group, so with no basic access.
    limited = make_test_user("page_hand_over_limited", assign_default_group=False)
    limited_id = limited.id
    _refused(
        db_session,
        lambda: _hand_over(db_session, admin, page.id, limited_id),
        OnyxErrorCode.INVALID_INPUT,
    )
    assert _artifact(db_session, page.id).user_id == owner.id


def test_a_hand_over_also_works_while_hosted_pages_are_off(
    db_session: Session,
    owner: User,
    heir: User,
    admin: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _Page(db_session, owner)
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: False)
    _hand_over(db_session, admin, page.id, heir.id)
    assert _artifact(db_session, page.id).user_id == heir.id


def test_the_old_owners_automation_of_the_page_pauses(
    db_session: Session, owner: User, heir: User, admin: User
) -> None:
    page = _Page(db_session, owner)
    task = create_scheduled_task(
        db_session=db_session,
        user_id=owner.id,
        name="Daily digest",
        prompt="Refresh the report",
        rrule=_RRULE,
        timezone="UTC",
        editor_mode="advanced",
        page_id=page.id,
    )
    db_session.commit()
    assert pause_tasks_whose_page_is_gone__no_commit(db_session) == []

    _hand_over(db_session, admin, page.id, heir.id)
    assert pause_tasks_whose_page_is_gone__no_commit(db_session) == [task.id]
    db_session.commit()
    assert (
        db_session.get_one(ScheduledTask, task.id).status is ScheduledTaskStatus.PAUSED
    )


def test_the_admins_list_names_the_new_owner_the_integrations_and_the_last_publish(
    db_session: Session, owner: User, heir: User, admin: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    plain = _Page(db_session, owner)
    _hand_over(db_session, admin, dashboard.page.id, heir.id)

    pages = {
        listed.artifact_id: listed
        for listed in list_hosted_pages(db_session, offset=0, limit=100)[0]
    }
    listed = pages[dashboard.page.id]
    assert listed.owner_email == heir.email
    assert listed.integrations == [dashboard.app.name]
    assert listed.published_at == db_session.scalar(
        select(ChatArtifactVersion.created_at).where(
            ChatArtifactVersion.artifact_id == dashboard.page.id
        )
    )
    assert pages[plain.id].integrations == []


def test_data_requests_stay_off_after_a_hand_over_until_the_new_owner_turns_them_on(
    db_session: Session,
    owner: User,
    heir: User,
    viewer: User,
    admin: User,
    server: _Server,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page_id = dashboard.page.id
    dashboard.share(db_session, viewer)
    assert dashboard.run().result == {"open": 3}
    assert not get_hosted_page(page_id, Response(), user=owner).requests_wait_for_owner
    assert not _review(db_session, page_id, owner).waits_for_owner

    _hand_over(db_session, admin, page_id, heir.id)
    assert dashboard.refused(heir) == _stopped(Cause.OWNER_CHANGED)
    assert dashboard.refused(viewer) == _stopped(Cause.OWNER_CHANGED)
    assert get_hosted_page(page_id, Response(), user=heir).requests_wait_for_owner
    # A viewer learns nothing of whose approval the page waits for.
    assert not get_hosted_page(page_id, Response(), user=viewer).requests_wait_for_owner

    # The new owner has no access to the app yet: the review says so, and a
    # turn-on changes nothing.
    turn_off_integrations(db_session, heir.id, [dashboard.app])
    review = _review(db_session, page_id, heir)
    assert review.waits_for_owner
    assert [(share.user_id, share.role) for share in review.shares.users] == [
        (viewer.id, HostedPageRole.VIEWER)
    ]
    [request] = review.requests
    assert (request.name, request.app, request.action, request.arguments) == (
        REQUEST,
        dashboard.app.name,
        _action(db_session, dashboard.app).display_name,
        {"state": "open"},
    )
    assert request.cause is Cause.NO_ACCESS
    after = _turn_on(db_session, page_id, heir)
    assert after.waits_for_owner and after.requests[0].cause is Cause.NO_ACCESS
    assert dashboard.refused(heir) == _stopped(Cause.OWNER_CHANGED)

    _connect(db_session, dashboard, heir)
    assert _review(db_session, page_id, heir).requests[0].cause is Cause.OWNER_CHANGED
    after = _turn_on(db_session, page_id, heir)
    assert not after.waits_for_owner and after.requests[0].cause is None
    assert not get_hosted_page(page_id, Response(), user=heir).requests_wait_for_owner
    # On the new owner's login, with a new call: never the old owner's result.
    assert dashboard.run(viewer).result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == [
        "Bearer owner-key",
        "Bearer heir-key",
    ]


def test_only_the_pages_owner_reviews_its_data_requests_and_turns_them_on(
    db_session: Session,
    owner: User,
    heir: User,
    viewer: User,
    admin: User,
    server: _Server,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page_id = dashboard.page.id
    dashboard.share(db_session, viewer)
    _hand_over(db_session, admin, page_id, heir.id)
    _connect(db_session, dashboard, heir)

    for route in (_review, _turn_on):
        for user, code in (
            (viewer, OnyxErrorCode.INSUFFICIENT_PERMISSIONS),
            (owner, OnyxErrorCode.NOT_FOUND),
            (admin, OnyxErrorCode.NOT_FOUND),
        ):
            _refused(
                db_session,
                lambda route=route, user=user: route(db_session, page_id, user),
                code,
            )
    assert dashboard.refused(heir) == _stopped(Cause.OWNER_CHANGED)


def test_a_turn_on_is_no_way_around_the_setting_or_a_changed_action(
    db_session: Session,
    owner: User,
    heir: User,
    admin: User,
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page_id = dashboard.page.id
    _hand_over(db_session, admin, page_id, heir.id)
    _connect(db_session, dashboard, heir)

    # The admin's setting is off: nothing turns on.
    monkeypatch.setattr(page_requests, "load_page_data_requests_enabled", lambda: False)
    after = _turn_on(db_session, page_id, heir)
    assert after.waits_for_owner and after.requests[0].cause is Cause.TURNED_OFF
    monkeypatch.setattr(page_requests, "load_page_data_requests_enabled", lambda: True)
    after = _turn_on(db_session, page_id, heir)
    assert not after.waits_for_owner and after.requests[0].cause is None

    # The list is this owner's now. Its action changes: a turn-on pins
    # nothing again, so only a publish with its card clears that.
    schema = dict(_action(db_session, dashboard.app).input_schema or {})
    _refresh_actions(
        db_session,
        dashboard.app,
        input_schema={**schema, "required": []},
        description="The same words.",
    )
    again = _turn_on(db_session, page_id, heir)
    assert not again.waits_for_owner
    assert again.requests[0].cause is Cause.DEFINITION_CHANGED
    assert dashboard.refused(heir) == _stopped(Cause.DEFINITION_CHANGED)


def test_a_hand_over_back_to_an_earlier_owner_leaves_the_data_off_until_a_turn_on(
    db_session: Session,
    owner: User,
    heir: User,
    viewer: User,
    admin: User,
    server: _Server,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page_id = dashboard.page.id
    assert dashboard.run().result == {"open": 3}

    _hand_over(db_session, admin, page_id, heir.id)
    # The second owner shares the page and publishes a version, and never
    # turns the data requests on.
    hosted_page.set_page_user_share__no_commit(
        db_session, page_id, viewer.id, HostedPageRole.VIEWER
    )
    db_session.commit()
    save_chat_artifact(
        b"<h1>By the second owner</h1>",
        name="report.html",
        mime_type="text/html",
        target=ArtifactById(artifact_id=page_id),
        title="Report",
        thumbnail=None,
        preview_pdf=None,
    )
    assert dashboard.refused(heir, version=2) == _stopped(Cause.OWNER_CHANGED)

    _hand_over(db_session, admin, page_id, owner.id)
    # Not on the first owner's login for the shares of the second, and not
    # the result that Onyx kept from before.
    assert dashboard.refused(viewer, version=2) == _stopped(Cause.OWNER_CHANGED)
    assert dashboard.refused(owner, version=2) == _stopped(Cause.OWNER_CHANGED)
    assert get_hosted_page(page_id, Response(), user=owner).requests_wait_for_owner
    review = _review(db_session, page_id, owner)
    assert review.waits_for_owner
    assert [share.user_id for share in review.shares.users] == [viewer.id]
    assert len(server.calls) == 1

    # A turn-on names the version that the owner reviewed.
    assert review.version == 2
    _refused(
        db_session,
        lambda: _turn_on(db_session, page_id, owner, version=1),
        OnyxErrorCode.CONFLICT,
    )
    after = _turn_on(db_session, page_id, owner, version=2)
    assert not after.waits_for_owner and after.requests[0].cause is None
    assert dashboard.run(viewer, version=2).result == {"open": 3}


def test_a_hand_over_scans_the_messages_one_time_before_it_locks_the_page(
    db_session: Session, owner: User, heir: User, admin: User
) -> None:
    """`chat_message.files` has no index. A page with many versions, which
    another chat of the owner also lists, costs one scan, and no open or
    publish of the page waits for it."""
    page = _Page(db_session, owner)
    versions = [
        save_chat_artifact(
            f"<h1>Report {number}</h1>".encode(),
            name="report.html",
            mime_type="text/html",
            target=ArtifactById(artifact_id=page.id),
            title="Report",
            thumbnail=b"jpeg",
            preview_pdf=None,
        )
        for number in range(2, 6)
    ]
    other_chat = _Page(db_session, owner)
    kept = FileDescriptor(id="another-file", type=ChatFileType.DOC)
    listed = db_session.get_one(ChatMessage, other_chat.response_id)
    listed.files = [
        kept,
        FileDescriptor(id=versions[1].file_id, type=ChatFileType.DOC),
    ]
    in_own_chat = db_session.get_one(ChatMessage, page.response_id)
    in_own_chat.files = [
        FileDescriptor(id=page.first_version.file_id, type=ChatFileType.DOC),
        FileDescriptor(id=str(versions[3].thumbnail_file_id), type=ChatFileType.IMAGE),
    ]
    db_session.commit()

    statements: list[str] = []

    def record(
        _connection: Connection,
        _cursor: object,
        statement: str,
        *_args: object,
    ) -> None:
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        _hand_over(db_session, admin, page.id, heir.id)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    scans = [
        index
        for index, statement in enumerate(statements)
        if "chat_message.files @>" in statement
    ]
    locks = [
        index for index, statement in enumerate(statements) if "FOR UPDATE" in statement
    ]
    assert len(scans) == 1 and len(locks) >= 2
    assert scans[0] < locks[0]
    # The artifact's row, then the page's, as a delete of the page locks them.
    assert "FROM chat_artifact" in statements[locks[0]]
    assert "FROM hosted_page" in statements[locks[1]]
    assert db_session.get_one(ChatMessage, other_chat.response_id).files == [kept]
    assert db_session.get_one(ChatMessage, page.response_id).files == []
    file_ids = [versions[1].file_id, str(versions[3].thumbnail_file_id)]
    assert not any(user_can_access_chat_file(f, owner, db_session) for f in file_ids)
    assert all(user_can_access_chat_file(f, heir, db_session) for f in file_ids)


def test_a_version_that_lands_after_the_scan_is_still_taken_out_of_the_messages(
    db_session: Session,
    owner: User,
    heir: User,
    admin: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _Page(db_session, owner)
    scanned = find_chat_artifact_file_messages(db_session, page.id)
    late = save_chat_artifact(
        b"<h1>Report 2</h1>",
        name="report.html",
        mime_type="text/html",
        target=ArtifactById(artifact_id=page.id),
        title="Report",
        thumbnail=None,
        preview_pdf=None,
    )
    response = db_session.get_one(ChatMessage, page.response_id)
    response.files = [FileDescriptor(id=late.file_id, type=ChatFileType.DOC)]
    db_session.commit()
    # The hand-over's scan ran before this version was published.
    monkeypatch.setattr(
        hosted_page, "find_chat_artifact_file_messages", lambda *_args: scanned
    )

    _hand_over(db_session, admin, page.id, heir.id)

    assert db_session.get_one(ChatMessage, page.response_id).files == []
    assert not user_can_access_chat_file(late.file_id, owner, db_session)


def test_a_card_that_the_old_owner_approves_after_the_hand_over_publishes_nothing(
    db_session: Session, owner: User, heir: User, admin: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    page = dashboard.page
    new_list = [_request(dashboard.app, name="closed_issues")]
    card = page.ask(new_list)
    assert isinstance(card, PendingToolInput)
    plan = plan_page_requests(
        db_session, page.id, owner, [_spec(dashboard.app, name="closed_issues")]
    )
    assert plan is not None

    _hand_over(db_session, admin, page.id, heir.id)

    _approve(db_session, card.request_id)
    refused = page.run(new_list, card.request_id)
    assert refused.is_error and "Artifact not found" in str(refused.content)
    _refused(
        db_session,
        lambda: publish_page_requests__no_commit(db_session, plan, approver=owner),
        OnyxErrorCode.NOT_FOUND,
    )
    [stored] = page.requests(db_session)
    assert (stored.name, stored.owner_id) == (REQUEST, None)


@pytest.mark.usefixtures("enterprise")
def test_the_old_owner_keeps_only_the_role_of_a_group_that_the_page_is_shared_with(
    db_session: Session,
    owner: User,
    heir: User,
    admin: User,
    make_group: MakeGroup,
) -> None:
    page = _Page(db_session, owner)
    group = make_group(owner)
    share_hosted_page_with_group(
        page.id,
        group.id,
        HostedPageShareRequest.model_validate({"role": HostedPageRole.VIEWER}),
        user=owner,
        db_session=db_session,
    )
    file_id = page.first_version.file_id

    _hand_over(db_session, admin, page.id, heir.id)

    assert get_hosted_page_role(db_session, page.id, owner) is HostedPageRole.VIEWER
    assert (
        get_hosted_page(page.id, Response(), user=owner).role is HostedPageRole.VIEWER
    )
    # A viewer: no file of the page, no publish, no stop, no review.
    assert not user_can_access_chat_file(file_id, owner, db_session)
    assert get_user_published_file(db_session, owner.id, artifact_id=page.id) is None
    for attempt, code in (
        (
            lambda: stop_hosting_chat_artifact(
                page.id, user=owner, db_session=db_session
            ),
            OnyxErrorCode.NOT_FOUND,
        ),
        (
            lambda: review_hosted_page_requests(
                page.id, user=owner, db_session=db_session
            ),
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
        ),
    ):
        _refused(db_session, attempt, code)
    assert is_hosted_page(db_session, page.id)
