from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.hosted_pages import tasks as page_tasks
from onyx.background.celery.tasks.hosted_pages.tasks import (
    check_for_unused_hosted_pages,
)
from onyx.configs.constants import DEFAULT_PERSONA_ID, NotificationType
from onyx.db.chat import get_chat_artifact_file, save_chat_artifact
from onyx.db.hosted_page import (
    host_own_chat_artifact__no_commit,
    is_hosted_page,
    record_page_open__no_commit,
)
from onyx.db.models import ChatSession, HostedPage, Notification, User
from onyx.tools.tool_implementations.sandbox.models import ArtifactAtPath
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser

_RETENTION = timedelta(days=90)


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("hosted_page_retention_owner")


@pytest.fixture(autouse=True)
def retention(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_tasks, "load_hosted_page_retention", lambda: _RETENTION)


def _hosted_page(
    db_session: Session,
    owner: User,
    *,
    unused_days: int,
    warned_days_ago: int | None = None,
) -> UUID:
    """A hosted page of the owner that nobody opened for `unused_days`."""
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
    now = datetime.now(timezone.utc)
    db_session.execute(
        update(HostedPage)
        .where(HostedPage.artifact_id == artifact_id)
        .values(
            created_at=now - timedelta(days=unused_days),
            expiry_warned_at=None
            if warned_days_ago is None
            else now - timedelta(days=warned_days_ago),
        )
    )
    db_session.commit()
    return artifact_id


def _run() -> None:
    check_for_unused_hosted_pages.run(tenant_id=get_current_tenant_id())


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


def _warned_at(db_session: Session, artifact_id: UUID) -> datetime | None:
    db_session.expire_all()
    return db_session.scalar(
        select(HostedPage.expiry_warned_at).where(HostedPage.artifact_id == artifact_id)
    )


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
    assert warning.additional_data is not None
    assert warning.additional_data["link"] == f"/pages/{unused}"
    assert _warned_at(db_session, unused) is not None
    assert _warned_at(db_session, fresh) is None

    # A second run in the same week warns nobody again and deletes nothing.
    _run()
    assert len(_warnings(db_session, owner)) == 1
    assert is_hosted_page(db_session, unused)

    now = datetime.now(timezone.utc)
    db_session.execute(
        update(HostedPage)
        .where(HostedPage.artifact_id == unused)
        .values(
            created_at=now - timedelta(days=91),
            expiry_warned_at=now - timedelta(days=8),
        )
    )
    db_session.commit()
    _run()

    db_session.expire_all()
    assert not is_hosted_page(db_session, unused)
    assert get_chat_artifact_file(db_session, unused, None) is None
    assert is_hosted_page(db_session, fresh)
    assert get_chat_artifact_file(db_session, fresh, None) is not None


def test_a_page_that_its_owner_opens_after_the_warning_is_kept(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=83)
    _run()
    assert len(_warnings(db_session, owner)) == 1
    db_session.execute(
        update(HostedPage)
        .where(HostedPage.artifact_id == page)
        .values(
            created_at=datetime.now(timezone.utc) - timedelta(days=91),
            expiry_warned_at=datetime.now(timezone.utc) - timedelta(days=8),
        )
    )
    db_session.commit()

    record_page_open__no_commit(db_session, page)
    db_session.commit()
    _run()

    assert is_hosted_page(db_session, page)
    assert _warned_at(db_session, page) is None
    assert _warnings(db_session, owner) == []


def test_a_page_past_a_shortened_period_is_warned_before_it_is_deleted(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=60)
    monkeypatch.setattr(
        page_tasks, "load_hosted_page_retention", lambda: timedelta(days=30)
    )

    _run()

    assert is_hosted_page(db_session, page)
    assert len(_warnings(db_session, owner)) == 1


def test_no_page_is_touched_while_the_retention_is_not_known(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=400, warned_days_ago=30)
    monkeypatch.setattr(page_tasks, "load_hosted_page_retention", lambda: None)

    _run()

    assert is_hosted_page(db_session, page)
    assert _warnings(db_session, owner) == []


def test_an_open_is_recorded_once_a_day(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    owner: User,
) -> None:
    page = _hosted_page(db_session, owner, unused_days=5)

    def opened_at() -> datetime | None:
        record_page_open__no_commit(db_session, page)
        db_session.commit()
        db_session.expire_all()
        return db_session.scalar(
            select(HostedPage.last_opened_at).where(HostedPage.artifact_id == page)
        )

    first = opened_at()
    assert first is not None
    assert opened_at() == first

    db_session.execute(
        update(HostedPage)
        .where(HostedPage.artifact_id == page)
        .values(last_opened_at=first - timedelta(days=2))
    )
    db_session.commit()
    later = opened_at()
    assert later is not None and later >= first
