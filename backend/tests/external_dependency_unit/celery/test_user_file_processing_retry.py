"""An error that can pass keeps an uploaded file in work; other errors fail it at
once (real Postgres and Redis)."""

from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch
from uuid import UUID
from zipfile import BadZipFile

import pytest
import requests
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from onyx.background.celery.tasks.shared.embedding_provider_pause import (
    embedding_provider_is_paused,
    pause_embedding_provider,
)
from onyx.background.celery.tasks.user_file_processing import tasks as user_file_tasks
from onyx.background.celery.tasks.user_file_processing.tasks import (
    _user_file_lock_key,
    _user_file_queued_key,
    _user_file_retry_wait_key,
    check_user_file_processing,
    process_user_file_impl,
)
from onyx.configs.app_configs import EMBEDDING_RATE_LIMIT_MAX_WAIT_SECONDS
from onyx.configs.constants import USER_FILE_PROCESSING_MAX_ATTEMPTS, OnyxRedisLocks
from onyx.db.enums import UserFileStatus
from onyx.db.models import UserFile
from onyx.document_index.opensearch.opensearch_document_index import (
    OpenSearchIndexPair,
)
from onyx.natural_language_processing.exceptions import ModelServerRateLimitError
from onyx.redis.redis_pool import get_redis_client
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.conftest import (
    create_processing_user_file,
    create_test_user,
    delete_test_users_and_owned_rows,
)
from tests.external_dependency_unit.indexing_helpers import (
    RateLimitedEmbedder,
    make_doc,
    no_credit_error,
)

_TENANT = POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
_PAUSE_KEYS = (
    OnyxRedisLocks.USER_FILE_EMBEDDING_PAUSE,
    OnyxRedisLocks.USER_FILE_EMBEDDING_REFUSED,
)
_PG_DOWN = OperationalError("select", {}, Exception("server closed the connection"))


@pytest.fixture
def user_file(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[UserFile, None, None]:
    user = create_test_user(db_session, "uf_retry")
    row = create_processing_user_file(db_session, user.id)
    keys = [
        _user_file_queued_key(row.id),
        _user_file_retry_wait_key(row.id),
        *_PAUSE_KEYS,
    ]
    try:
        yield row
    finally:
        get_redis_client(tenant_id=_TENANT).delete(*keys)
        db_session.rollback()
        delete_test_users_and_owned_rows(db_session, [user.id], [user.email])


def _pick_up(
    user_file_id: UUID, error: Exception, *, redis_locking: bool = True
) -> None:
    with patch.object(user_file_tasks, "_load_user_file_documents", side_effect=error):
        process_user_file_impl(
            user_file_id=str(user_file_id),
            tenant_id=_TENANT,
            redis_locking=redis_locking,
        )


def _wait_s(user_file_id: UUID) -> int:
    return get_redis_client(tenant_id=_TENANT).ttl(
        _user_file_retry_wait_key(user_file_id)
    )


def _beat_sends(user_file_id: UUID) -> bool:
    app = MagicMock()
    with (
        patch.object(user_file_tasks, "celery_get_broker_client"),
        patch.object(user_file_tasks, "celery_get_queue_length", return_value=0),
        patch.object(
            type(check_user_file_processing.run.__self__),
            "app",
            new_callable=PropertyMock,
            return_value=app,
        ),
    ):
        check_user_file_processing.run(tenant_id=_TENANT)  # ty: ignore[invalid-argument-type]
    return any(
        call.kwargs["kwargs"]["user_file_id"] == str(user_file_id)
        for call in app.send_task.call_args_list
    )


def _end_wait(user_file_id: UUID) -> None:
    """The key expires. A restart of Redis has the same effect."""
    get_redis_client(tenant_id=_TENANT).delete(_user_file_retry_wait_key(user_file_id))


def test_pickups_are_spread_over_an_outage_then_the_file_fails(
    db_session: Session, user_file: UserFile
) -> None:
    outage = requests.ConnectionError("refused")
    waits = []
    for pickup in range(1, USER_FILE_PROCESSING_MAX_ATTEMPTS):
        _pick_up(user_file.id, outage)
        waits.append(_wait_s(user_file.id))
        # Tasks that were queued before the failure, or that the beat sends now.
        for _ in range(3):
            _pick_up(user_file.id, outage)
        db_session.refresh(user_file)
        assert user_file.status == UserFileStatus.PROCESSING
        assert user_file.processing_attempts == pickup
        _end_wait(user_file.id)
    assert 50 < waits[0] <= 60
    assert 290 < waits[1] <= 300

    _pick_up(user_file.id, outage)

    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.FAILED
    assert user_file.processing_attempts == USER_FILE_PROCESSING_MAX_ATTEMPTS
    assert _wait_s(user_file.id) < 0


def test_the_beat_still_finds_a_file_that_waits(
    db_session: Session, user_file: UserFile
) -> None:
    """So a wait that ends, or a key that is lost, needs nothing else."""
    _pick_up(user_file.id, requests.ConnectionError("refused"))
    assert _beat_sends(user_file.id)
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.PROCESSING


def test_a_broken_file_fails_at_the_first_pickup(
    db_session: Session, user_file: UserFile
) -> None:
    _pick_up(user_file.id, BadZipFile("not a zip"))
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.FAILED
    assert user_file.processing_attempts == 1


def test_without_workers_an_error_still_fails_the_file(
    db_session: Session, user_file: UserFile
) -> None:
    """The drain loop there has no wait, so it would use up the pickups at once."""
    _pick_up(user_file.id, requests.ConnectionError("refused"), redis_locking=False)
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.FAILED


def test_a_database_error_before_the_pickup_counts_keeps_the_file(
    db_session: Session, user_file: UserFile
) -> None:
    with (
        patch.object(
            user_file_tasks,
            "consume_user_file_processing_attempt",
            side_effect=_PG_DOWN,
        ),
        pytest.raises(OperationalError),
    ):
        process_user_file_impl(
            user_file_id=str(user_file.id), tenant_id=_TENANT, redis_locking=True
        )
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.PROCESSING
    assert user_file.processing_attempts == 0
    redis_client = get_redis_client(tenant_id=_TENANT)
    assert not redis_client.exists(_user_file_lock_key(user_file.id))


def test_a_delete_during_the_outage_wins(
    db_session: Session, user_file: UserFile
) -> None:
    def _delete_then_fail(*_: Any) -> None:
        user_file.status = UserFileStatus.DELETING
        db_session.commit()
        raise requests.ConnectionError("refused")

    with patch.object(user_file_tasks, "_load_user_file_documents", _delete_then_fail):
        process_user_file_impl(
            user_file_id=str(user_file.id), tenant_id=_TENANT, redis_locking=True
        )
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.DELETING
    assert _wait_s(user_file.id) < 0


def test_an_outage_does_not_undo_a_later_pickup(
    db_session: Session, user_file: UserFile
) -> None:
    def _finished_by_another_then_fail(*_: Any) -> None:
        user_file.status = UserFileStatus.COMPLETED
        user_file.processing_attempts = 2
        db_session.commit()
        raise requests.ConnectionError("dead after the freeze")

    with patch.object(
        user_file_tasks, "_load_user_file_documents", _finished_by_another_then_fail
    ):
        process_user_file_impl(
            user_file_id=str(user_file.id), tenant_id=_TENANT, redis_locking=True
        )
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.COMPLETED
    assert _wait_s(user_file.id) < 0


@pytest.mark.parametrize(
    ("answer", "status"),
    [(503, UserFileStatus.PROCESSING), (400, UserFileStatus.FAILED)],
)
def test_the_embedder_answer_decides(
    db_session: Session,
    user_file: UserFile,
    answer: int,
    status: UserFileStatus,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the real pipeline, which returns the error as a document failure."""
    response = requests.Response()
    response.status_code = answer
    response._content = b"{}"
    monkeypatch.setattr("tenacity.nap.time.sleep", lambda _: None)
    with (
        patch.object(
            user_file_tasks,
            "_load_user_file_documents",
            lambda file_id, *_: ([make_doc(file_id)], []),
        ),
        patch(
            "onyx.natural_language_processing.search_nlp_models.requests.post",
            return_value=response,
        ) as post,
        patch.object(OpenSearchIndexPair, "index"),
    ):
        process_user_file_impl(
            user_file_id=str(user_file.id), tenant_id=_TENANT, redis_locking=True
        )
    assert post.called
    db_session.refresh(user_file)
    assert user_file.status == status


def _pick_up_with_embedder(user_file_id: UUID, embedder: RateLimitedEmbedder) -> bool:
    """Returns whether the pickup read the file."""
    load = MagicMock(side_effect=lambda file_id, *_: ([make_doc(file_id)], []))
    with (
        patch.object(user_file_tasks, "_load_user_file_documents", load),
        embedder.patched(),
    ):
        process_user_file_impl(
            user_file_id=str(user_file_id), tenant_id=_TENANT, redis_locking=True
        )
    return load.called


def _end_pause() -> None:
    get_redis_client(tenant_id=_TENANT).delete(OnyxRedisLocks.USER_FILE_EMBEDDING_PAUSE)


def _rate_limited() -> RateLimitedEmbedder:
    return RateLimitedEmbedder(ModelServerRateLimitError("slow down"))


def test_a_rate_limit_uses_up_no_pickup_and_later_tries_do_not_wait(
    db_session: Session, user_file: UserFile
) -> None:
    embedder = _rate_limited()
    assert _pick_up_with_embedder(user_file.id, embedder)
    assert 60 < embedder.waited_seconds < 120

    for _ in range(USER_FILE_PROCESSING_MAX_ATTEMPTS + 1):
        paused = _rate_limited()
        assert not _pick_up_with_embedder(user_file.id, paused)
        assert paused.requests == 0

        _end_pause()
        embedder = _rate_limited()
        # Asks before the slow read of the file.
        assert not _pick_up_with_embedder(user_file.id, embedder)
        assert (embedder.requests, embedder.waited_seconds) == (1, 0)

        db_session.refresh(user_file)
        assert user_file.status == UserFileStatus.PROCESSING
        assert user_file.processing_attempts == 0


def test_a_rate_limit_longer_than_the_longest_wait_fails_the_file(
    db_session: Session, user_file: UserFile
) -> None:
    user_file.created_at -= timedelta(seconds=EMBEDDING_RATE_LIMIT_MAX_WAIT_SECONDS)
    db_session.commit()
    for pickup in range(1, USER_FILE_PROCESSING_MAX_ATTEMPTS + 1):
        _pick_up_with_embedder(user_file.id, _rate_limited())
        db_session.refresh(user_file)
        assert user_file.processing_attempts == pickup
        _end_pause()
        _end_wait(user_file.id)
    assert user_file.status == UserFileStatus.FAILED


def test_a_file_that_kills_its_worker_still_fails_between_rate_limits(
    db_session: Session, user_file: UserFile
) -> None:
    for dead_workers in range(1, USER_FILE_PROCESSING_MAX_ATTEMPTS + 1):
        with (
            patch.object(
                user_file_tasks, "_load_user_file_documents", side_effect=SystemExit
            ),
            pytest.raises(SystemExit),
        ):
            process_user_file_impl(
                user_file_id=str(user_file.id), tenant_id=_TENANT, redis_locking=True
            )
        db_session.refresh(user_file)
        assert user_file.processing_attempts == dead_workers
        if dead_workers == USER_FILE_PROCESSING_MAX_ATTEMPTS:
            break
        _pick_up_with_embedder(user_file.id, _rate_limited())
        db_session.refresh(user_file)
        assert user_file.processing_attempts == dead_workers
        # The provider answers again.
        get_redis_client(tenant_id=_TENANT).delete(*_PAUSE_KEYS)

    assert not _pick_up_with_embedder(user_file.id, _rate_limited())
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.FAILED


def test_a_pause_does_not_hold_a_file_that_needs_no_embeddings(
    db_session: Session, user_file: UserFile
) -> None:
    pause_embedding_provider(_TENANT)
    user_file.incognito = True
    db_session.commit()
    with patch.object(
        user_file_tasks, "_process_user_file_without_vector_db"
    ) as process:
        assert _pick_up_with_embedder(user_file.id, _rate_limited())
    process.assert_called_once()


def test_an_account_without_credit_fails_the_file(
    db_session: Session, user_file: UserFile
) -> None:
    _pick_up_with_embedder(user_file.id, RateLimitedEmbedder(no_credit_error()))
    db_session.refresh(user_file)
    assert user_file.status == UserFileStatus.FAILED
    assert not embedding_provider_is_paused(_TENANT)
