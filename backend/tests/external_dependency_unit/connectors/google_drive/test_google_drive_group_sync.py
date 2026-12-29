from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session, object_session

from ee.onyx.background.celery.tasks.external_group_syncing.tasks import (
    connector_external_group_sync_generator_task,
)
from ee.onyx.db.external_perm import ExternalUserGroup
from onyx.access.utils import build_ext_group_name_for_onyx
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import AccessType, AccountType, ConnectorCredentialPairStatus
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    Credential,
    PublicExternalUserGroup,
    User,
    User__ExternalUserGroupId,
)
from onyx.db.permission_sync_attempt import try_create_external_group_sync_attempt
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import create_test_user


def _run_group_sync(cc_pair_id: int) -> None:
    """Dispatch an attempt as the beat would, then run the task in-process."""
    with get_session_with_current_tenant() as db_session:
        attempt_id = try_create_external_group_sync_attempt(
            cc_pair_id, f"task-{uuid4().hex[:8]}", db_session
        )
    assert attempt_id is not None
    connector_external_group_sync_generator_task.apply(
        args=(cc_pair_id,),
        kwargs={
            "tenant_id": POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            "attempt_id": attempt_id,
        },
    ).get()


def _create_ext_perm_user(db_session: Session, name: str) -> User:
    """Create an external-permission user for group sync tests."""
    return create_test_user(
        db_session,
        name,
        account_type=AccountType.EXT_PERM_USER,
    )


def _create_test_connector_credential_pair(
    db_session: Session, source: DocumentSource = DocumentSource.GOOGLE_DRIVE
) -> ConnectorCredentialPair:
    """Helper to create a test connector credential pair"""
    # For Google Drive, we need to include required config parameters
    connector_config = {}
    if source == DocumentSource.GOOGLE_DRIVE:
        connector_config = {
            "include_shared_drives": True,
        }

    connector = Connector(
        name="Test Connector",
        source=source,
        input_type=InputType.POLL,
        connector_specific_config=connector_config,
        refresh_freq=None,
        prune_freq=None,
        indexing_start=None,
    )
    db_session.add(connector)
    db_session.flush()

    credential = Credential(
        source=source,
        credential_json={},
        user_id=None,
    )
    db_session.add(credential)
    db_session.flush()
    db_session.expire(credential)

    cc_pair = ConnectorCredentialPair(
        connector_id=connector.id,
        credential_id=credential.id,
        name="Test CC Pair",
        status=ConnectorCredentialPairStatus.ACTIVE,
        access_type=AccessType.SYNC,
        auto_sync_options=None,
    )
    db_session.add(cc_pair)
    db_session.commit()
    db_session.refresh(cc_pair)
    return cc_pair


def _get_user_external_groups(
    db_session: Session, cc_pair_id: int
) -> list[User__ExternalUserGroupId]:
    # The task writes in its own session; read the rows it committed.
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(User__ExternalUserGroupId).where(
                User__ExternalUserGroupId.cc_pair_id == cc_pair_id
            )
        ).all()
    )


def _get_public_external_groups(
    db_session: Session, cc_pair_id: int
) -> list[PublicExternalUserGroup]:
    # The task writes in its own session; read the rows it committed.
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(PublicExternalUserGroup).where(
                PublicExternalUserGroup.cc_pair_id == cc_pair_id
            )
        ).all()
    )


class TestPerformExternalGroupSync:
    def test_initial_group_sync(self, db_session: Session) -> None:
        """Test syncing external groups for the first time (initial sync)"""
        user1 = _create_ext_perm_user(db_session, "user1")
        user2 = _create_ext_perm_user(db_session, "user2")
        user3 = _create_ext_perm_user(db_session, "user3")
        cc_pair = _create_test_connector_credential_pair(db_session)

        mock_groups = [
            ExternalUserGroup(id="group1", user_emails=[user1.email, user2.email]),
            ExternalUserGroup(id="group2", user_emails=[user2.email, user3.email]),
            ExternalUserGroup(
                id="public_group", user_emails=[user1.email], gives_anyone_access=True
            ),
        ]

        def mock_group_sync_func(
            tenant_id: str,  # noqa: ARG001
            cc_pair: ConnectorCredentialPair,  # noqa: ARG001
        ) -> Generator[ExternalUserGroup, None, None]:
            for group in mock_groups:
                yield group

        assert len(_get_user_external_groups(db_session, cc_pair.id)) == 0
        assert len(_get_public_external_groups(db_session, cc_pair.id)) == 0

        with patch(
            "ee.onyx.background.celery.tasks.external_group_syncing.tasks.get_source_perm_sync_config"
        ) as mock_config:
            mock_group_config = Mock()
            mock_group_config.group_sync_func = mock_group_sync_func

            mock_sync_config = Mock()
            mock_sync_config.group_sync_config = mock_group_config

            mock_config.return_value = mock_sync_config

            _run_group_sync(cc_pair.id)

            user_groups = _get_user_external_groups(db_session, cc_pair.id)
            assert len(user_groups) == 5

            expected_group1_id = build_ext_group_name_for_onyx(
                "group1", DocumentSource.GOOGLE_DRIVE
            )
            expected_group2_id = build_ext_group_name_for_onyx(
                "group2", DocumentSource.GOOGLE_DRIVE
            )
            expected_public_group_id = build_ext_group_name_for_onyx(
                "public_group", DocumentSource.GOOGLE_DRIVE
            )

            group_ids = {ug.external_user_group_id for ug in user_groups}
            assert expected_group1_id in group_ids
            assert expected_group2_id in group_ids
            assert expected_public_group_id in group_ids

            public_groups = _get_public_external_groups(db_session, cc_pair.id)
            assert len(public_groups) == 1
            assert public_groups[0].external_user_group_id == expected_public_group_id
            assert public_groups[0].last_seen_attempt_id is not None

            for ug in user_groups:
                assert ug.last_seen_attempt_id is not None

    def test_update_existing_groups(self, db_session: Session) -> None:
        """Test updating existing groups (adding/removing users)"""
        user1 = _create_ext_perm_user(db_session, "user1")
        user2 = _create_ext_perm_user(db_session, "user2")
        user3 = _create_ext_perm_user(db_session, "user3")
        cc_pair = _create_test_connector_credential_pair(db_session)

        def initial_group_sync_func(
            tenant_id: str,  # noqa: ARG001
            cc_pair: ConnectorCredentialPair,  # noqa: ARG001
        ) -> Generator[ExternalUserGroup, None, None]:
            yield ExternalUserGroup(id="group1", user_emails=[user1.email, user2.email])
            yield ExternalUserGroup(id="group2", user_emails=[user2.email])

        assert len(_get_user_external_groups(db_session, cc_pair.id)) == 0

        with patch(
            "ee.onyx.background.celery.tasks.external_group_syncing.tasks.get_source_perm_sync_config"
        ) as mock_config:
            mock_group_config = Mock()
            mock_group_config.group_sync_func = initial_group_sync_func

            mock_sync_config = Mock()
            mock_sync_config.group_sync_config = mock_group_config

            mock_config.return_value = mock_sync_config

            _run_group_sync(cc_pair.id)

            initial_user_groups = _get_user_external_groups(db_session, cc_pair.id)
            assert len(initial_user_groups) == 3

            def updated_group_sync_func(
                tenant_id: str,  # noqa: ARG001
                cc_pair: ConnectorCredentialPair,  # noqa: ARG001
            ) -> Generator[ExternalUserGroup, None, None]:
                yield ExternalUserGroup(
                    id="group1", user_emails=[user1.email, user3.email]
                )
                yield ExternalUserGroup(
                    id="group2", user_emails=[user1.email, user2.email, user3.email]
                )

            mock_group_config.group_sync_func = updated_group_sync_func

            _run_group_sync(cc_pair.id)

            updated_user_groups = _get_user_external_groups(db_session, cc_pair.id)
            assert len(updated_user_groups) == 5

            expected_group1_id = build_ext_group_name_for_onyx(
                "group1", DocumentSource.GOOGLE_DRIVE
            )
            expected_group2_id = build_ext_group_name_for_onyx(
                "group2", DocumentSource.GOOGLE_DRIVE
            )

            group1_users = {
                ug.user_id
                for ug in updated_user_groups
                if ug.external_user_group_id == expected_group1_id
            }
            group2_users = {
                ug.user_id
                for ug in updated_user_groups
                if ug.external_user_group_id == expected_group2_id
            }

            assert user1.id in group1_users and user3.id in group1_users
            assert user2.id not in group1_users
            assert (
                user1.id in group2_users
                and user2.id in group2_users
                and user3.id in group2_users
            )

            # Every remaining row was confirmed by the latest sync.
            assert len({ug.last_seen_attempt_id for ug in updated_user_groups}) == 1

    def test_remove_groups(self, db_session: Session) -> None:
        """Test removing groups (groups that no longer exist in external system)"""
        user1 = _create_ext_perm_user(db_session, "user1")
        user2 = _create_ext_perm_user(db_session, "user2")
        cc_pair = _create_test_connector_credential_pair(db_session)

        def initial_group_sync_func(
            tenant_id: str,  # noqa: ARG001
            cc_pair: ConnectorCredentialPair,  # noqa: ARG001
        ) -> Generator[ExternalUserGroup, None, None]:
            yield ExternalUserGroup(id="group1", user_emails=[user1.email, user2.email])
            yield ExternalUserGroup(id="group2", user_emails=[user1.email])
            yield ExternalUserGroup(
                id="public_group", user_emails=[user1.email], gives_anyone_access=True
            )

        assert len(_get_user_external_groups(db_session, cc_pair.id)) == 0
        assert len(_get_public_external_groups(db_session, cc_pair.id)) == 0

        with patch(
            "ee.onyx.background.celery.tasks.external_group_syncing.tasks.get_source_perm_sync_config"
        ) as mock_config:
            mock_group_config = Mock()
            mock_group_config.group_sync_func = initial_group_sync_func

            mock_sync_config = Mock()
            mock_sync_config.group_sync_config = mock_group_config

            mock_config.return_value = mock_sync_config

            _run_group_sync(cc_pair.id)

            initial_user_groups = _get_user_external_groups(db_session, cc_pair.id)
            initial_public_groups = _get_public_external_groups(db_session, cc_pair.id)
            assert len(initial_user_groups) == 4
            assert len(initial_public_groups) == 1

            # Updated sync with only one group remaining
            def updated_group_sync_func(
                tenant_id: str,  # noqa: ARG001
                cc_pair: ConnectorCredentialPair,  # noqa: ARG001
            ) -> Generator[ExternalUserGroup, None, None]:
                # Only group1 remains, group2 and public_group are removed
                yield ExternalUserGroup(
                    id="group1", user_emails=[user1.email, user2.email]
                )

            mock_group_config.group_sync_func = updated_group_sync_func

            _run_group_sync(cc_pair.id)

            updated_user_groups = _get_user_external_groups(db_session, cc_pair.id)
            updated_public_groups = _get_public_external_groups(db_session, cc_pair.id)

            assert len(updated_user_groups) == 2
            assert len(updated_public_groups) == 0

            # Verify only group1 exists
            expected_group1_id = build_ext_group_name_for_onyx(
                "group1", DocumentSource.GOOGLE_DRIVE
            )
            group_ids = {ug.external_user_group_id for ug in updated_user_groups}
            assert group_ids == {expected_group1_id}

    def test_empty_group_sync(self, db_session: Session) -> None:
        """Test syncing when no groups are returned (all groups removed)"""
        user1 = _create_ext_perm_user(db_session, "user1")
        cc_pair = _create_test_connector_credential_pair(db_session)

        def initial_group_sync_func(
            tenant_id: str,  # noqa: ARG001
            cc_pair: ConnectorCredentialPair,  # noqa: ARG001
        ) -> Generator[ExternalUserGroup, None, None]:
            yield ExternalUserGroup(id="group1", user_emails=[user1.email])

        with patch(
            "ee.onyx.background.celery.tasks.external_group_syncing.tasks.get_source_perm_sync_config"
        ) as mock_config:
            mock_group_config = Mock()
            mock_group_config.group_sync_func = initial_group_sync_func

            mock_sync_config = Mock()
            mock_sync_config.group_sync_config = mock_group_config

            mock_config.return_value = mock_sync_config

            _run_group_sync(cc_pair.id)

            initial_user_groups = _get_user_external_groups(db_session, cc_pair.id)
            assert len(initial_user_groups) == 1

            def empty_group_sync_func(
                tenant_id: str,  # noqa: ARG001
                cc_pair: ConnectorCredentialPair,  # noqa: ARG001
            ) -> Generator[ExternalUserGroup, None, None]:
                return
                yield

            mock_group_config.group_sync_func = empty_group_sync_func

            _run_group_sync(cc_pair.id)

            updated_user_groups = _get_user_external_groups(db_session, cc_pair.id)
            updated_public_groups = _get_public_external_groups(db_session, cc_pair.id)

            assert len(updated_user_groups) == 0
            assert len(updated_public_groups) == 0

    def test_batch_processing(self, db_session: Session) -> None:
        """Test that large numbers of groups are processed in batches"""
        users = [_create_ext_perm_user(db_session, f"user{i}") for i in range(150)]

        cc_pair = _create_test_connector_credential_pair(db_session)

        def large_group_sync_func(
            tenant_id: str,  # noqa: ARG001
            cc_pair: ConnectorCredentialPair,  # noqa: ARG001
        ) -> Generator[ExternalUserGroup, None, None]:
            yield ExternalUserGroup(
                id="large_group", user_emails=[user.email for user in users]
            )

        with patch(
            "ee.onyx.background.celery.tasks.external_group_syncing.tasks.get_source_perm_sync_config"
        ) as mock_config:
            mock_group_config = Mock()
            mock_group_config.group_sync_func = large_group_sync_func

            mock_sync_config = Mock()
            mock_sync_config.group_sync_config = mock_group_config

            mock_config.return_value = mock_sync_config

            _run_group_sync(cc_pair.id)

            user_groups = _get_user_external_groups(db_session, cc_pair.id)
            assert len(user_groups) == 150
            for ug in user_groups:
                assert ug.last_seen_attempt_id is not None

    def test_mixed_regular_and_public_groups(self, db_session: Session) -> None:
        """Test syncing a mix of regular and public groups"""
        user1 = _create_ext_perm_user(db_session, "user1")
        user2 = _create_ext_perm_user(db_session, "user2")
        cc_pair = _create_test_connector_credential_pair(db_session)

        def mixed_group_sync_func(
            tenant_id: str,  # noqa: ARG001
            cc_pair: ConnectorCredentialPair,  # noqa: ARG001
        ) -> Generator[ExternalUserGroup, None, None]:
            yield ExternalUserGroup(
                id="regular_group", user_emails=[user1.email, user2.email]
            )
            yield ExternalUserGroup(
                id="public_group1", user_emails=[user1.email], gives_anyone_access=True
            )
            yield ExternalUserGroup(
                id="public_group2",
                user_emails=[],
                gives_anyone_access=True,
            )

        with patch(
            "ee.onyx.background.celery.tasks.external_group_syncing.tasks.get_source_perm_sync_config"
        ) as mock_config:
            mock_group_config = Mock()
            mock_group_config.group_sync_func = mixed_group_sync_func

            mock_sync_config = Mock()
            mock_sync_config.group_sync_config = mock_group_config

            mock_config.return_value = mock_sync_config

            _run_group_sync(cc_pair.id)

            user_groups = _get_user_external_groups(db_session, cc_pair.id)
            expected_regular_group_id = build_ext_group_name_for_onyx(
                "regular_group", DocumentSource.GOOGLE_DRIVE
            )
            expected_public_group1_id = build_ext_group_name_for_onyx(
                "public_group1", DocumentSource.GOOGLE_DRIVE
            )

            assert len(user_groups) == 3

            regular_group_users = [
                ug
                for ug in user_groups
                if ug.external_user_group_id == expected_regular_group_id
            ]
            public_group1_users = [
                ug
                for ug in user_groups
                if ug.external_user_group_id == expected_public_group1_id
            ]

            assert len(regular_group_users) == 2
            assert len(public_group1_users) == 1

            public_groups = _get_public_external_groups(db_session, cc_pair.id)
            assert len(public_groups) == 2

            public_group_ids = {pg.external_user_group_id for pg in public_groups}
            expected_public_group2_id = build_ext_group_name_for_onyx(
                "public_group2", DocumentSource.GOOGLE_DRIVE
            )
            assert expected_public_group1_id in public_group_ids
            assert expected_public_group2_id in public_group_ids


def _patch_group_sync_func(
    group_sync_func: Callable[
        [str, ConnectorCredentialPair], Generator[ExternalUserGroup, None, None]
    ],
) -> Any:
    sync_config = Mock()
    sync_config.group_sync_config.group_sync_func = group_sync_func
    return patch(
        "ee.onyx.background.celery.tasks.external_group_syncing.tasks.get_source_perm_sync_config",
        return_value=sync_config,
    )


def _memberships(db_session: Session, cc_pair_id: int) -> set[tuple[UUID, str]]:
    return {
        (ug.user_id, ug.external_user_group_id)
        for ug in _get_user_external_groups(db_session, cc_pair_id)
    }


@pytest.mark.parametrize(
    "groups_before_failure",
    [0, 1],
    ids=["fails_before_first_group", "fails_after_first_group"],
)
def test_failed_sync_removes_no_access(
    db_session: Session, groups_before_failure: int
) -> None:
    """A failed sync deletes nothing, and the next sync starts with every
    membership still in place. Only a successful sync deletes the memberships
    that it did not confirm."""
    user1 = _create_ext_perm_user(db_session, "user1")
    user2 = _create_ext_perm_user(db_session, "user2")
    cc_pair = _create_test_connector_credential_pair(db_session)
    groups = [
        ExternalUserGroup(id="group1", user_emails=[user1.email]),
        ExternalUserGroup(id="group2", user_emails=[user2.email]),
    ]

    def full_sync(
        tenant_id: str,  # noqa: ARG001
        cc_pair: ConnectorCredentialPair,  # noqa: ARG001
    ) -> Generator[ExternalUserGroup, None, None]:
        yield from groups

    with _patch_group_sync_func(full_sync):
        _run_group_sync(cc_pair.id)
    before = _memberships(db_session, cc_pair.id)
    assert len(before) == 2

    def failing_sync(
        tenant_id: str,  # noqa: ARG001
        cc_pair: ConnectorCredentialPair,  # noqa: ARG001
    ) -> Generator[ExternalUserGroup, None, None]:
        yield from groups[:groups_before_failure]
        raise RuntimeError("source unavailable")

    with _patch_group_sync_func(failing_sync), pytest.raises(RuntimeError):
        _run_group_sync(cc_pair.id)
    assert _memberships(db_session, cc_pair.id) == before

    seen_at_start: list[set[tuple[UUID, str]]] = []

    def group1_only_sync(
        tenant_id: str,  # noqa: ARG001
        cc_pair: ConnectorCredentialPair,
    ) -> Generator[ExternalUserGroup, None, None]:
        with get_session_with_current_tenant() as session:
            seen_at_start.append(_memberships(session, cc_pair.id))
        yield groups[0]

    with _patch_group_sync_func(group1_only_sync):
        _run_group_sync(cc_pair.id)

    assert seen_at_start == [before]
    group1_id = build_ext_group_name_for_onyx("group1", DocumentSource.GOOGLE_DRIVE)
    assert _memberships(db_session, cc_pair.id) == {(user1.id, group1_id)}


def test_rows_from_before_the_migration_follow_the_next_sync(
    db_session: Session,
) -> None:
    """A row with no last_seen_attempt_id stays only if the sync confirms it."""
    user1 = _create_ext_perm_user(db_session, "user1")
    user2 = _create_ext_perm_user(db_session, "user2")
    cc_pair = _create_test_connector_credential_pair(db_session)
    group1_id = build_ext_group_name_for_onyx("group1", DocumentSource.GOOGLE_DRIVE)
    group2_id = build_ext_group_name_for_onyx("group2", DocumentSource.GOOGLE_DRIVE)
    db_session.add_all(
        [
            User__ExternalUserGroupId(
                user_id=user1.id,
                external_user_group_id=group1_id,
                cc_pair_id=cc_pair.id,
            ),
            User__ExternalUserGroupId(
                user_id=user2.id,
                external_user_group_id=group2_id,
                cc_pair_id=cc_pair.id,
            ),
            PublicExternalUserGroup(
                external_user_group_id=group2_id, cc_pair_id=cc_pair.id
            ),
        ]
    )
    db_session.commit()

    def group1_sync(
        tenant_id: str,  # noqa: ARG001
        cc_pair: ConnectorCredentialPair,  # noqa: ARG001
    ) -> Generator[ExternalUserGroup, None, None]:
        yield ExternalUserGroup(id="group1", user_emails=[user1.email])

    with _patch_group_sync_func(group1_sync):
        _run_group_sync(cc_pair.id)

    rows = _get_user_external_groups(db_session, cc_pair.id)
    assert [(ug.user_id, ug.external_user_group_id) for ug in rows] == [
        (user1.id, group1_id)
    ]
    assert rows[0].last_seen_attempt_id is not None
    assert _get_public_external_groups(db_session, cc_pair.id) == []


def test_cleanup_deletes_in_batches_and_never_touches_the_whole_cc_pair(
    db_session: Session,
) -> None:
    """No statement of a sync updates the membership rows of the whole
    cc-pair, and the delete runs in bounded batches until every unconfirmed
    row is gone. A single statement over a large cc-pair ran past a 60s
    statement_timeout on the database role."""
    users = [_create_ext_perm_user(db_session, f"user{i}") for i in range(5)]
    kept = users[0]
    cc_pair = _create_test_connector_credential_pair(db_session)

    def all_groups_sync(
        tenant_id: str,  # noqa: ARG001
        cc_pair: ConnectorCredentialPair,  # noqa: ARG001
    ) -> Generator[ExternalUserGroup, None, None]:
        for i, user in enumerate(users):
            yield ExternalUserGroup(id=f"group{i}", user_emails=[user.email])

    with _patch_group_sync_func(all_groups_sync):
        _run_group_sync(cc_pair.id)
    assert len(_memberships(db_session, cc_pair.id)) == 5

    def one_group_sync(
        tenant_id: str,  # noqa: ARG001
        cc_pair: ConnectorCredentialPair,  # noqa: ARG001
    ) -> Generator[ExternalUserGroup, None, None]:
        yield ExternalUserGroup(id="group0", user_emails=[kept.email])

    statements: list[str] = []

    def record(
        conn: Any,  # noqa: ARG001
        cursor: Any,  # noqa: ARG001
        statement: str,
        *args: Any,  # noqa: ARG001
    ) -> None:
        statements.append(" ".join(statement.split()))

    event.listen(Engine, "before_cursor_execute", record)
    try:
        with (
            _patch_group_sync_func(one_group_sync),
            patch("ee.onyx.db.external_perm._DELETE_BATCH_SIZE", 2),
        ):
            _run_group_sync(cc_pair.id)
    finally:
        event.remove(Engine, "before_cursor_execute", record)

    group0_id = build_ext_group_name_for_onyx("group0", DocumentSource.GOOGLE_DRIVE)
    assert _memberships(db_session, cc_pair.id) == {(kept.id, group0_id)}

    table = "user__external_user_group_id"
    assert not [s for s in statements if s.startswith(f"UPDATE {table}")]
    batches = [s for s in statements if s.startswith(f"SELECT ctid FROM {table}")]
    # One that finds no row without an attempt. Then 4 rows in batches of 2:
    # two full batches, and one that finds nothing.
    assert len(batches) == 4
    assert all("LIMIT" in s for s in batches)
    # Without the row locks, newer Postgres versions (15.20, not 15.2) skip a row
    # that another transaction rewrites before the delete.
    assert all(s.endswith("FOR UPDATE") for s in batches)
    deletes = [s for s in statements if s.startswith(f"DELETE FROM {table}")]
    assert len(deletes) == 2
    assert all("WHERE ctid = ANY" in s for s in deletes)


def test_source_crawl_starts_outside_a_transaction(db_session: Session) -> None:
    """The source crawl can take hours. A session left in a transaction during
    it is idle in transaction and is killed by
    idle_in_transaction_session_timeout."""
    user = _create_ext_perm_user(db_session, "user1")
    cc_pair = _create_test_connector_credential_pair(db_session)
    in_transaction_at_start: list[bool] = []

    def sync(
        tenant_id: str,  # noqa: ARG001
        cc_pair: ConnectorCredentialPair,
    ) -> Generator[ExternalUserGroup, None, None]:
        task_session = object_session(cc_pair)
        assert task_session is not None
        in_transaction_at_start.append(task_session.in_transaction())
        yield ExternalUserGroup(id="group1", user_emails=[user.email])

    with _patch_group_sync_func(sync):
        _run_group_sync(cc_pair.id)

    assert in_transaction_at_start == [False]
