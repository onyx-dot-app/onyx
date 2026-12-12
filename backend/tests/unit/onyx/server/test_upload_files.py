import io
import zipfile
from unittest.mock import MagicMock, patch
from zipfile import BadZipFile

import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers

from onyx.configs.constants import FileOrigin
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.documents.connector import upload_files


def _create_test_zip() -> bytes:
    """Create a simple in-memory zip file containing two text files."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("file1.txt", "hello")
        zf.writestr("file2.txt", "world")
    return buf.getvalue()


def _make_upload_file(content: bytes, filename: str, content_type: str) -> UploadFile:
    return UploadFile(
        file=io.BytesIO(content),
        filename=filename,
        headers=Headers({"content-type": content_type}),
    )


@patch("onyx.server.documents.connector.get_default_file_store")
def test_upload_zip_with_unzip_true_extracts_files(
    mock_get_store: MagicMock,
) -> None:
    """When unzip=True (default), a zip upload is extracted into individual files."""
    mock_store = MagicMock()
    mock_store.save_file.side_effect = lambda **kwargs: f"id-{kwargs['display_name']}"
    mock_get_store.return_value = mock_store

    zip_bytes = _create_test_zip()
    upload = _make_upload_file(zip_bytes, "test.zip", "application/zip")

    result = upload_files([upload], FileOrigin.CONNECTOR)

    assert len(result.file_paths) == 2
    assert "id-file1.txt" in result.file_paths
    assert "id-file2.txt" in result.file_paths
    assert "file1.txt" in result.file_names
    assert "file2.txt" in result.file_names


@patch("onyx.server.documents.connector.get_default_file_store")
def test_upload_zip_with_unzip_false_stores_zip_as_is(
    mock_get_store: MagicMock,
) -> None:
    """When unzip=False, the zip file is stored as-is without extraction."""
    mock_store = MagicMock()
    mock_store.save_file.return_value = "zip-file-id"
    mock_get_store.return_value = mock_store

    zip_bytes = _create_test_zip()
    upload = _make_upload_file(zip_bytes, "site_export.zip", "application/zip")

    result = upload_files([upload], FileOrigin.CONNECTOR, unzip=False)

    assert len(result.file_paths) == 1
    assert result.file_paths[0] == "zip-file-id"
    assert result.file_names == ["site_export.zip"]
    assert result.zip_metadata_file_id is None

    saved_content: io.BytesIO = mock_store.save_file.call_args[1]["content"]
    saved_content.seek(0)
    with zipfile.ZipFile(saved_content, "r") as zf:
        assert set(zf.namelist()) == {"file1.txt", "file2.txt"}


@patch("onyx.server.documents.connector.get_default_file_store")
def test_upload_invalid_zip_with_unzip_false_raises(
    mock_get_store: MagicMock,
) -> None:
    """An invalid zip is rejected even when unzip=False (validation still runs)."""
    mock_get_store.return_value = MagicMock()

    bad_zip = _make_upload_file(b"not a zip", "bad.zip", "application/zip")

    with pytest.raises(BadZipFile):
        upload_files([bad_zip], FileOrigin.CONNECTOR, unzip=False)


@patch("onyx.server.documents.connector.get_default_file_store")
def test_upload_multiple_zips_rejected_when_unzip_false(
    mock_get_store: MagicMock,
) -> None:
    """The seen_zip guard rejects a second zip even when unzip=False."""
    mock_store = MagicMock()
    mock_store.save_file.return_value = "zip-id"
    mock_get_store.return_value = mock_store

    zip_bytes = _create_test_zip()
    zip1 = _make_upload_file(zip_bytes, "a.zip", "application/zip")
    zip2 = _make_upload_file(zip_bytes, "b.zip", "application/zip")

    with pytest.raises(Exception, match="Only one zip file"):
        upload_files([zip1, zip2], FileOrigin.CONNECTOR, unzip=False)


# ---------------------------------------------------------------------------
# The playground's limit on one connector file
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _on_the_playground(monkeypatch: pytest.MonkeyPatch) -> None:
    """The size checks run on the playground only."""
    monkeypatch.setattr("onyx.server.documents.connector.IS_PLAYGROUND", True)


def _zip_of(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return buf.getvalue()


@patch("onyx.server.documents.connector.CONNECTOR_FILE_MAX_BYTES", 10)
@patch("onyx.server.documents.connector.get_default_file_store")
def test_a_connector_file_over_the_limit_is_refused_before_anything_is_saved(
    mock_get_store: MagicMock,
) -> None:
    small = _make_upload_file(b"ok", "small.txt", "text/plain")
    large = _make_upload_file(b"x" * 11, "large.txt", "text/plain")

    with pytest.raises(OnyxError) as raised:
        upload_files([small, large], FileOrigin.CONNECTOR_FILE_UPLOAD)

    assert raised.value.error_code == OnyxErrorCode.PAYLOAD_TOO_LARGE
    assert "large.txt" in raised.value.detail
    assert raised.value.extra == {"policy": "playground"}
    mock_get_store.return_value.save_file.assert_not_called()


@patch("onyx.server.documents.connector.CONNECTOR_FILE_MAX_BYTES", 10)
@patch("onyx.server.documents.connector.get_default_file_store")
def test_each_file_in_a_zip_counts_on_its_own(mock_get_store: MagicMock) -> None:
    upload = _make_upload_file(
        _zip_of({"a.txt": b"x" * 10, "big.txt": b"x" * 11}),
        "bundle.zip",
        "application/zip",
    )

    with pytest.raises(OnyxError) as raised:
        upload_files([upload], FileOrigin.CONNECTOR)

    assert "big.txt" in raised.value.detail
    mock_get_store.return_value.save_file.assert_not_called()


@patch("onyx.server.documents.connector.CONNECTOR_FILE_MAX_BYTES", 10)
@patch("onyx.server.documents.connector.get_default_file_store")
def test_files_at_the_limit_are_saved(mock_get_store: MagicMock) -> None:
    mock_get_store.return_value.save_file.side_effect = lambda **kwargs: (
        f"id-{kwargs['display_name']}"
    )
    upload = _make_upload_file(
        _zip_of({"a.txt": b"x" * 10, "b.txt": b"y" * 10}),
        "bundle.zip",
        "application/zip",
    )

    result = upload_files([upload], FileOrigin.CONNECTOR)

    assert sorted(result.file_names) == ["a.txt", "b.txt"]


@patch("onyx.server.documents.connector.CONNECTOR_FILE_MAX_BYTES", 10)
@patch("onyx.server.documents.connector.get_default_file_store")
def test_chat_files_are_not_held_to_the_connector_limit(
    mock_get_store: MagicMock,
) -> None:
    mock_get_store.return_value.save_file.return_value = "id"
    upload = _make_upload_file(b"x" * 11, "notes.txt", "text/plain")

    result = upload_files([upload], FileOrigin.USER_FILE)

    assert result.file_paths == ["id"]


@patch("onyx.server.documents.connector.CONNECTOR_FILE_MAX_BYTES", None)
@patch("onyx.server.documents.connector.get_default_file_store")
def test_no_limit_off_the_playground(mock_get_store: MagicMock) -> None:
    mock_get_store.return_value.save_file.return_value = "id"
    upload = _make_upload_file(b"x" * 11, "large.txt", "text/plain")

    assert upload_files([upload], FileOrigin.CONNECTOR).file_paths == ["id"]


@patch("onyx.server.documents.connector.CONNECTOR_FILE_MAX_BYTES", 10)
@patch("onyx.server.documents.connector.get_default_file_store")
def test_the_zip_metadata_file_counts_too(mock_get_store: MagicMock) -> None:
    """Its name starts with a dot, but it is saved, so it is held to the limit."""
    upload = _make_upload_file(
        _zip_of({".onyx_metadata.json": b"[" + b" " * 10 + b"]", "a.txt": b"x"}),
        "bundle.zip",
        "application/zip",
    )

    with pytest.raises(OnyxError) as raised:
        upload_files([upload], FileOrigin.CONNECTOR)

    assert ".onyx_metadata.json" in raised.value.detail
    mock_get_store.return_value.save_file.assert_not_called()


# ---------------------------------------------------------------------------
# The playground's storage limit
# ---------------------------------------------------------------------------


@patch("onyx.server.documents.connector.check_storage_limit")
@patch("onyx.server.documents.connector.get_default_file_store")
def test_the_upload_is_checked_for_the_bytes_it_stores(
    mock_get_store: MagicMock, check: MagicMock
) -> None:
    """With unzip, the files inside the zip; the zip itself is not stored."""
    mock_get_store.return_value.save_file.return_value = "id"
    upload = _make_upload_file(
        _zip_of({"a.txt": b"x" * 10, "b.txt": b"y" * 5}),
        "bundle.zip",
        "application/zip",
    )
    plain = _make_upload_file(b"z" * 7, "c.txt", "text/plain")

    upload_files([upload, plain], FileOrigin.CONNECTOR)

    assert check.call_args.args[1] == 10 + 5 + 7


@patch("onyx.server.documents.connector.check_storage_limit")
@patch("onyx.server.documents.connector.get_default_file_store")
def test_the_zip_metadata_file_is_not_charged(
    mock_get_store: MagicMock, check: MagicMock
) -> None:
    """The storage count does not see it, so the check leaves it out."""
    mock_get_store.return_value.save_file.return_value = "id"
    upload = _make_upload_file(
        _zip_of({".onyx_metadata.json": b"[" + b" " * 28 + b"]", "a.txt": b"x" * 10}),
        "bundle.zip",
        "application/zip",
    )

    upload_files([upload], FileOrigin.CONNECTOR)

    assert check.call_args.args[1] == 10


@patch("onyx.server.documents.connector.check_storage_limit")
@patch("onyx.server.documents.connector.get_default_file_store")
def test_a_plain_file_named_like_the_metadata_is_charged(
    mock_get_store: MagicMock, check: MagicMock
) -> None:
    """Only the metadata entry inside a zip goes uncharged."""
    mock_get_store.return_value.save_file.return_value = "id"
    upload = _make_upload_file(b"x" * 10, ".onyx_metadata.json", "application/json")

    upload_files([upload], FileOrigin.CONNECTOR_FILE_UPLOAD)

    assert check.call_args.args[1] == 10


@patch("onyx.server.documents.connector.check_storage_limit")
@patch("onyx.server.documents.connector.get_default_file_store")
def test_a_repeated_zip_entry_name_is_charged_as_extracted(
    mock_get_store: MagicMock, check: MagicMock
) -> None:
    """Extraction saves the last entry of a repeated name each time the name
    is listed, so the check charges that."""
    saved: list[int] = []
    mock_get_store.return_value.save_file.side_effect = lambda **kwargs: (
        saved.append(len(kwargs["content"].getvalue())) or "id"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.txt", b"x")
        zf.writestr("a.txt", b"y" * 100)
    upload = _make_upload_file(buf.getvalue(), "bundle.zip", "application/zip")

    upload_files([upload], FileOrigin.CONNECTOR)

    assert check.call_args.args[1] == sum(saved) == 200


@patch(
    "onyx.server.documents.connector.check_storage_limit",
    side_effect=OnyxError(OnyxErrorCode.RATE_LIMITED, "full"),
)
@patch("onyx.server.documents.connector.get_default_file_store")
def test_a_refused_upload_saves_nothing(
    mock_get_store: MagicMock,
    _check: MagicMock,
) -> None:
    upload = _make_upload_file(b"x", "a.txt", "text/plain")

    with pytest.raises(OnyxError):
        upload_files([upload], FileOrigin.USER_FILE)

    mock_get_store.return_value.save_file.assert_not_called()


@patch("onyx.server.documents.connector.get_default_file_store")
def test_a_failed_upload_deletes_what_it_saved(mock_get_store: MagicMock) -> None:
    """The caller never learns the ids of a failed upload's files, and they
    would count toward the storage limit."""
    store = mock_get_store.return_value
    store.save_file.side_effect = ["id-a", RuntimeError("store down")]
    upload = _make_upload_file(
        _zip_of({"a.txt": b"x", "b.txt": b"y"}), "bundle.zip", "application/zip"
    )

    with pytest.raises(RuntimeError):
        upload_files([upload], FileOrigin.CONNECTOR)

    store.delete_file.assert_called_once_with("id-a", error_on_missing=False)


@patch("onyx.server.documents.connector.IS_PLAYGROUND", False)
@patch("onyx.server.documents.connector.check_storage_limit")
@patch("onyx.server.documents.connector.get_default_file_store")
def test_off_the_playground_no_size_is_checked(
    mock_get_store: MagicMock, check: MagicMock
) -> None:
    mock_get_store.return_value.save_file.return_value = "id"
    upload = _make_upload_file(b"x" * 11, "large.txt", "text/plain")

    assert upload_files([upload], FileOrigin.CONNECTOR).file_paths == ["id"]
    check.assert_not_called()


def test_a_playground_validation_limit_carries_the_policy() -> None:
    from onyx.connectors.exceptions import (
        ConnectorValidationError,
        PlaygroundLimitValidationError,
    )
    from onyx.server.documents.connector import _validation_failed

    limit = _validation_failed(PlaygroundLimitValidationError("too many pages"))
    other = _validation_failed(ConnectorValidationError("bad token"))

    assert limit.extra == {"policy": "playground"}
    assert other.extra is None
    assert limit.error_code == other.error_code
