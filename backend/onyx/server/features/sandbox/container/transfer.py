"""Session saves of container sandboxes: the api_server streams the guest
daemon's CaptureSession archive into the file store, and a restore streams
it back into RestoreSession. No presigned URLs, so any file store works.
The archive format is the Firecracker one, encrypted the same way with a
new data key for each save, so a save restores on either backend."""

import hashlib
import tempfile
import uuid
from collections.abc import Callable
from typing import IO
from uuid import UUID

from onyx.configs.constants import FileOrigin
from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.microvm.archive_crypt import (
    ArchiveCryptError,
    decrypt_archive,
    encrypt_archive,
    new_data_key,
)
from onyx.microvm.daemon_client import SandboxDaemonClient
from onyx.microvm.models import DaemonCaptureSummary
from onyx.server.features.sandbox.firecracker.archive_cleanup import (
    delete_archive,
    schedule_archive_deletes,
)
from onyx.server.features.sandbox.firecracker.models import (
    CapturedArchive,
    SessionSave,
)
from onyx.server.features.sandbox.firecracker.session_saves import (
    ARCHIVE_DISPLAY_NAME,
    ARCHIVE_FILE_TYPE,
    UPLOAD_CLEANUP_DELAY_SECONDS,
    ArchiveStorage,
    SessionSaveCancelledError,
    SessionSaveError,
    SessionTransfer,
    unwrap_data_key,
    wrap_data_key,
)

# The spool keeps an archive in memory up to this size, then on disk.
_SPOOL_MEMORY_BYTES = 8 << 20


class FileStoreArchives(ArchiveStorage):
    """Session archives in the deployment file store, moved by the
    api_server."""

    def __init__(self, store: FileStore) -> None:
        self._store = store

    def save(self, data: IO[bytes], session_id: UUID) -> str:
        file_id = str(uuid.uuid4())
        schedule_archive_deletes(
            [file_id],
            delay_seconds=UPLOAD_CLEANUP_DELAY_SECONDS,
            session_id=session_id,
        )
        return self._store.save_file(
            content=data,
            display_name=ARCHIVE_DISPLAY_NAME,
            file_origin=FileOrigin.SANDBOX_SNAPSHOT,
            file_type=ARCHIVE_FILE_TYPE,
            file_id=file_id,
        )

    def open(self, file_id: str) -> IO[bytes]:
        return self._store.read_file(file_id, use_tempfile=True)

    def delete(self, file_id: str) -> None:
        delete_archive(
            lambda f: self._store.delete_file(f, error_on_missing=False), file_id
        )


def default_file_store_archives() -> FileStoreArchives:
    return FileStoreArchives(get_default_file_store())


class FileStoreSessionTransfer(SessionTransfer):
    def __init__(
        self, daemon: SandboxDaemonClient, archives: FileStoreArchives
    ) -> None:
        self._daemon = daemon
        self._archives = archives

    def capture(
        self,
        *,
        session_id: UUID,
        roots: list[str],
        exclude_names: list[str] | None = None,
        cancelled: Callable[[], bool] | None,
    ) -> CapturedArchive:
        digest = hashlib.sha256()
        summary: DaemonCaptureSummary | None = None
        with tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_BYTES) as spool:
            stream = self._daemon.capture_session(
                session_id=str(session_id), roots=roots, exclude_names=exclude_names
            )
            try:
                while True:
                    if cancelled is not None and cancelled():
                        raise SessionSaveCancelledError(
                            f"save of {session_id} cancelled"
                        )
                    chunk = next(stream)
                    digest.update(chunk)
                    spool.write(chunk)
            except StopIteration as end:
                summary = end.value
            finally:
                stream.close()
            size = spool.tell()
            if summary is None:
                raise RuntimeError("Bug: a capture ended without its summary")
            if summary.sha256 != digest.hexdigest() or summary.size_bytes != size:
                raise SessionSaveError(
                    f"the archive of session {session_id} does not match its summary"
                )
            spool.seek(0)
            data_key = new_data_key()
            with tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_BYTES) as sealed:
                encrypt_archive(spool, sealed, data_key)
                sealed.seek(0)
                sealed_sha256 = hashlib.file_digest(sealed, "sha256").hexdigest()
                sealed_size = sealed.tell()
                sealed.seek(0)
                file_id = self._archives.save(sealed, session_id)
        return CapturedArchive(
            file_id=file_id,
            size_bytes=sealed_size,
            sha256=sealed_sha256,
            roots=summary.roots,
            wrapped_data_key=wrap_data_key(data_key),
            plain_size_bytes=size,
            plain_sha256=summary.sha256,
        )

    def restore(self, *, session_id: UUID, save: SessionSave) -> None:
        if save.file_id is None:
            raise RuntimeError("Bug: a restore of a save without an archive")
        data = self._archives.open(save.file_id)
        size_bytes, sha256 = save.size_bytes, save.sha256
        try:
            if save.wrapped_data_key:
                encrypted = data
                data = tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_BYTES)
                try:
                    decrypt_archive(
                        encrypted,
                        data,
                        unwrap_data_key(save.wrapped_data_key).get_secret_value(),
                    )
                except ArchiveCryptError as e:
                    raise SessionSaveError(
                        f"the archive of session {session_id} does not open: {e}"
                    ) from e
                finally:
                    encrypted.close()
                data.seek(0)
                size_bytes, sha256 = save.plain_size_bytes, save.plain_sha256
            self._daemon.restore_session(
                session_id=str(session_id),
                data=data,
                size_bytes=size_bytes,
                sha256=sha256,
                roots=save.roots,
            )
        finally:
            data.close()
