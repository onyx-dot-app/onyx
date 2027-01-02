"""Each page load needs the company logo. The file storage gets one read for each
stored version, and the other threads stay free when the storage hangs."""

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from typing import IO, Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from ee.onyx.server.enterprise_settings import api, store
from onyx.configs.constants import FileOrigin
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

_REQUESTS = 6
# The file store reads the media type from the first bytes.
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_FIRST_LOGO = _PNG_SIGNATURE + b"first"
_SECOND_LOGO = _PNG_SIGNATURE + b"second"


@pytest.fixture
def logo_id(
    db_session: None,  # noqa: ARG001
    tenant_context: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[str]:
    file_id = f"test_logo_{uuid4().hex}"
    monkeypatch.setattr(api, "get_logo_filename", lambda: file_id)
    file_store = get_default_file_store()
    file_store.initialize()
    yield file_id
    file_store.delete_file(file_id, error_on_missing=False)


def _save(file_id: str, content: bytes) -> None:
    """Saves as another process does: nothing in this one learns about it."""
    get_default_file_store().save_file(
        content=BytesIO(content),
        display_name="logo.png",
        file_origin=FileOrigin.OTHER,
        file_type="image/png",
        file_id=file_id,
    )


def _load_page() -> bytes:
    return bytes(api.fetch_logo_helper(MagicMock()).body)


def _count_storage_reads(
    monkeypatch: pytest.MonkeyPatch, storage_answers: threading.Event | None = None
) -> list[str]:
    file_store_class = type(get_default_file_store())
    read_file = file_store_class.read_file
    reads: list[str] = []

    def counted(self: Any, file_id: str, *args: Any, **kwargs: Any) -> IO[bytes]:
        reads.append(file_id)
        if storage_answers is not None and len(reads) == 1:
            storage_answers.wait(timeout=30)
        return read_file(self, file_id, *args, **kwargs)

    monkeypatch.setattr(file_store_class, "read_file", counted)
    return reads


def test_page_loads_read_the_storage_once_for_each_version(
    logo_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _count_storage_reads(monkeypatch)

    _save(logo_id, _FIRST_LOGO)
    assert [_load_page() for _ in range(3)] == [_FIRST_LOGO] * 3
    assert len(reads) == 1

    _save(logo_id, _SECOND_LOGO)
    assert [_load_page() for _ in range(3)] == [_SECOND_LOGO] * 3
    assert len(reads) == 2

    get_default_file_store().delete_file(logo_id)
    with pytest.raises(OnyxError):
        _load_page()


def test_a_storage_that_hangs_holds_one_thread(
    logo_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "_LOGO_READ_WAIT_SECONDS", 0.05, raising=False)
    storage_answers = threading.Event()
    reads = _count_storage_reads(monkeypatch, storage_answers=storage_answers)
    _save(logo_id, _FIRST_LOGO)
    tenant_id = CURRENT_TENANT_ID_CONTEXTVAR.get()
    others_ended = threading.Semaphore(0)

    def load_page() -> bytes | None:
        CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
        try:
            return _load_page()
        except OnyxError:
            others_ended.release()
            return None

    with ThreadPoolExecutor(max_workers=_REQUESTS) as threads:
        pages = [threads.submit(load_page) for _ in range(_REQUESTS)]
        try:
            for _ in range(_REQUESTS - 1):
                assert others_ended.acquire(timeout=5), "waits for the storage"
            assert len(reads) == 1

            _save(logo_id, _SECOND_LOGO)
            assert _load_page() == _SECOND_LOGO, "waits for the read of the old logo"
        finally:
            storage_answers.set()
        results = [page.result() for page in pages]

    assert results.count(None) == _REQUESTS - 1
    assert _load_page() == _SECOND_LOGO
    assert len(reads) == 2, "the old logo replaced the new one in memory"
