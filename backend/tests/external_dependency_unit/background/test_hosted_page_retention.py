from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.hosted_pages import tasks as page_tasks
from onyx.background.celery.tasks.hosted_pages.tasks import (
    check_for_unused_hosted_pages,
)
from onyx.configs.constants import DEFAULT_PERSONA_ID, NotificationType
from onyx.db.chat import (
    delete_chat_artifact,
    get_chat_artifact_file,
    save_chat_artifact,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.hosted_page import (
    HostedPageTimes,
    claim_hosted_page_for_delete,
    host_own_chat_artifact__no_commit,
    is_hosted_page,
    notify_page_owner__no_commit,
    record_page_open__no_commit,
    stop_hosting_chat_artifact__no_commit,
)
from onyx.db.models import (
    ChatArtifact,
    ChatSession,
    HostedPage,
    Notification,
    User,
)
from onyx.server.settings.models import Settings
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("hosted_page_retention_owner")


def _use_settings(monkeypatch: pytest.MonkeyPatch, **fields: bool | int) -> None:
    settings = Settings.model_validate({"hosted_pages_enabled": True, **fields})
    monkeypatch.setattr(
        page_tasks,
        "load_settings",
        lambda raise_on_error=False: settings,  # noqa: ARG005
    )


@pytest.fixture(autouse=True)
def retention_of_90_days(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_settings(monkeypatch)


def _set_page_times(
    db_session: Session,
    artifact_id: UUID,
    *,
    unused_days: int,
    warned_days_ago: int | None,
) -> None:
    """Makes the page one that nobody opened for `unused_days`, with a warning
    of `warned_days_ago` or none."""
    now = datetime.now(timezone.utc)
    db_session.execute(
        update(HostedPage)
        .where(HostedPage.artifact_id == artifact_id)
        .values(
            created_at=now - timedelta(days=unused_days),
            last_opened_at=None,
            expiry_warned_at=None
            if warned_days_ago is None
            else now - timedelta(days=warned_days_ago),
        )
    )
    db_session.commit()


def _hosted_page(
    db_session: Session,
    owner: User,
    *,
    unused_days: int,
    warned_days_ago: int | None = None,
    chat_deleted: bool = False,
) -> UUID:
    chat = ChatSession(id=uuid4(), user_id=owner.id, persona_id=DEFAULT_PERSONA_ID)
    db_session.add(chat)
    db_session.commit()
    artifact_id = save_chat_artifact(
        b"<h1>Report</h1>",
        name="report.html",
        mime_type="text/html",
        target=ArtifactAtPath(chat_session_id=chat.id, path="/w/report.html"),
        title="Report",
        thumbnail=None,
        preview_pdf=None,
    ).artifact_id
    assert artifact_id is not None
    host_own_chat_artifact__no_commit(db_session, artifact_id, owner.id, chat_id=None)
    chat.deleted = chat_deleted
    _set_page_times(
        db_session,
        artifact_id,
        unused_days=unused_days,
        warned_days_ago=warned_days_ago,
    )
    return artifact_id


def _run() -> None:
    check_for_unused_hosted_pages.run(tenant_id=get_current_tenant_id())


def _pages_past_their_warning_week(
    db_session: Session, owner: User, count: int
) -> list[UUID]:
    """Pages whose owner got the warning 8 days ago and did not open them."""
    pages = [_hosted_page(db_session, owner, unused_days=83) for _ in range(count)]
    _run()
    for page in pages:
        _set_page_times(db_session, page, unused_days=91, warned_days_ago=8)
    return pages


def _warnings(db_session: Session, owner: User) -> list[Notification]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(Notification).where(
                Notification.user_id == owner.id,
                Notification.notif_type == NotificationType.HOSTED_PAGE_EXPIRING,
            )
        )
    )


def _page(db_session: Session, artifact_id: UUID) -> HostedPage | None:
    db_session.expire_all()
    return db_session.get(HostedPage, artifact_id)


def _warned_days_ago(db_session: Session, artifact_id: UUID) -> int | None:
    page = _page(db_session, artifact_id)
    assert page is not None
    if page.expiry_warned_at is None:
        return None
    return (datetime.now(timezone.utc) - page.expiry_warned_at).days


def test_an_unused_page_gets_a_warning_and_is_deleted_a_week_later(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> None:
    fresh = _hosted_page(db_session, owner, unused_days=10)
    unused = _hosted_page(db_session, owner, unused_days=84)

    _run()

    [warning] = _warnings(db_session, owner)
    assert warning.title == 'Your page "Report" will be deleted'
    assert warning.additional_data == {
        "artifact_id": str(unused),
        "link": f"/pages/{unused}",
    }
    assert _warned_days_ago(db_session, unused) == 0
    assert _warned_days_ago(db_session, fresh) is None

    # A second run in the same week warns nobody again and deletes nothing.
    _run()
    assert len(_warnings(db_session, owner)) == 1
    assert _page(db_session, unused) is not None

    _set_page_times(db_session, unused, unused_days=91, warned_days_ago=8)
    _run()

    assert _page(db_session, unused) is None
    assert get_chat_artifact_file(db_session, unused, None) is None
    assert _warnings(db_session, owner) == []
    assert _page(db_session, fresh) is not None
    assert get_chat_artifact_file(db_session, fresh, None) is not None


def test_a_page_that_its_owner_opens_after_the_warning_is_kept(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=83)
    _run()
    assert len(_warnings(db_session, owner)) == 1
    _set_page_times(db_session, page, unused_days=91, warned_days_ago=8)

    record_page_open__no_commit(db_session, page)
    db_session.commit()
    _run()

    assert _warned_days_ago(db_session, page) is None
    assert _warnings(db_session, owner) == []


def test_a_stop_of_the_hosting_withdraws_the_warning(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=83)
    _run()
    assert len(_warnings(db_session, owner)) == 1

    stop_hosting_chat_artifact__no_commit(db_session, page)
    db_session.commit()

    assert _warnings(db_session, owner) == []
    assert get_chat_artifact_file(db_session, page, None) is not None


def test_a_page_past_a_shortened_period_is_warned_before_it_is_deleted(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=60)
    _use_settings(monkeypatch, hosted_page_retention_days=30)

    _run()

    assert _warned_days_ago(db_session, page) == 0
    assert len(_warnings(db_session, owner)) == 1


def test_a_warning_that_no_run_acted_on_in_time_starts_a_new_week(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> None:
    """The workers were down, the tenant was paused, or the period grew: the
    owner may not have seen the old warning."""
    page = _hosted_page(db_session, owner, unused_days=83)
    _run()
    [old_warning] = _warnings(db_session, owner)
    old_warning_id = old_warning.id
    _set_page_times(db_session, page, unused_days=400, warned_days_ago=30)

    _run()

    assert _warned_days_ago(db_session, page) == 0
    [new_warning] = _warnings(db_session, owner)
    assert new_warning.id != old_warning_id


def test_a_longer_period_withdraws_the_warning_of_a_page_that_is_no_longer_due(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=84)
    _run()
    assert len(_warnings(db_session, owner)) == 1

    _use_settings(monkeypatch, hosted_page_retention_days=365)
    _run()

    assert _warned_days_ago(db_session, page) is None
    assert _warnings(db_session, owner) == []


def test_no_warning_week_runs_while_pages_are_off(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=83)
    _run()
    assert len(_warnings(db_session, owner)) == 1
    _set_page_times(db_session, page, unused_days=91, warned_days_ago=8)

    _use_settings(monkeypatch, hosted_pages_enabled=False)
    _run()

    assert _warned_days_ago(db_session, page) is None
    assert _warnings(db_session, owner) == []

    # Back on, the owner gets a new week.
    _use_settings(monkeypatch)
    _run()
    assert _warned_days_ago(db_session, page) == 0
    assert len(_warnings(db_session, owner)) == 1


def test_no_page_is_touched_while_the_settings_cannot_be_read(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=91, warned_days_ago=8)

    def no_settings(raise_on_error: bool = False) -> Settings:  # noqa: ARG001
        raise RuntimeError("kv down")

    monkeypatch.setattr(page_tasks, "load_settings", no_settings)
    _run()

    assert _warned_days_ago(db_session, page) == 8


def test_a_delete_that_fails_is_tried_again_on_the_next_run(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    [page] = _pages_past_their_warning_week(db_session, owner, 1)
    hosted_during_the_delete: list[bool] = []

    def file_store_down(artifact_id: UUID) -> int:
        with get_session_with_current_tenant() as other_session:
            hosted_during_the_delete.append(is_hosted_page(other_session, artifact_id))
        raise RuntimeError("file store down")

    monkeypatch.setattr(page_tasks, "delete_chat_artifact", file_store_down)
    _run()
    # An open during the delete finds no page, so it cannot lose a page that
    # it seemed to keep.
    assert hosted_during_the_delete == [False]
    assert _warned_days_ago(db_session, page) == 8
    assert len(_warnings(db_session, owner)) == 1
    assert get_chat_artifact_file(db_session, page, None) is not None

    monkeypatch.setattr(page_tasks, "delete_chat_artifact", delete_chat_artifact)
    _run()
    assert _page(db_session, page) is None


def test_a_page_that_its_owner_cannot_open_gets_no_warning_week(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=400, chat_deleted=True)

    _run()

    assert _warned_days_ago(db_session, page) is None
    assert _warnings(db_session, owner) == []


def test_a_hosting_that_the_owner_starts_during_a_failed_delete_stays(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    [page] = _pages_past_their_warning_week(db_session, owner, 1)

    def host_again_then_fail(artifact_id: UUID) -> int:
        with get_session_with_current_tenant() as other_session:
            host_own_chat_artifact__no_commit(
                other_session, artifact_id, owner.id, chat_id=None
            )
            other_session.commit()
        raise RuntimeError("file store down")

    monkeypatch.setattr(page_tasks, "delete_chat_artifact", host_again_then_fail)
    _run()

    assert _warned_days_ago(db_session, page) is None
    monkeypatch.setattr(page_tasks, "delete_chat_artifact", delete_chat_artifact)
    _run()
    assert _page(db_session, page) is not None


def test_a_page_whose_chat_is_deleted_in_the_warning_week_is_left_alone(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> None:
    [page] = _pages_past_their_warning_week(db_session, owner, 1)
    chat_id = db_session.scalar(
        select(ChatArtifact.chat_session_id).where(ChatArtifact.id == page)
    )
    db_session.execute(
        update(ChatSession).where(ChatSession.id == chat_id).values(deleted=True)
    )
    db_session.commit()

    _run()

    assert _warned_days_ago(db_session, page) is None
    assert db_session.get(ChatArtifact, page) is not None
    assert _warnings(db_session, owner) == []


def test_the_warning_of_a_page_that_was_deleted_another_way_goes_on_the_next_run(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=83)
    _run()
    assert len(_warnings(db_session, owner)) == 1

    delete_chat_artifact(page)
    _run()

    assert _warnings(db_session, owner) == []


def test_a_page_whose_owner_could_not_be_told_is_not_deleted(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    untold = _hosted_page(db_session, owner, unused_days=85)
    told = _hosted_page(db_session, owner, unused_days=84)

    def notify(db_session: Session, artifact_id: UUID) -> bool:
        if artifact_id == untold:
            db_session.execute(text("select 1 / 0"))
        return notify_page_owner__no_commit(db_session, artifact_id)

    monkeypatch.setattr(page_tasks, "notify_page_owner__no_commit", notify)
    _run()

    # The failed statement does not undo the warning of the other page.
    [warning] = _warnings(db_session, owner)
    assert warning.additional_data is not None
    assert warning.additional_data["artifact_id"] == str(told)

    for page in (untold, told):
        _set_page_times(db_session, page, unused_days=91, warned_days_ago=8)
    _run()

    assert _page(db_session, told) is None
    assert _page(db_session, untold) is not None


def test_a_page_that_its_owner_opens_during_the_run_is_kept(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = _pages_past_their_warning_week(db_session, owner, 2)
    deletes: list[UUID] = []

    def delete_and_open_the_other(artifact_id: UUID) -> int:
        deletes.append(artifact_id)
        [other] = [page for page in pages if page != artifact_id]
        with get_session_with_current_tenant() as other_session:
            record_page_open__no_commit(other_session, other)
            other_session.commit()
        return delete_chat_artifact(artifact_id)

    monkeypatch.setattr(page_tasks, "delete_chat_artifact", delete_and_open_the_other)
    _run()

    [deleted] = deletes
    [kept] = [page for page in pages if page != deleted]
    assert _page(db_session, deleted) is None
    assert _warned_days_ago(db_session, kept) is None
    assert _warnings(db_session, owner) == []


def test_the_search_document_of_a_deleted_page_goes_when_a_later_page_fails(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pages_past_their_warning_week(db_session, owner, 2)
    claims: list[UUID] = []
    removed_from_index: list[UUID] = []

    def claim_then_database_down(
        db_session: Session, artifact_id: UUID, *, unused_since: datetime, now: datetime
    ) -> HostedPageTimes | None:
        claims.append(artifact_id)
        if len(claims) > 1:
            raise RuntimeError("database down")
        return claim_hosted_page_for_delete(
            db_session, artifact_id, unused_since=unused_since, now=now
        )

    monkeypatch.setattr(
        page_tasks, "claim_hosted_page_for_delete", claim_then_database_down
    )
    monkeypatch.setattr(
        page_tasks, "delete_chat_artifacts_from_index", removed_from_index.extend
    )
    with pytest.raises(RuntimeError, match="database down"):
        _run()

    assert _page(db_session, claims[0]) is None
    assert removed_from_index == claims[:1]


def test_an_open_is_recorded_at_most_once_an_hour(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=5)

    def opened_at() -> datetime | None:
        record_page_open__no_commit(db_session, page)
        db_session.commit()
        opened = _page(db_session, page)
        assert opened is not None
        return opened.last_opened_at

    first = opened_at()
    assert first is not None
    assert opened_at() == first

    db_session.execute(
        update(HostedPage)
        .where(HostedPage.artifact_id == page)
        .values(last_opened_at=first - timedelta(hours=2))
    )
    db_session.commit()
    later = opened_at()
    assert later is not None and later >= first
