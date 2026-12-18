"""Copy every object a file record points at from the legacy MinIO store into
the bundled object store.

Runs beside the app, which falls back to the legacy store on a miss, so the copy
never blocks traffic. Conditional puts let a file the app writes during the copy
win. Each pass first replays into the legacy store the writes that failed there.

Usage: python -m onyx.file_store.legacy_copy [--retire | --replay]
"""

import argparse
import tempfile
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from enum import Enum
from functools import partial
from time import sleep
from typing import IO, TYPE_CHECKING, TypedDict

from botocore.exceptions import ClientError
from pydantic import BaseModel

from onyx.configs.app_configs import (
    AWS_REGION_NAME,
    LEGACY_COPY_ALL_OBJECTS,
    LEGACY_COPY_SETTLE_SECONDS,
    LEGACY_COPY_WORKERS,
    S3_AWS_ACCESS_KEY_ID,
    S3_AWS_SECRET_ACCESS_KEY,
    S3_ENDPOINT_URL,
    S3_FILE_STORE_BUCKET_NAME,
    S3_LEGACY_AWS_ACCESS_KEY_ID,
    S3_LEGACY_AWS_SECRET_ACCESS_KEY,
    S3_LEGACY_ENDPOINT_URL,
    S3_VERIFY_SSL,
)
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_tenant
from onyx.db.file_record import get_object_keys_with_records
from onyx.file_store.file_store import (
    DUAL_WRITE_METADATA_KEY,
    LEGACY_OUT_OF_SYNC_PREFIX,
    LEGACY_RETIRED_MARKER_KEY,
    build_s3_client,
    ensure_bucket,
    is_missing_object,
    legacy_store_retired,
    s3_error_code,
)
from onyx.utils.logger import setup_logger
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
    from mypy_boto3_s3.type_defs import (
        GetObjectOutputTypeDef,
        HeadObjectOutputTypeDef,
        ObjectTypeDef,
    )

logger = setup_logger()

LEGACY_COPIED_FROM_METADATA_KEY = "onyx-legacy-etag"
_SPOOL_MAX_BYTES = 16 * 1024 * 1024
_CHUNK_BYTES = 8 * 1024 * 1024
_PASS_INTERVAL_SECONDS = 60
# A release before the object store writes to MinIO alone, and a pass after this
# long without such a write shows that none still runs.
_RETIRE_QUIET_SECONDS = 60
# A MinIO write can fail after the copy completes, and a rollback needs that
# file in MinIO, so the marker is replayed this often until MinIO is retired.
_REPLAY_INTERVAL_SECONDS = 300
# A store that stops answering fails every key. Past this many failures in a
# row the pass gives up, so the retry in a few minutes finds the store back
# instead of timing out on every remaining object.
_MAX_CONSECUTIVE_FAILURES = 32
_REPLAY_ATTEMPTS = 3


class _Condition(TypedDict, total=False):
    IfMatch: str
    IfNoneMatch: str


class CopyOutcome(str, Enum):
    COPIED = "copied"
    PRESENT = "present"
    # Deleted from the legacy store after it was listed.
    VANISHED = "vanished"
    # Changed in the legacy store during the copy, so the next pass decides.
    RETRY = "retry"
    FAILED = "failed"


class PassStats(BaseModel):
    listed: int = 0
    copied: int = 0
    present: int = 0
    vanished: int = 0
    retry: int = 0
    failed: int = 0
    # Objects no file record points at, such as a deleted file whose MinIO copy
    # outlived a failed delete. They are never copied.
    unreferenced: int = 0
    copied_bytes: int = 0
    failed_in_a_row: int = 0

    def add(self, outcome: CopyOutcome, size: int) -> None:
        self.listed += 1
        self.failed_in_a_row = (
            self.failed_in_a_row + 1 if outcome == CopyOutcome.FAILED else 0
        )
        if outcome == CopyOutcome.COPIED:
            self.copied += 1
            self.copied_bytes += size
        elif outcome == CopyOutcome.PRESENT:
            self.present += 1
        elif outcome == CopyOutcome.VANISHED:
            self.vanished += 1
        elif outcome == CopyOutcome.RETRY:
            self.retry += 1
        else:
            self.failed += 1


def _content_type(obj: "GetObjectOutputTypeDef") -> str:
    return obj.get("ContentType") or "application/octet-stream"


def _precondition_failed(e: ClientError) -> bool:
    return s3_error_code(e) == "PreconditionFailed"


@contextmanager
def _spooled_body(obj: "GetObjectOutputTypeDef") -> Iterator[tuple[IO[bytes], int]]:
    with tempfile.SpooledTemporaryFile(max_size=_SPOOL_MAX_BYTES) as buffer:
        for chunk in obj["Body"].iter_chunks(chunk_size=_CHUNK_BYTES):
            buffer.write(chunk)
        size = buffer.tell()
        buffer.seek(0)
        yield buffer, size


def _head(
    client: "S3Client", bucket: str, key: str
) -> "HeadObjectOutputTypeDef | None":
    try:
        return client.head_object(Bucket=bucket, Key=key)
    except ClientError as e:
        if is_missing_object(e):
            return None
        raise


def _needs_refresh(
    source_head: "HeadObjectOutputTypeDef", target_head: "HeadObjectOutputTypeDef"
) -> bool:
    if source_head["ETag"] == target_head["ETag"]:
        return False
    # The copy wrote the target, so a legacy version it did not copy is newer.
    copied_from = target_head["Metadata"].get(LEGACY_COPIED_FROM_METADATA_KEY)
    if copied_from is not None:
        return source_head["ETag"] != copied_from
    if DUAL_WRITE_METADATA_KEY in source_head["Metadata"]:
        return False
    # An unmarked source newer than an app write came from a rollback. A tie
    # means two releases wrote the key in one second, and the app's write stays.
    return source_head["LastModified"] > target_head["LastModified"]


# A one-part multipart upload gets an ETag that no plain upload of the same bytes
# has, so the cleanup delete in copy_object never matches a later app write.
def _put_new_object(
    target: "S3Client",
    bucket: str,
    key: str,
    body: IO[bytes],
    content_type: str,
    metadata: dict[str, str],
) -> str:
    upload_id = target.create_multipart_upload(
        Bucket=bucket, Key=key, ContentType=content_type, Metadata=metadata
    )["UploadId"]
    try:
        part = target.upload_part(
            Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=1, Body=body
        )
        return target.complete_multipart_upload(
            Bucket=bucket,
            Key=key,
            UploadId=upload_id,
            MultipartUpload={"Parts": [{"ETag": part["ETag"], "PartNumber": 1}]},
            IfNoneMatch="*",
        )["ETag"]
    except Exception:
        try:
            target.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
        except Exception:
            logger.warning(
                "Failed to abort the upload of %s/%s", bucket, key, exc_info=True
            )
        raise


# A file record is what makes an object live. Bundled MinIO installs are single
# tenant, so records live in the default schema.
def _keys_with_records(bucket: str, keys: list[str]) -> set[str]:
    if LEGACY_COPY_ALL_OBJECTS:
        return set(keys)
    with get_session_with_tenant(tenant_id=POSTGRES_DEFAULT_SCHEMA) as db_session:
        return get_object_keys_with_records(bucket, keys, db_session)


def _key_has_record(bucket: str, key: str) -> bool:
    return key in _keys_with_records(bucket, [key])


def copy_object(
    source: "S3Client",
    target: "S3Client",
    bucket: str,
    key: str,
) -> tuple[CopyOutcome, int]:
    get_condition: _Condition = {}
    target_head = _head(target, bucket, key)
    if target_head is not None:
        source_head = _head(source, bucket, key)
        if source_head is None or not _needs_refresh(source_head, target_head):
            return CopyOutcome.PRESENT, 0
        get_condition = {"IfMatch": source_head["ETag"]}

    try:
        obj = source.get_object(Bucket=bucket, Key=key, **get_condition)
    except ClientError as e:
        if is_missing_object(e):
            return CopyOutcome.VANISHED, 0
        if _precondition_failed(e):
            return CopyOutcome.RETRY, 0
        raise

    content_type = _content_type(obj)
    metadata = {LEGACY_COPIED_FROM_METADATA_KEY: obj["ETag"]}
    # Set only for a new object, the case that can outlive a racing delete.
    written_etag: str | None = None
    with _spooled_body(obj) as (buffer, size):
        try:
            if target_head is None:
                written_etag = _put_new_object(
                    target, bucket, key, buffer, content_type, metadata
                )
            else:
                target.put_object(
                    Bucket=bucket,
                    Key=key,
                    Body=buffer,
                    ContentType=content_type,
                    Metadata=metadata,
                    IfMatch=target_head["ETag"],
                )
        except ClientError as e:
            # The app wrote or deleted this key after the head check above.
            if _precondition_failed(e):
                return CopyOutcome.PRESENT, 0
            raise

    # A delete between the record check and the put above would leave this
    # copy behind with no file record. The If-Match keeps a file the app wrote
    # again since.
    if written_etag is not None and not _key_has_record(bucket, key):
        try:
            target.delete_object(Bucket=bucket, Key=key, IfMatch=written_etag)
        except ClientError as e:
            if not _precondition_failed(e) and not is_missing_object(e):
                raise
        return CopyOutcome.VANISHED, 0
    return CopyOutcome.COPIED, size


def _copy_object_logged(
    source: "S3Client",
    target: "S3Client",
    bucket: str,
    key: str,
) -> tuple[CopyOutcome, int]:
    try:
        return copy_object(source, target, bucket, key)
    except Exception:
        logger.exception("Failed to copy %s/%s", bucket, key)
        return CopyOutcome.FAILED, 0


def _delete_replayed_copy(
    source: "S3Client", target: "S3Client", bucket: str, key: str
) -> bool:
    """Delete the MinIO copy of an object that the app deleted. Returns False
    when the object is back: a save of the same key after the missing-object
    check can write its MinIO copy before this delete. save_file writes the
    object store first, so the check after the delete finds that save, and
    the replay must mirror the object again.

    Only a copy with the dual-write mark goes: this release wrote it. An
    older release writes MinIO only and without the mark, so its save stays
    readable, and the forward copy takes it."""
    source_head = _head(source, bucket, key)
    if source_head is not None and DUAL_WRITE_METADATA_KEY in source_head["Metadata"]:
        source.delete_object(Bucket=bucket, Key=key)
    return _head(target, bucket, key) is None


def _resync_key(
    source: "S3Client",
    target: "S3Client",
    bucket: str,
    key: str,
    marked_at: datetime,
) -> None:
    source_head = _head(source, bucket, key)
    # An unmarked legacy object newer than the marker came from an older
    # release writing it again, and the forward copy takes it. A marked one
    # came from this release, such as a replay that stopped after its put, so
    # the object store decides.
    if (
        source_head is not None
        and DUAL_WRITE_METADATA_KEY not in source_head["Metadata"]
        and source_head["LastModified"] > marked_at
    ):
        return
    # An app save can land between the read and the put. MinIO ignores
    # conditional puts, so the mirror is repeated until the target holds still.
    for _ in range(_REPLAY_ATTEMPTS):
        try:
            obj = target.get_object(Bucket=bucket, Key=key)
        except ClientError as e:
            if not is_missing_object(e):
                raise
            # Deleted since the write failed. A replay that stopped after its
            # put can have left a copy in MinIO.
            if _delete_replayed_copy(source, target, bucket, key):
                return
            continue
        with _spooled_body(obj) as (buffer, _):
            # The dual-write mark stops the forward copy from treating this as a
            # newer legacy version.
            source.put_object(
                Bucket=bucket,
                Key=key,
                Body=buffer,
                ContentType=_content_type(obj),
                Metadata={DUAL_WRITE_METADATA_KEY: "1"},
            )
        target_head = _head(target, bucket, key)
        if target_head is None:
            # A delete that ran after a read above can finish before its put,
            # so the put wrote back a copy of a deleted object.
            if _delete_replayed_copy(source, target, bucket, key):
                return
            continue
        if target_head["ETag"] == obj["ETag"]:
            return
    raise RuntimeError(f"{bucket}/{key} kept changing while it was replayed")


def _resync_marker(
    source: "S3Client",
    target: "S3Client",
    bucket: str,
    key: str,
    marker: "ObjectTypeDef",
) -> None:
    """Replay the key and remove its marker. A write or delete that fails in
    MinIO during the replay puts a new marker, and the replay runs again for
    it, because the new marker can come after the replay read the object."""
    marker_key, etag, marked_at = marker["Key"], marker["ETag"], marker["LastModified"]
    for _ in range(_REPLAY_ATTEMPTS):
        _resync_key(source, target, bucket, key, marked_at)
        # Some stores, such as MinIO, ignore If-Match on a delete. This check
        # finds most new markers on those stores too.
        current = _head(target, bucket, marker_key)
        if current is not None and current["ETag"] == etag:
            try:
                target.delete_object(Bucket=bucket, Key=marker_key, IfMatch=etag)
                return
            except ClientError as e:
                if s3_error_code(e) != "PreconditionFailed":
                    raise
            current = _head(target, bucket, marker_key)
        if current is None:
            return
        etag, marked_at = current["ETag"], current["LastModified"]
    raise RuntimeError(f"{bucket}/{key} was marked again while it was replayed")


def _resync_out_of_sync(source: "S3Client", target: "S3Client", bucket: str) -> int:
    """Replay every write that failed in the legacy store. Returns the number of
    keys still out of sync."""
    failed = 0
    paginator = target.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=LEGACY_OUT_OF_SYNC_PREFIX):
        for marker in page.get("Contents", []):
            key = marker["Key"].removeprefix(LEGACY_OUT_OF_SYNC_PREFIX)
            try:
                _resync_marker(source, target, bucket, key, marker)
            except Exception:
                logger.warning(
                    "Failed to resync %s/%s with the legacy MinIO store",
                    bucket,
                    key,
                    exc_info=True,
                )
                failed += 1
    return failed


# Only the copy uses multipart uploads, so one open at pass start is a copy that
# died mid-put, holding disk. A retire run during the copy fails both passes'
# puts in flight, and the next pass repeats them.
def _abort_stale_uploads(target: "S3Client", bucket: str) -> None:
    aborted = 0
    paginator = target.get_paginator("list_multipart_uploads")
    for page in paginator.paginate(Bucket=bucket):
        for upload in page.get("Uploads", []):
            target.abort_multipart_upload(
                Bucket=bucket, Key=upload["Key"], UploadId=upload["UploadId"]
            )
            aborted += 1
    if aborted:
        logger.info("Aborted %d uploads left by an earlier copy of %s", aborted, bucket)


def run_pass(
    source: "S3Client",
    target: "S3Client",
    buckets: list[str],
    workers: int,
) -> PassStats:
    """Copy the objects of the given buckets that a file record points at.
    Raises RuntimeError once _MAX_CONSECUTIVE_FAILURES objects in a row fail,
    since a store is down."""
    stats = PassStats()
    paginator = source.get_paginator("list_objects_v2")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for bucket in buckets:
            _abort_stale_uploads(target, bucket)
            stats.failed += _resync_out_of_sync(source, target, bucket)
            copy_key = partial(_copy_object_logged, source, target, bucket)
            for page in paginator.paginate(Bucket=bucket):
                listed = [obj["Key"] for obj in page.get("Contents", [])]
                with_records = _keys_with_records(bucket, listed)
                keys = [key for key in listed if key in with_records]
                stats.unreferenced += len(listed) - len(keys)
                if not keys:
                    continue
                for outcome, size in pool.map(copy_key, keys):
                    stats.add(outcome, size)
                    if stats.failed_in_a_row < _MAX_CONSECUTIVE_FAILURES:
                        continue
                    # Only the copies in flight finish, not the rest of the page.
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise RuntimeError(
                        f"{stats.failed_in_a_row} objects in a row failed to copy "
                        f"from {bucket}, so a store is not answering and the pass stops"
                    )
                logger.info(
                    "Legacy copy pass so far (at %s): %d listed, %d copied (%d MiB), "
                    "%d present, %d vanished, %d to retry, %d failed, %d without a file record",
                    bucket,
                    stats.listed,
                    stats.copied,
                    stats.copied_bytes // (1024 * 1024),
                    stats.present,
                    stats.vanished,
                    stats.retry,
                    stats.failed,
                    stats.unreferenced,
                )
    return stats


def _list_and_ensure_buckets(
    list_from: "S3Client", ensure_in: "S3Client", ensured: set[str]
) -> list[str]:
    buckets = [bucket["Name"] for bucket in list_from.list_buckets()["Buckets"]]
    for bucket in set(buckets) - ensured:
        ensure_bucket(ensure_in, bucket)
        ensured.add(bucket)
    return buckets


def _clients() -> tuple["S3Client", "S3Client"]:
    """(legacy MinIO, object store). Short timeouts, so a hung store fails a
    pass in about a minute rather than minutes per object."""
    if not S3_LEGACY_ENDPOINT_URL:
        raise RuntimeError("S3_LEGACY_ENDPOINT_URL is not set")
    build = partial(
        build_s3_client,
        region_name=AWS_REGION_NAME,
        verify_ssl=S3_VERIFY_SSL,
        fail_fast=True,
        max_pool_connections=LEGACY_COPY_WORKERS,
    )
    source = build(
        S3_LEGACY_ENDPOINT_URL,
        S3_LEGACY_AWS_ACCESS_KEY_ID,
        S3_LEGACY_AWS_SECRET_ACCESS_KEY,
    )
    target = build(S3_ENDPOINT_URL, S3_AWS_ACCESS_KEY_ID, S3_AWS_SECRET_ACCESS_KEY)
    return source, target


def _retired(target: "S3Client") -> bool:
    return legacy_store_retired(target, S3_FILE_STORE_BUCKET_NAME)


def _copy_until_clean(
    source: "S3Client", target: "S3Client", ensured: set[str], settle_seconds: int
) -> PassStats:
    """Run passes until one finds nothing new after the settle window. Raises
    RuntimeError when objects fail to copy, so the process exits non-zero."""
    started = time.monotonic()
    while True:
        buckets = _list_and_ensure_buckets(source, target, ensured)
        stats = run_pass(source, target, buckets, LEGACY_COPY_WORKERS)
        if stats.failed:
            raise RuntimeError(
                f"{stats.failed} objects failed to copy, so the legacy MinIO store stays in use"
            )
        settled = time.monotonic() - started >= settle_seconds
        if stats.copied == 0 and stats.retry == 0 and settled:
            return stats
        sleep(_PASS_INTERVAL_SECONDS)


def copy_legacy_objects() -> None:
    if not S3_LEGACY_ENDPOINT_URL:
        logger.info("No legacy MinIO store to copy from.")
        return
    source, target = _clients()
    if _retired(target):
        logger.info("The legacy MinIO store is retired, so there is nothing to copy.")
        return
    stats = _copy_until_clean(source, target, set(), LEGACY_COPY_SETTLE_SECONDS)
    logger.info(
        "Legacy MinIO copy complete: all %d objects with a file record are in "
        "the object store.",
        stats.listed,
    )


def replay_legacy_writes() -> None:
    """Replay the writes that failed in the legacy store every few minutes until
    it is retired. Lists buckets and markers only, so it costs almost nothing at
    rest."""
    if not S3_LEGACY_ENDPOINT_URL:
        return
    source, target = _clients()
    ensured: set[str] = set()
    while not _retired(target):
        sleep(_REPLAY_INTERVAL_SECONDS)
        try:
            # The markers live in the object store, so its buckets are the ones
            # to replay, including a bucket first created while MinIO was down.
            for bucket in _list_and_ensure_buckets(target, source, ensured):
                _resync_out_of_sync(source, target, bucket)
        except Exception:
            logger.exception("Failed to replay writes into the legacy MinIO store")


def retire_legacy_store() -> None:
    """Copy until a pass finds nothing new, check that no older release still
    writes to the legacy store, then write the marker that stops every process
    from writing to it. Raises RuntimeError, without the marker, if one does."""
    if not S3_LEGACY_ENDPOINT_URL:
        logger.info("No legacy MinIO store to retire.")
        return
    source, target = _clients()
    ensured: set[str] = set()
    _copy_until_clean(source, target, ensured, settle_seconds=0)
    sleep(_RETIRE_QUIET_SECONDS)
    stats = run_pass(
        source,
        target,
        _list_and_ensure_buckets(source, target, ensured),
        LEGACY_COPY_WORKERS,
    )
    if stats.copied or stats.retry or stats.failed:
        raise RuntimeError(
            "Files still reach the legacy MinIO store alone, so a release before "
            "the object store may be running. MinIO stays in use. Retire it once "
            "those pods are gone."
        )
    ensure_bucket(target, S3_FILE_STORE_BUCKET_NAME)
    # An empty PUT stalls the next request on its connection.
    target.put_object(
        Bucket=S3_FILE_STORE_BUCKET_NAME,
        Key=LEGACY_RETIRED_MARKER_KEY,
        Body=f"retired {datetime.now(timezone.utc).isoformat()}".encode(),
    )
    logger.info(
        "Retired the legacy MinIO store after checking %d objects. Running "
        "processes stop writing to it within a minute, and MinIO can be stopped.",
        stats.listed,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--retire",
        action="store_true",
        help="finish the copy, then stop every process from using MinIO",
    )
    mode.add_argument(
        "--replay",
        action="store_true",
        help="replay writes that failed in MinIO until it is retired",
    )
    args = parser.parse_args()
    SqlEngine.init_engine(pool_size=LEGACY_COPY_WORKERS, max_overflow=2)
    if args.retire:
        retire_legacy_store()
    elif args.replay:
        replay_legacy_writes()
    else:
        copy_legacy_objects()
