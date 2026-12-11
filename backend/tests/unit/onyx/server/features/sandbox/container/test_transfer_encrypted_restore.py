import hashlib
import io
from typing import IO
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.server.features.sandbox.container.transfer import FileStoreSessionTransfer
from onyx.server.features.sandbox.firecracker.models import SessionSave
from onyx.server.features.sandbox.firecracker.session_saves import (
    SessionSaveError,
    wrap_data_key,
)
from tests.unit.onyx.microvm.test_archive_crypt import KEY, seal

PLAIN = b"zstd archive" * 10_000


def _restore(stored: bytes, wrapped_key: str) -> dict:
    archives = MagicMock()
    archives.open.return_value = io.BytesIO(stored)
    daemon = MagicMock()
    received: dict = {}

    def restore_session(*, data: IO[bytes], **kwargs: object) -> None:
        received.update(kwargs, data=data.read())

    daemon.restore_session.side_effect = restore_session
    save = SessionSave(
        file_id="f",
        size_bytes=len(stored),
        sha256=hashlib.sha256(stored).hexdigest(),
        roots=["."],
        saved_at=0.0,
        wrapped_data_key=wrapped_key,
        plain_size_bytes=len(PLAIN),
        plain_sha256=hashlib.sha256(PLAIN).hexdigest(),
    )
    FileStoreSessionTransfer(daemon, archives).restore(session_id=uuid4(), save=save)
    return received


@pytest.mark.parametrize("encrypted", [True, False])
def test_a_container_restores_a_save_as_plaintext(encrypted: bool) -> None:
    stored = seal(PLAIN) if encrypted else PLAIN
    sent = _restore(stored, wrap_data_key(KEY) if encrypted else "")
    assert sent["data"] == PLAIN
    assert sent["size_bytes"] == len(PLAIN)
    assert sent["sha256"] == hashlib.sha256(PLAIN).hexdigest()


def test_a_save_that_does_not_open_fails_before_the_daemon() -> None:
    with pytest.raises(SessionSaveError):
        _restore(seal(PLAIN), wrap_data_key(bytes(32)))
