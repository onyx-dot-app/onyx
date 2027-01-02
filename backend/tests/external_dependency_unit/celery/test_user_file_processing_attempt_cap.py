"""A user file is marked FAILED after USER_FILE_PROCESSING_MAX_ATTEMPTS pickups,
even when each worker dies mid-file where no except clause runs."""

from unittest.mock import patch

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.user_file_processing.tasks import (
    process_user_file_impl,
)
from onyx.configs.constants import USER_FILE_PROCESSING_MAX_ATTEMPTS
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import UserFileStatus
from onyx.db.models import UserFile
from onyx.db.user_file import consume_user_file_processing_attempt
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import (
    create_processing_user_file,
    create_test_user,
    delete_test_user,
)

_LOAD_DOCUMENTS = (
    "onyx.background.celery.tasks.user_file_processing.tasks._load_user_file_documents"
)

_CONSUME = (
    "onyx.background.celery.tasks.user_file_processing.tasks"
    ".consume_user_file_processing_attempt"
)


def _pickup_then_die(user_file_id: str) -> None:
    # SystemExit is not an Exception, so like a kernel kill it skips the FAILED
    # marking in the task's except clauses.
    with (
        patch(_LOAD_DOCUMENTS, side_effect=SystemExit),
        pytest.raises(SystemExit),
    ):
        process_user_file_impl(
            user_file_id=user_file_id,
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
            redis_locking=False,
        )


def test_file_fails_after_max_pickups(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    user = create_test_user(db_session, "attempt_cap_user")
    uf = create_processing_user_file(db_session, user.id)
    try:
        for pickup in range(1, USER_FILE_PROCESSING_MAX_ATTEMPTS + 1):
            _pickup_then_die(str(uf.id))
            db_session.refresh(uf)
            assert uf.processing_attempts == pickup
            assert uf.status == UserFileStatus.PROCESSING

        with patch(_LOAD_DOCUMENTS) as load_documents:
            process_user_file_impl(
                user_file_id=str(uf.id),
                tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
                redis_locking=False,
            )

        load_documents.assert_not_called()
        db_session.refresh(uf)
        assert uf.status == UserFileStatus.FAILED
        assert uf.processing_attempts == USER_FILE_PROCESSING_MAX_ATTEMPTS + 1
    finally:
        db_session.delete(uf)
        db_session.commit()
        delete_test_user(db_session, user)


def test_exhausted_pickup_keeps_a_concurrent_delete(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    user = create_test_user(db_session, "attempt_cap_delete_user")
    uf = create_processing_user_file(db_session, user.id)
    try:
        uf.processing_attempts = USER_FILE_PROCESSING_MAX_ATTEMPTS
        db_session.commit()
        db_session.refresh(uf)

        # The delete lands in another session after the worker read PROCESSING,
        # so the worker's row object is stale when it spends the attempt.
        with get_session_with_current_tenant() as other_session:
            other_session.execute(
                update(UserFile)
                .where(UserFile.id == uf.id)
                .values(status=UserFileStatus.DELETING)
            )
            other_session.commit()
        assert uf.status == UserFileStatus.PROCESSING

        assert consume_user_file_processing_attempt(db_session, uf) is None

        db_session.refresh(uf)
        assert uf.status == UserFileStatus.DELETING
        assert uf.processing_attempts == USER_FILE_PROCESSING_MAX_ATTEMPTS
    finally:
        db_session.delete(uf)
        db_session.commit()
        delete_test_user(db_session, user)


def test_two_holders_get_two_pickup_numbers(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    """A worker that was frozen between its read of the row and its count must not
    get the number of the worker that took over: the number tells them apart."""
    user = create_test_user(db_session, "attempt_number_user")
    uf = create_processing_user_file(db_session, user.id)
    try:
        assert uf.processing_attempts == 0
        with get_session_with_current_tenant() as other_session:
            assert consume_user_file_processing_attempt(other_session, uf) == 1

        assert consume_user_file_processing_attempt(db_session, uf) == 2
    finally:
        db_session.delete(uf)
        db_session.commit()
        delete_test_user(db_session, user)


def test_a_completed_file_gets_no_pickup(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> None:
    user = create_test_user(db_session, "attempt_completed_user")
    uf = create_processing_user_file(db_session, user.id)
    try:
        with get_session_with_current_tenant() as other_session:
            other_session.execute(
                update(UserFile)
                .where(UserFile.id == uf.id)
                .values(status=UserFileStatus.COMPLETED)
            )
            other_session.commit()

        assert consume_user_file_processing_attempt(db_session, uf) is None

        db_session.refresh(uf)
        assert uf.status == UserFileStatus.COMPLETED
        assert uf.processing_attempts == 0
    finally:
        db_session.delete(uf)
        db_session.commit()
        delete_test_user(db_session, user)


@pytest.mark.parametrize(
    ("before", "taken_over", "after"),
    [
        # The next pickup takes it.
        (UserFileStatus.PROCESSING, False, UserFileStatus.PROCESSING),
        (UserFileStatus.PROCESSING, True, UserFileStatus.COMPLETED),
        # The caller claimed it (no workers), and nothing else picks it up.
        (UserFileStatus.INDEXING, False, UserFileStatus.FAILED),
    ],
)
def test_an_error_before_the_pickup_is_counted(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    before: UserFileStatus,
    taken_over: bool,
    after: UserFileStatus,
) -> None:
    user = create_test_user(db_session, "attempt_uncounted_user")
    uf = create_processing_user_file(db_session, user.id)
    uf.status = before
    db_session.commit()

    def fail(*_: object) -> None:
        if taken_over:
            with get_session_with_current_tenant() as other_session:
                other_session.execute(
                    update(UserFile)
                    .where(UserFile.id == uf.id)
                    .values(status=UserFileStatus.COMPLETED, processing_attempts=1)
                )
                other_session.commit()
        raise ValueError("connection lost during the freeze")

    try:
        with (
            patch(_CONSUME, fail),
            pytest.raises(ValueError, match="during the freeze"),
        ):
            process_user_file_impl(
                user_file_id=str(uf.id),
                tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE,
                redis_locking=before == UserFileStatus.PROCESSING,
            )
        db_session.refresh(uf)
        assert uf.status == after
    finally:
        db_session.delete(uf)
        db_session.commit()
        delete_test_user(db_session, user)
