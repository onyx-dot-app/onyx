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


def _restore(stored: bytes, save: SessionSave) -> tuple[bytes, dict]:
    archives = MagicMock()
    archives.open.return_value = io.BytesIO(stored)
    daemon = MagicMock()
    received: dict = {}

    def restore_session(*, data: IO[bytes], **kwargs: object) -> None:
        received["data"] = data.read()
        received.update(kwargs)

    daemon.restore_session.side_effect = restore_session
    FileStoreSessionTransfer(daemon, archives).restore(session_id=uuid4(), save=save)
    return received.pop("data"), received


def _save(stored: bytes, plain: bytes, key: bytes = KEY) -> SessionSave:
    return SessionSave(
        file_id="f",
        size_bytes=len(stored),
        sha256=hashlib.sha256(stored).hexdigest(),
        roots=["."],
        saved_at=0.0,
        wrapped_data_key=wrap_data_key(key),
        plain_size_bytes=len(plain),
        plain_sha256=hashlib.sha256(plain).hexdigest(),
    )


def test_a_container_restores_a_firecracker_save_as_plaintext() -> None:
    plain = b"zstd archive" * 10_000
    stored = seal(plain)

    data, sent = _restore(stored, _save(stored, plain))

    assert data == plain
    assert sent["size_bytes"] == len(plain)
    assert sent["sha256"] == hashlib.sha256(plain).hexdigest()


def test_a_save_that_does_not_open_fails_before_the_daemon() -> None:
    plain = b"archive"
    stored = seal(plain)
    with pytest.raises(SessionSaveError):
        _restore(stored, _save(stored, plain, key=bytes(32)))


def test_a_plaintext_save_restores_as_it_is() -> None:
    stored = b"plain archive"
    save = _save(stored, stored).model_copy(update={"wrapped_data_key": ""})

    data, sent = _restore(stored, save)

    assert data == stored
    assert sent["sha256"] == hashlib.sha256(stored).hexdigest()
