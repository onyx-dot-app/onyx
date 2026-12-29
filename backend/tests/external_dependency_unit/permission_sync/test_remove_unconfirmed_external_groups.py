"""Group sync deletes the memberships that it did not confirm, without reading
the memberships that it did confirm: one cc-pair can hold millions of them."""

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete, event, select, text, update
from sqlalchemy.orm import Session

from ee.onyx.db import external_perm
from ee.onyx.db.external_perm import (
    ExternalUserGroup,
    remove_unconfirmed_external_groups,
    upsert_external_groups,
)
from onyx.configs.constants import DocumentSource
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ConnectorCredentialPair, User, User__ExternalUserGroupId
from tests.external_dependency_unit.conftest import wait_for_lock_waiter
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)
from tests.external_dependency_unit.permission_sync.conftest import (
    running_group_sync_attempt,
)

SOURCE = DocumentSource.ZENDESK
_CONFIRMED_ROWS = 200


@pytest.fixture
def cc_pair(
    db_session: Session,
    emails: list[str],  # noqa: ARG001 - deleted after the memberships
    tenant_context: None,  # noqa: ARG001
) -> Generator[ConnectorCredentialPair, None, None]:
    pair = make_cc_pair(db_session, source=SOURCE)
    try:
        yield pair
    finally:
        db_session.rollback()
        db_session.execute(
            delete(User__ExternalUserGroupId).where(
                User__ExternalUserGroupId.cc_pair_id == pair.id
            )
        )
        cleanup_cc_pair(db_session, pair)


@pytest.fixture
def emails(db_session: Session) -> Generator[list[str], None, None]:
    suffix = uuid4().hex
    created = [f"member-{i}-{suffix}@example.com" for i in range(4)]
    yield created
    db_session.rollback()
    # The cc_pair fixture has already deleted the memberships.
    db_session.execute(delete(User).where(User.__table__.c.email.in_(created)))
    db_session.commit()


def _member_emails(db_session: Session, cc_pair_id: int) -> list[str]:
    """One email per membership row of the cc-pair."""
    user = User.__table__
    return list(
        db_session.scalars(
            select(user.c.email)
            .join(
                User__ExternalUserGroupId,
                User__ExternalUserGroupId.user_id == user.c.id,
            )
            .where(User__ExternalUserGroupId.cc_pair_id == cc_pair_id)
        )
    )


@pytest.mark.parametrize("before_attempts_were_recorded", [False, True])
def test_deletes_only_this_pairs_unconfirmed_memberships(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    emails: list[str],
    before_attempts_were_recorded: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Three removed members need a full batch and then a partial one.
    monkeypatch.setattr(external_perm, "_DELETE_BATCH_SIZE", 2)
    other_pair = make_cc_pair(db_session, source=SOURCE)
    try:
        group = ExternalUserGroup(id="group", user_emails=emails)
        for pair in (cc_pair, other_pair):
            with running_group_sync_attempt(db_session, pair.id) as attempt_id:
                upsert_external_groups(db_session, pair.id, [group], SOURCE, attempt_id)
        if before_attempts_were_recorded:
            db_session.execute(
                update(User__ExternalUserGroupId)
                .where(User__ExternalUserGroupId.cc_pair_id == cc_pair.id)
                .values(last_seen_attempt_id=None)
            )
            db_session.commit()

        smaller_group = ExternalUserGroup(id="group", user_emails=emails[:1])
        with running_group_sync_attempt(db_session, cc_pair.id) as attempt_id:
            upsert_external_groups(
                db_session, cc_pair.id, [smaller_group], SOURCE, attempt_id
            )
            remove_unconfirmed_external_groups(db_session, cc_pair.id, attempt_id)

        assert _member_emails(db_session, cc_pair.id) == emails[:1]
        assert set(_member_emails(db_session, other_pair.id)) == set(emails)
    finally:
        db_session.rollback()
        db_session.execute(
            delete(User__ExternalUserGroupId).where(
                User__ExternalUserGroupId.cc_pair_id == other_pair.id
            )
        )
        cleanup_cc_pair(db_session, other_pair)


def _rows_read(plan: dict[str, Any]) -> int:
    """Rows that the plan's table scans read, returned or not."""
    rows = 0
    if "Relation Name" in plan and plan["Node Type"] != "ModifyTable":
        rows = plan["Actual Loops"] * (
            plan["Actual Rows"]
            + plan.get("Rows Removed by Filter", 0)
            + plan.get("Rows Removed by Index Recheck", 0)
        )
    return rows + sum(_rows_read(child) for child in plan.get("Plans", []))


def test_does_not_read_confirmed_memberships(
    db_session: Session, cc_pair: ConnectorCredentialPair, emails: list[str]
) -> None:
    groups = [
        ExternalUserGroup(id=f"group-{i}", user_emails=emails)
        for i in range(_CONFIRMED_ROWS // len(emails))
    ]
    statements: list[tuple[str, Any]] = []

    def capture(*args: Any) -> None:
        _, _, statement, parameters, _, _ = args
        if "FROM user__external_user_group_id" in statement:
            statements.append((statement, parameters))

    engine = db_session.get_bind()
    with running_group_sync_attempt(db_session, cc_pair.id) as attempt_id:
        upsert_external_groups(db_session, cc_pair.id, groups, SOURCE, attempt_id)
        event.listen(engine, "before_cursor_execute", capture)
        try:
            remove_unconfirmed_external_groups(db_session, cc_pair.id, attempt_id)
        finally:
            event.remove(engine, "before_cursor_execute", capture)

        assert statements
        assert len(_member_emails(db_session, cc_pair.id)) == _CONFIRMED_ROWS
        # The test table is small enough for a sequential scan to be cheapest.
        db_session.execute(text("SET LOCAL enable_seqscan = off"))
        for statement, parameters in statements:
            plan = (
                db_session.connection()
                .exec_driver_sql(
                    f"EXPLAIN (ANALYZE, TIMING OFF, FORMAT JSON) {statement}",
                    parameters,
                )
                .scalar_one()[0]["Plan"]
            )
            assert _rows_read(plan) == 0, plan
        db_session.rollback()


def test_deletes_a_membership_that_another_transaction_rewrites(
    db_session: Session,
    cc_pair: ConnectorCredentialPair,
    emails: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An email merge rewrites the memberships of a user (see
    reconcile_user_email__no_commit), which gives the row a new ctid."""
    monkeypatch.setattr(external_perm, "_DELETE_BATCH_SIZE", 2)
    cc_pair_id = cc_pair.id
    with running_group_sync_attempt(db_session, cc_pair_id) as attempt_id:
        upsert_external_groups(
            db_session,
            cc_pair_id,
            [ExternalUserGroup(id="group", user_emails=emails)],
            SOURCE,
            attempt_id,
        )

    def clean_up(attempt_id: int) -> None:
        with get_session_with_current_tenant() as session:
            remove_unconfirmed_external_groups(session, cc_pair_id, attempt_id)

    with (
        running_group_sync_attempt(db_session, cc_pair_id) as attempt_id,
        get_session_with_current_tenant() as merge_session,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        merge_session.execute(
            update(User__ExternalUserGroupId)
            .where(User__ExternalUserGroupId.cc_pair_id == cc_pair_id)
            .values(last_seen_attempt_id=User__ExternalUserGroupId.last_seen_attempt_id)
        )
        cleanup = executor.submit(copy_context().run, clean_up, attempt_id)
        try:
            wait_for_lock_waiter(merge_session)
        finally:
            merge_session.commit()
        cleanup.result(timeout=30)

    assert _member_emails(db_session, cc_pair_id) == []
