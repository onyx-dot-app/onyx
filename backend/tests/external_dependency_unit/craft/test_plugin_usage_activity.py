import datetime
from collections.abc import Iterator
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import MarketplaceKind, PluginReviewStatus
from onyx.db.models import Marketplace, Plugin, PluginReviewRequest, PluginUsage, User
from onyx.db.plugin import (
    PLUGIN_USAGE_DAYS,
    list_plugin_activity,
    plugin_user_counts,
    record_plugin_uses__no_commit,
)
from onyx.db.users import delete_user_from_db__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.skill.api import (
    list_plugin_activity_events,
    list_plugin_usage,
)
from onyx.skills.chat import _RecordedUses, record_plugin_uses
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.craft.db_helpers import make_skill, make_user


@pytest.fixture(scope="module")
def created_user_ids() -> Iterator[list[UUID]]:
    """Users the module made. They go after the last test, once the skill
    table restore has removed their plugins."""
    ids: list[UUID] = []
    yield ids
    with get_session_with_tenant(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    ) as session:
        for user_id in ids:
            user = session.get(User, user_id)
            if user is not None:
                delete_user_from_db__no_commit(user, session)
        session.commit()


@pytest.fixture
def users(db_session: Session, created_user_ids: list[UUID]) -> tuple[User, User]:
    made = (
        make_user(db_session, standard_account=True),
        make_user(db_session, standard_account=True),
    )
    db_session.commit()
    created_user_ids.extend(user.id for user in made)
    return made


TENANT = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE


def _today() -> datetime.date:
    return datetime.datetime.now(datetime.timezone.utc).date()


def _usage_days(plugin_id: UUID, db_session: Session) -> list[datetime.date]:
    return list(
        db_session.scalars(
            select(PluginUsage.used_on)
            .where(PluginUsage.plugin_id == plugin_id)
            .order_by(PluginUsage.used_on)
        )
    )


def test_a_plugin_counts_each_user_once_in_the_last_thirty_days(
    db_session: Session, users: tuple[User, User]
) -> None:
    first, second = users
    used = make_skill(db_session, author_user_id=first.id)
    stale = make_skill(db_session, author_user_id=first.id)
    unused = make_skill(db_session, author_user_id=first.id)
    db_session.commit()

    for _ in range(2):
        record_plugin_uses__no_commit(
            [used.id, used.id], first.id, db_session, used_on=_today()
        )
    record_plugin_uses__no_commit([used.id], second.id, db_session, used_on=_today())
    edge = _today() - datetime.timedelta(days=PLUGIN_USAGE_DAYS - 1)
    db_session.add_all(
        [
            # The first day of the period counts, and the day before it does not.
            PluginUsage(plugin_id=used.id, user_id=first.id, used_on=edge),
            PluginUsage(
                plugin_id=stale.id,
                user_id=first.id,
                used_on=edge - datetime.timedelta(days=1),
            ),
        ]
    )
    db_session.commit()

    assert _usage_days(used.id, db_session) == [edge, _today(), _today()]
    counts = plugin_user_counts(first, db_session)
    assert counts[used.id] == 2
    assert stale.id not in counts
    assert unused.id not in counts


def test_a_manager_gets_no_count_for_a_plugin_of_another_users_personal_marketplace(
    db_session: Session, users: tuple[User, User], created_user_ids: list[UUID]
) -> None:
    owner, _ = users
    manager = make_user(db_session, is_admin=True)
    created_user_ids.append(manager.id)
    personal = Marketplace(
        id=uuid4(),
        kind=MarketplaceKind.GITHUB,
        name=f"personal-{uuid4().hex[:8]}",
        repository=f"acme/personal-{uuid4().hex[:8]}",
        owner_user_id=owner.id,
    )
    db_session.add(personal)
    db_session.flush()
    private = make_skill(
        db_session, author_user_id=owner.id, marketplace_id=personal.id
    )
    shared = make_skill(db_session, author_user_id=owner.id, is_public=True)
    record_plugin_uses__no_commit(
        [private.id, shared.id], owner.id, db_session, used_on=_today()
    )
    db_session.commit()

    for_manager = plugin_user_counts(manager, db_session)
    assert private.id not in for_manager
    assert for_manager[shared.id] == 1
    assert private.id not in {
        row.plugin_id for row in list_plugin_usage(manager, db_session)
    }
    assert plugin_user_counts(owner, db_session)[private.id] == 1


@pytest.fixture
def no_recorded_uses() -> Iterator[None]:
    """A new record of the day's uses, and a usage thread that runs each
    write at once."""
    writer = Mock()
    writer.submit.side_effect = lambda write, *args: write(*args)
    with (
        patch("onyx.skills.chat._RECORDED_USES", _RecordedUses()),
        patch("onyx.skills.chat._USAGE_WRITER", writer),
    ):
        yield


def test_a_use_from_chat_commits_in_the_named_tenant_and_removes_old_uses(
    db_session: Session,
    users: tuple[User, User],
    no_recorded_uses: None,  # noqa: ARG001
) -> None:
    first, _ = users
    plugin = make_skill(db_session, author_user_id=first.id)
    edge = _today() - datetime.timedelta(days=PLUGIN_USAGE_DAYS - 1)
    db_session.add_all(
        [
            PluginUsage(plugin_id=plugin.id, user_id=first.id, used_on=edge),
            PluginUsage(
                plugin_id=plugin.id,
                user_id=first.id,
                used_on=edge - datetime.timedelta(days=1),
            ),
        ]
    )
    db_session.commit()

    # No tenant is in context here: the write goes to the tenant it is given.
    record_plugin_uses(TENANT, first.id, [plugin.id])
    record_plugin_uses(TENANT, first.id, [])

    db_session.rollback()
    assert _usage_days(plugin.id, db_session) == [edge, _today()]


def test_a_use_of_a_deleted_plugin_is_not_raised_and_the_rest_is_tried_again(
    db_session: Session,
    users: tuple[User, User],
    no_recorded_uses: None,  # noqa: ARG001
) -> None:
    first, _ = users
    plugin = make_skill(db_session, author_user_id=first.id)
    db_session.commit()

    record_plugin_uses(TENANT, first.id, [plugin.id, uuid4()])
    db_session.rollback()
    assert _usage_days(plugin.id, db_session) == []

    record_plugin_uses(TENANT, first.id, [plugin.id])
    db_session.rollback()
    assert _usage_days(plugin.id, db_session) == [_today()]


def test_the_uses_of_a_plugin_go_with_the_plugin(
    db_session: Session, users: tuple[User, User]
) -> None:
    first, _ = users
    plugin = make_skill(db_session, author_user_id=first.id)
    record_plugin_uses__no_commit([plugin.id], first.id, db_session, used_on=_today())
    db_session.commit()
    plugin_id = plugin.id

    db_session.execute(delete(Plugin).where(Plugin.id == plugin_id))
    db_session.commit()

    assert _usage_days(plugin_id, db_session) == []


def test_the_usage_route_lists_each_used_plugin(
    db_session: Session, users: tuple[User, User]
) -> None:
    first, _ = users
    plugin = make_skill(db_session, author_user_id=first.id)
    record_plugin_uses__no_commit([plugin.id], first.id, db_session, used_on=_today())
    db_session.commit()

    [row] = [
        row
        for row in list_plugin_usage(first, db_session)
        if row.plugin_id == plugin.id
    ]
    assert row.users == 1


def test_activity_lists_versions_requests_and_decisions_newest_first(
    db_session: Session, users: tuple[User, User]
) -> None:
    author, admin = users
    plugin = make_skill(db_session, author_user_id=author.id)
    db_session.commit()
    version_id = plugin.current_version_id
    start = datetime.datetime(2026, 11, 1, tzinfo=datetime.timezone.utc)

    def request(
        hours: int,
        status: PluginReviewStatus,
        decided_after: int | None,
        reason: str | None = None,
    ) -> PluginReviewRequest:
        return PluginReviewRequest(
            plugin_id=plugin.id,
            version_id=version_id,
            status=status,
            requested_by_user_id=author.id,
            requested_at=start + datetime.timedelta(hours=hours),
            decided_by_user_id=admin.id if decided_after is not None else None,
            decided_at=(
                start + datetime.timedelta(hours=decided_after)
                if decided_after is not None
                else None
            ),
            reason=reason,
        )

    db_session.add_all(
        [
            request(1, PluginReviewStatus.DENIED, 2, "Remove the key."),
            # A request that a newer one replaced has no decision to show.
            request(3, PluginReviewStatus.SUPERSEDED, 4),
            request(5, PluginReviewStatus.APPROVED, 6),
        ]
    )
    db_session.commit()

    events = [
        event
        for event in list_plugin_activity(plugin.id, db_session, with_deciders=True)
        if event.kind != "version_saved"
    ]

    assert [(event.kind, event.by_email, event.reason) for event in events] == [
        ("approved", admin.email, None),
        ("review_requested", author.email, None),
        ("review_requested", author.email, None),
        ("denied", admin.email, "Remove the key."),
        ("review_requested", author.email, None),
    ]
    assert {event.version_number for event in events} == {1}
    assert len({(event.kind, event.id) for event in events}) == len(events)
    saved = [
        event
        for event in list_plugin_activity(plugin.id, db_session, with_deciders=True)
        if event.kind == "version_saved"
    ]
    assert [(event.version_number, event.id) for event in saved] == [(1, version_id)]


def test_only_a_plugin_manager_sees_who_made_a_decision(
    db_session: Session, users: tuple[User, User], created_user_ids: list[UUID]
) -> None:
    author, _ = users
    admin = make_user(db_session, is_admin=True)
    created_user_ids.append(admin.id)
    plugin = make_skill(db_session, author_user_id=author.id)
    db_session.add(
        PluginReviewRequest(
            plugin_id=plugin.id,
            version_id=plugin.current_version_id,
            status=PluginReviewStatus.DENIED,
            requested_by_user_id=author.id,
            requested_at=datetime.datetime(2026, 11, 1, tzinfo=datetime.timezone.utc),
            decided_by_user_id=admin.id,
            decided_at=datetime.datetime(2026, 11, 2, tzinfo=datetime.timezone.utc),
            reason="Remove the key.",
        )
    )
    db_session.commit()

    def decision(viewer: User) -> tuple[str | None, str | None]:
        [denied] = [
            event
            for event in list_plugin_activity_events(plugin.id, viewer, db_session)
            if event.kind == "denied"
        ]
        return denied.by_email, denied.reason

    assert decision(author) == (None, "Remove the key.")
    assert decision(admin) == (admin.email, "Remove the key.")


def test_activity_is_for_a_user_who_can_edit_the_plugin(
    db_session: Session, users: tuple[User, User]
) -> None:
    author, other = users
    plugin = make_skill(db_session, author_user_id=author.id)
    db_session.commit()

    assert list_plugin_activity_events(plugin.id, author, db_session)
    with pytest.raises(OnyxError) as raised:
        list_plugin_activity_events(plugin.id, other, db_session)
    assert raised.value.error_code == OnyxErrorCode.NOT_FOUND
    assert db_session.get(Plugin, plugin.id) is not None
