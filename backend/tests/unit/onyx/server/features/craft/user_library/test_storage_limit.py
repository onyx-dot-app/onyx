"""Unit tests for the playground's storage limit on Craft library uploads."""

import asyncio
import io
import zipfile
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.build.user_library import api

_API = "onyx.server.features.build.user_library.api"


def _upload(content: bytes, filename: str) -> UploadFile:
    return UploadFile(
        file=io.BytesIO(content),
        filename=filename,
        size=len(content),
        headers=Headers({"content-type": "text/plain"}),
    )


def _zip_of(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return buf.getvalue()


@pytest.fixture
def library() -> Iterator[MagicMock]:
    """The routes' writes, stubbed; ``store_user_file`` records the saves."""
    with (
        patch(f"{_API}.get_user_storage_bytes", return_value=0),
        patch(f"{_API}.get_or_create_craft_connector", return_value=(1, 2)),
        patch(f"{_API}.update_connector_credential_pair"),
        patch(f"{_API}.cleanup_old_blobs"),
        patch(f"{_API}.create_directory_record"),
        patch(f"{_API}.sync_user_library_to_active_sandboxes"),
        patch(f"{_API}.store_user_file", return_value=("doc", "file", None)) as store,
    ):
        yield store


def test_the_upload_is_checked_for_its_bytes(library: MagicMock) -> None:
    with patch(f"{_API}.check_storage_limit") as check:
        asyncio.run(
            api.upload_files(
                files=[_upload(b"x" * 10, "a.txt"), _upload(b"y" * 5, "b.txt")],
                path="/",
                user=MagicMock(),
                db_session=MagicMock(),
            )
        )
    assert check.call_args.args[1] == 15
    assert library.call_count == 2


def test_a_refused_upload_saves_nothing(library: MagicMock) -> None:
    with (
        patch(
            f"{_API}.check_storage_limit",
            side_effect=OnyxError(OnyxErrorCode.RATE_LIMITED, "full"),
        ),
        pytest.raises(OnyxError),
    ):
        asyncio.run(
            api.upload_files(
                files=[_upload(b"x", "a.txt")],
                path="/",
                user=MagicMock(),
                db_session=MagicMock(),
            )
        )
    library.assert_not_called()


def test_a_refused_zip_saves_nothing(library: MagicMock) -> None:
    content = _zip_of({"docs/a.txt": b"x" * 10})
    with (
        patch(
            f"{_API}.check_storage_limit",
            side_effect=OnyxError(OnyxErrorCode.RATE_LIMITED, "full"),
        ) as check,
        pytest.raises(OnyxError),
    ):
        asyncio.run(
            api.upload_zip(
                file=_upload(content, "docs.zip"),
                path="/",
                user=MagicMock(),
                db_session=MagicMock(),
            )
        )
    assert check.call_args.args[1] == 10
    library.assert_not_called()


def test_a_zip_counts_the_entries_the_extraction_keeps() -> None:
    content = _zip_of(
        {
            "docs/a.txt": b"x" * 10,
            "docs/.hidden": b"x" * 100,
            "__MACOSX/docs/._a.txt": b"x" * 1000,
        }
    )
    assert api._declared_zip_bytes(content) == 10


def test_a_zip_leaves_out_entries_too_large_to_extract() -> None:
    content = _zip_of({"docs/a.txt": b"x" * 10, "docs/big.bin": b"x" * 50})
    with patch(f"{_API}.USER_LIBRARY_MAX_FILE_SIZE_BYTES", 20):
        assert api._declared_zip_bytes(content) == 10


def test_bytes_that_are_not_a_zip_count_zero() -> None:
    assert api._declared_zip_bytes(b"not a zip") == 0
