"""The files of one upload are stored side by side.

The uploads run against the real Postgres and the configured object store.
Only the PUT of the store is wrapped, to hold it or to make it fail.
"""

import threading
from collections.abc import Callable, Generator
from io import BytesIO
from typing import Any, cast
from unittest.mock import patch

import pytest
from fastapi import UploadFile
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from onyx.configs.constants import FileOrigin
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.models import FileRecord
from onyx.file_store import file_store as file_store_module
from onyx.file_store.file_store import (
    FileStore,
    S3BackedFileStore,
    get_default_file_store,
)
from onyx.file_store.postgres_file_store import PostgresBackedFileStore
from onyx.server.documents import connector, upload_saves
from onyx.server.documents.connector import upload_files
from onyx.server.documents.models import FileUploadResponse

_WAIT_SECONDS = 20


def _uploads(count: int) -> list[UploadFile]:
    return [
        UploadFile(file=BytesIO(f"content {i}".encode()), filename=f"{i}.txt")
        for i in range(count)
    ]


def _record_count(db_session: Session) -> int:
    db_session.rollback()
    count = db_session.scalar(select(func.count()).select_from(FileRecord))
    db_session.rollback()
    return count or 0


class _Puts:
    """The PUTs of the object store. `before` runs before each one."""

    def __init__(self, client: Any) -> None:
        self._put = client.put_object
        self._lock = threading.Lock()
        self.before: Callable[[int], None] = lambda _number: None
        self.keys: list[str] = []
        self.threads: set[int] = set()

    def __call__(self, **kwargs: Any) -> Any:
        with self._lock:
            self.keys.append(kwargs["Key"])
            number = len(self.keys)
            self.threads.add(threading.get_ident())
        self.before(number)
        return self._put(**kwargs)


@pytest.fixture
def store(
    db_session: Session,  # noqa: ARG001
    tenant_context: None,  # noqa: ARG001
) -> S3BackedFileStore:
    default_store = get_default_file_store()
    if not isinstance(default_store, S3BackedFileStore):
        pytest.fail("These tests need the S3 file store")
    default_store.initialize()
    return default_store


@pytest.fixture
def puts(store: S3BackedFileStore) -> Generator[_Puts, None, None]:
    client = store._get_s3_client()
    recorder = _Puts(client)
    with patch.object(client, "put_object", recorder):
        yield recorder


@pytest.fixture
def peak_connections() -> Generator[Callable[[], int], None, None]:
    """The most connections that were out of the pool at one time, beyond
    those that are out when the test starts."""
    pool = cast(QueuePool, SqlEngine.get_engine().pool)
    baseline = pool.checkedout()
    seen = [0]

    def on_checkout(*_: object) -> None:
        seen.append(pool.checkedout() - baseline)

    event.listen(pool, "checkout", on_checkout)
    yield lambda: max(seen)
    event.remove(pool, "checkout", on_checkout)


def _assert_stored_in_order(
    file_store: FileStore, response: FileUploadResponse, count: int
) -> None:
    assert response.file_names == [f"{i}.txt" for i in range(count)]
    assert [
        file_store.read_file(file_id).read().decode() for file_id in response.file_paths
    ] == [f"content {i}" for i in range(count)]


def _delete(file_store: FileStore, response: FileUploadResponse) -> None:
    for file_id in response.file_paths:
        file_store.delete_file(file_id)


def _assert_no_object_left(store: S3BackedFileStore, puts: _Puts) -> None:
    client = store._get_s3_client()
    for key in puts.keys:
        with pytest.raises(client.exceptions.ClientError):
            client.head_object(Bucket=store._get_bucket_name(), Key=key)


def test_puts_overlap_and_records_use_one_connection(
    store: S3BackedFileStore, puts: _Puts, peak_connections: Callable[[], int]
) -> None:
    # The first PUTs wait for each other: the calling thread and all helpers.
    together = upload_saves._HELPER_THREADS + 1
    barrier = threading.Barrier(together)

    def meet(number: int) -> None:
        if number <= together:
            barrier.wait(_WAIT_SECONDS)

    puts.before = meet
    response = upload_files(_uploads(40), FileOrigin.USER_FILE)

    assert peak_connections() == 1
    assert len(puts.keys) == 40
    assert len(puts.threads) == together
    _assert_stored_in_order(store, response, 40)
    _delete(store, response)


def test_failed_put_leaves_no_file(
    store: S3BackedFileStore, puts: _Puts, db_session: Session
) -> None:
    records = _record_count(db_session)

    def fail_fifth(number: int) -> None:
        if number == 5:
            raise ConnectionError("the store went away")

    puts.before = fail_fifth
    with pytest.raises(ConnectionError, match="the store went away"):
        upload_files(_uploads(100), FileOrigin.USER_FILE)

    assert len(puts.keys) < 100
    assert _record_count(db_session) == records
    _assert_no_object_left(store, puts)


def test_failed_record_leaves_no_file_and_stops_the_waiting_ones(
    store: S3BackedFileStore, puts: _Puts, db_session: Session
) -> None:
    records = _record_count(db_session)
    attempts: list[str] = []
    together = upload_saves._HELPER_THREADS + 1
    barrier = threading.Barrier(together)

    def meet(_number: int) -> None:
        barrier.wait(_WAIT_SECONDS)

    puts.before = meet

    def fail(**kwargs: Any) -> None:
        attempts.append(kwargs["file_id"])
        raise RuntimeError("the database went away")

    with (
        patch.object(file_store_module, "upsert_filerecord", side_effect=fail),
        pytest.raises(RuntimeError, match="the database went away"),
    ):
        upload_files(_uploads(100), FileOrigin.USER_FILE)

    assert len(attempts) == 1
    assert len(puts.keys) == together
    assert _record_count(db_session) == records
    _assert_no_object_left(store, puts)


def test_upload_does_not_wait_for_busy_helpers(
    store: S3BackedFileStore, puts: _Puts
) -> None:
    release = threading.Event()
    busy = [
        upload_saves._helpers.submit(release.wait, _WAIT_SECONDS)
        for _ in range(upload_saves._HELPER_THREADS)
    ]
    try:
        response = upload_files(_uploads(10), FileOrigin.USER_FILE)
        assert not any(future.done() for future in busy)
    finally:
        release.set()

    assert puts.threads == {threading.get_ident()}
    _assert_stored_in_order(store, response, 10)
    _delete(store, response)


def test_files_above_the_helper_limit_stay_on_the_calling_thread(
    store: S3BackedFileStore, puts: _Puts
) -> None:
    with patch.object(upload_saves, "_HELPER_MAX_FILE_BYTES", 0):
        response = upload_files(_uploads(20), FileOrigin.USER_FILE)

    assert puts.threads == {threading.get_ident()}
    _assert_stored_in_order(store, response, 20)
    _delete(store, response)


def test_postgres_store_uses_one_connection_and_keeps_the_order(
    db_session: Session,  # noqa: ARG001
    tenant_context: None,  # noqa: ARG001
    peak_connections: Callable[[], int],
) -> None:
    store = PostgresBackedFileStore()
    with patch.object(connector, "get_default_file_store", return_value=store):
        response = upload_files(_uploads(40), FileOrigin.USER_FILE)

    assert peak_connections() == 1
    _assert_stored_in_order(store, response, 40)
    _delete(store, response)
