"""S3BackedFileStore.delete_tenant_objects deletes page by page until its
deadline, and raises when the store refuses part of a page."""

import time
from unittest.mock import MagicMock, patch

import pytest

from onyx.file_store.file_store import S3BackedFileStore

_TENANT_ID = "tenant_i-0abc"
_NO_DEADLINE = float("inf")


def _store_with_pages(pages: list[list[str]]) -> tuple[S3BackedFileStore, MagicMock]:
    client = MagicMock()
    client.get_paginator.return_value.paginate.return_value = [
        {"Contents": [{"Key": key} for key in page]} if page else {} for page in pages
    ]
    client.delete_objects.return_value = {}
    with patch("onyx.file_store.file_store.build_s3_client", return_value=client):
        store = S3BackedFileStore(bucket_name="bucket", s3_prefix="onyx-files")
        store._get_s3_client()
    return store, client


def test_deletes_every_page_under_the_tenant_prefix() -> None:
    store, client = _store_with_pages([["a", "b"], [], ["c"]])

    assert store.delete_tenant_objects(_TENANT_ID, _NO_DEADLINE) == 3

    client.get_paginator.return_value.paginate.assert_called_once_with(
        Bucket="bucket", Prefix=f"onyx-files/{_TENANT_ID}/"
    )
    assert client.delete_objects.call_count == 2


def test_raises_when_the_store_refuses_part_of_a_page() -> None:
    store, client = _store_with_pages([["a", "b"]])
    client.delete_objects.return_value = {
        "Errors": [{"Key": "b", "Code": "AccessDenied"}]
    }

    with pytest.raises(RuntimeError, match="AccessDenied"):
        store.delete_tenant_objects(_TENANT_ID, _NO_DEADLINE)


def test_starts_no_page_after_the_deadline() -> None:
    store, client = _store_with_pages([["a", "b"]])

    assert store.delete_tenant_objects(_TENANT_ID, time.monotonic() - 1) == 0

    client.delete_objects.assert_not_called()
