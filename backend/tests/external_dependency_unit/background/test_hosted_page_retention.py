from collections.abc import Callable, Sequence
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
from onyx.db import chat as chat_db
from onyx.db import hosted_page as hosted_page_db
from onyx.db.chat import (
    delete_chat_artifact,
    get_chat_artifact_file,
    save_chat_artifact,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.hosted_page import (
    host_own_chat_artifact__no_commit,
    notify_page_owner__no_commit,
    record_page_open__no_commit,
    stop_hosting_chat_artifact__no_commit,
)
from onyx.db.models import (
    ChatArtifact,
    ChatArtifactVersion,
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
    assert warning.title == 'Your artifact "Report" will be deleted'
    assert warning.additional_data == {
        "artifact_id": str(unused),
        "link": f"/artifacts/{unused}",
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

    def file_store_down(file_ids: Sequence[str]) -> None:  # noqa: ARG001
        raise RuntimeError("file store down")

    with monkeypatch.context() as patched:
        patched.setattr(chat_db, "delete_chat_artifact_files", file_store_down)
        _run()
    assert _warned_days_ago(db_session, page) == 8
    assert len(_warnings(db_session, owner)) == 1
    assert get_chat_artifact_file(db_session, page, None) is not None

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


@pytest.mark.parametrize(
    "keep", [record_page_open__no_commit, stop_hosting_chat_artifact__no_commit]
)
def test_a_file_that_its_owner_keeps_after_the_run_listed_it_is_not_deleted(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
    keep: Callable[[Session, UUID], None],
) -> None:
    [page] = _pages_past_their_warning_week(db_session, owner, 1)

    def keep_then_delete(
        artifact_id: UUID, *, only_if: Callable[[Session], bool]
    ) -> int | None:
        with get_session_with_current_tenant() as other_session:
            keep(other_session, artifact_id)
            other_session.commit()
        return delete_chat_artifact(artifact_id, only_if=only_if)

    monkeypatch.setattr(page_tasks, "delete_chat_artifact", keep_then_delete)
    _run()

    assert get_chat_artifact_file(db_session, page, None) is not None
    assert _warnings(db_session, owner) == []


def test_the_search_document_of_a_deleted_page_goes_when_the_run_fails_after_it(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pages_past_their_warning_week(db_session, owner, 2)
    removed_from_index: list[UUID] = []

    def database_down(db_session: Session, artifact_id: UUID) -> None:  # noqa: ARG001
        raise RuntimeError("database down")

    monkeypatch.setattr(page_tasks, "withdraw_expiry_warning__no_commit", database_down)
    monkeypatch.setattr(
        page_tasks, "delete_chat_artifacts_from_index", removed_from_index.extend
    )
    with pytest.raises(RuntimeError, match="database down"):
        _run()

    [deleted] = removed_from_index
    assert _page(db_session, deleted) is None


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


def _publish_versions(db_session: Session, artifact_id: UUID, count: int) -> None:
    chat_id = db_session.scalar(
        select(ChatArtifact.chat_session_id).where(ChatArtifact.id == artifact_id)
    )
    assert chat_id is not None
    for number in range(count):
        save_chat_artifact(
            f"<h1>Report {number}</h1>".encode(),
            name="report.html",
            mime_type="text/html",
            target=ArtifactAtPath(chat_session_id=chat_id, path="/w/report.html"),
            title="Report",
            thumbnail=None,
            preview_pdf=None,
        )


def _versions(db_session: Session, artifact_id: UUID) -> list[int]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(ChatArtifactVersion.version)
            .where(ChatArtifactVersion.artifact_id == artifact_id)
            .order_by(ChatArtifactVersion.version)
        )
    )


def test_a_hosted_page_keeps_only_its_newest_versions(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hosted_page_db, "HOSTED_PAGE_KEPT_VERSIONS", 2)
    page = _hosted_page(db_session, owner, unused_days=1)
    ordinary_file = _hosted_page(db_session, owner, unused_days=1)
    stop_hosting_chat_artifact__no_commit(db_session, ordinary_file)
    db_session.commit()
    for artifact_id in (page, ordinary_file):
        _publish_versions(db_session, artifact_id, 3)

    _use_settings(monkeypatch, hosted_pages_enabled=False)
    _run()
    assert _versions(db_session, page) == [1, 2, 3, 4]

    _use_settings(monkeypatch)
    _run()

    assert _versions(db_session, page) == [3, 4]
    assert _versions(db_session, ordinary_file) == [1, 2, 3, 4]
    found = get_chat_artifact_file(db_session, page, None)
    assert found is not None and found[1].version == 4
    # A later publish does not use the number of a deleted version again.
    _publish_versions(db_session, page, 1)
    assert _versions(db_session, page) == [3, 4, 5]


def test_an_old_version_whose_delete_fails_goes_on_the_next_run(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hosted_page_db, "HOSTED_PAGE_KEPT_VERSIONS", 1)
    page = _hosted_page(db_session, owner, unused_days=1)
    _publish_versions(db_session, page, 1)

    def file_store_down(file_ids: Sequence[str]) -> None:  # noqa: ARG001
        raise RuntimeError("file store down")

    with monkeypatch.context() as patched:
        patched.setattr(page_tasks, "delete_chat_artifact_files", file_store_down)
        _run()
    assert _versions(db_session, page) == [1, 2]

    _run()
    assert _versions(db_session, page) == [2]
