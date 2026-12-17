"""Blob storage pruning lists object keys and downloads nothing.

A prune deletes every indexed document whose ID the listing does not return.
These tests run the real prune listing against the object store (SeaweedFS in
CI) and
check that it returns the same IDs indexing produces, without one download.
"""

from collections.abc import Generator
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch
from uuid import uuid4

import boto3
import pytest

from onyx.background.celery.celery_utils import extract_ids_from_runnable_connector
from onyx.configs.app_configs import (
    S3_AWS_ACCESS_KEY_ID,
    S3_AWS_SECRET_ACCESS_KEY,
    S3_ENDPOINT_URL,
)
from onyx.connectors.blob.connector import BlobStorageConnector
from onyx.connectors.models import Document
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.server.security.models import SSRFProtectionLevel

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

# Indexing stores each file's record, so it needs the DB and the file store.
pytestmark = [
    pytest.mark.skipif(
        not S3_ENDPOINT_URL, reason="needs an S3-compatible object store"
    ),
    pytest.mark.usefixtures("db_session", "tenant_context", "initialize_file_store"),
]

SIZE_THRESHOLD = 1024
PREFIX = "docs/"
INDEXABLE_KEYS = ["docs/a.txt", "docs/sub/b.md", "docs/sub/deeper/c.txt"]
# Stores differ in how they encode keys in listings and request paths.
AWKWARD_OBJECTS = {
    "awkward/report with spaces.md": b"spaces",
    "awkward/plus+sign.txt": b"plus",
    "awkward/percent%25literal.txt": b"percent",
    "awkward/\u00fcn\u00efc\u00f6d\u00e9-\u6587\u4ef6.md": b"unicode",
    "awkward/a&b=c;d.txt": b"ampersand",
    "awkward/hash#tag.txt": b"hash",
    "awkward/question?mark.txt": b"question",
    "awkward/(parens) [brackets].txt": b"brackets",
    "awkward/deep/a/b/c/d.txt": b"deep",
}
SKIPPED_KEYS = [
    "docs/picture.png",  # image, images not allowed
    "docs/too-big.txt",  # over the size threshold
    "other/outside.txt",  # outside the prefix
]


class _StopHeartbeat(IndexingHeartbeatInterface):
    def should_stop(self) -> bool:
        return True

    def progress(self, tag: str, amount: int) -> None:  # noqa: ARG002
        return None


@pytest.fixture
def s3_client() -> "S3Client":
    return boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT_URL,
        aws_access_key_id=S3_AWS_ACCESS_KEY_ID,
        aws_secret_access_key=S3_AWS_SECRET_ACCESS_KEY,
        region_name="us-east-1",
    )


@pytest.fixture
def bucket(s3_client: "S3Client") -> Generator[str, None, None]:
    name = f"blob-slim-prune-{uuid4().hex[:12]}"
    s3_client.create_bucket(Bucket=name)
    for key in INDEXABLE_KEYS + ["docs/picture.png", "other/outside.txt"]:
        s3_client.put_object(Bucket=name, Key=key, Body=f"content of {key}".encode())
    s3_client.put_object(
        Bucket=name, Key="docs/too-big.txt", Body=b"x" * (SIZE_THRESHOLD + 1)
    )
    for key, body in AWKWARD_OBJECTS.items():
        s3_client.put_object(Bucket=name, Key=key, Body=body)
    # Last: on SeaweedFS the PUT that follows this empty one on the same
    # connection stalls for a minute.
    s3_client.put_object(Bucket=name, Key="docs/folder/", Body=b"")
    yield name
    for obj in s3_client.list_objects_v2(Bucket=name).get("Contents", []):
        s3_client.delete_object(Bucket=name, Key=obj["Key"])
    s3_client.delete_bucket(Bucket=name)


@pytest.fixture
def connector(s3_client: "S3Client", bucket: str) -> BlobStorageConnector:
    connector = BlobStorageConnector(
        bucket_type="s3", bucket_name=bucket, prefix=PREFIX
    )
    connector.s3_client = s3_client
    connector.size_threshold = SIZE_THRESHOLD
    connector.set_allow_images(False)
    return connector


def _s3_compatible_connector(bucket: str, prefix: str) -> BlobStorageConnector:
    assert S3_ENDPOINT_URL is not None
    connector = BlobStorageConnector(
        bucket_type="s3_compatible",
        bucket_name=bucket,
        prefix=prefix,
        endpoint_url=S3_ENDPOINT_URL,
    )
    connector.size_threshold = SIZE_THRESHOLD
    connector.set_allow_images(False)

    # The test store is on a loopback or private address, which the default
    # level refuses.
    with patch(
        "onyx.connectors.outbound_http.get_security_settings",
        return_value=MagicMock(ssrf_protection_level=SSRFProtectionLevel.VALIDATE_LLM),
    ):
        connector.load_credentials(
            {
                "access_key_id": S3_AWS_ACCESS_KEY_ID,
                "secret_access_key": S3_AWS_SECRET_ACCESS_KEY,
            }
        )
    return connector


def _indexed_ids(connector: BlobStorageConnector) -> set[str]:
    return {
        doc.id
        for batch in connector.load_from_state()
        for doc in batch
        if isinstance(doc, Document)
    }


def test_prune_listing_matches_indexing_without_downloads(
    connector: BlobStorageConnector, bucket: str
) -> None:
    indexed = _indexed_ids(connector)
    assert indexed == {f"BlobType.S3:{bucket}:{key}" for key in INDEXABLE_KEYS}

    with patch.object(
        BlobStorageConnector,
        "_download_object",
        side_effect=AssertionError("pruning must not download objects"),
    ):
        result = extract_ids_from_runnable_connector(connector, callback=None)

    assert set(result.raw_id_to_parent) == indexed
    assert not {f"BlobType.S3:{bucket}:{key}" for key in SKIPPED_KEYS} & set(
        result.raw_id_to_parent
    )


def test_prune_keeps_objects_that_fail_to_download(
    connector: BlobStorageConnector, bucket: str
) -> None:
    """Indexing skips an object it cannot read; pruning must still list it, so
    one failed read never deletes an indexed document."""
    failing_key = INDEXABLE_KEYS[0]
    real_download = BlobStorageConnector._download_object

    def _download(self: BlobStorageConnector, key: str) -> bytes | None:
        if key == failing_key:
            raise ConnectionError("read timed out")
        return real_download(self, key)

    with patch.object(BlobStorageConnector, "_download_object", _download):
        assert f"BlobType.S3:{bucket}:{failing_key}" not in _indexed_ids(connector)
        result = extract_ids_from_runnable_connector(connector, callback=None)

    assert f"BlobType.S3:{bucket}:{failing_key}" in result.raw_id_to_parent


def test_stop_signal_aborts_the_listing(connector: BlobStorageConnector) -> None:
    """A partial listing would read as deleted objects, so it must raise."""
    with pytest.raises(RuntimeError, match="stop signal"):
        list(connector.retrieve_all_slim_docs(callback=_StopHeartbeat()))


def test_s3_compatible_store_is_indexed_and_listed_by_its_endpoint(bucket: str) -> None:
    """The client comes from the endpoint URL and the credential alone, and
    pruning lists the ids that indexing produced."""
    connector = _s3_compatible_connector(bucket, PREFIX)
    connector.validate_connector_settings()

    indexed = _indexed_ids(connector)
    assert len(indexed) == len(INDEXABLE_KEYS)
    for key in INDEXABLE_KEYS:
        assert any(doc_id.endswith(f"/{bucket}:{key}") for doc_id in indexed)
    result = extract_ids_from_runnable_connector(connector, callback=None)
    assert set(result.raw_id_to_parent) == indexed


def test_s3_compatible_store_keeps_awkward_key_names(bucket: str) -> None:
    """Each awkward key must list once and download as it was written."""
    connector = _s3_compatible_connector(bucket, "awkward/")

    listed = [
        obj["Key"] for objects in connector._iter_object_pages() for obj in objects
    ]
    assert sorted(listed) == sorted(AWKWARD_OBJECTS)
    for key, body in AWKWARD_OBJECTS.items():
        assert connector._download_object(key) == body


def test_list_objects_after_a_key_returns_the_rest(bucket: str) -> None:
    """A store without ListObjectsV2 paging is listed through ListObjects from
    the last listed key. Against a real store that must return what follows,
    with awkward keys among the markers."""
    connector = _s3_compatible_connector(bucket, "")

    listed = [obj for objects in connector._iter_object_pages() for obj in objects]
    assert len(listed) > len(AWKWARD_OBJECTS)
    for position in range(len(AWKWARD_OBJECTS)):
        rest = [
            obj["Key"]
            for objects in connector._iter_object_pages_after(listed[: position + 1])
            for obj in objects
        ]
        assert rest == [obj["Key"] for obj in listed[position + 1 :]]
