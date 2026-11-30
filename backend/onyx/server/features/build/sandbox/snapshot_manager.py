"""Deletion of the sandbox snapshot blobs that Craft stored in the file store.

Craft no longer writes these blobs. User deletion still removes the blobs
that earlier releases stored.
"""

from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.utils.logger import setup_logger

logger = setup_logger()

# File type of the stored snapshot archives.
SNAPSHOT_FILE_TYPE = "application/gzip"
_OPENCODE_HISTORY_FILE_NAME = "opencode-history.tar.gz"


class SnapshotManager:
    """Deletes stored sandbox snapshot blobs."""

    def __init__(self, file_store: FileStore) -> None:
        self._file_store = file_store

    @staticmethod
    def opencode_history_storage_path(tenant_id: str, sandbox_id: str) -> str:
        return (
            f"sandbox-snapshots/{tenant_id}/{sandbox_id}/{_OPENCODE_HISTORY_FILE_NAME}"
        )

    def delete_snapshot(self, storage_path: str) -> None:
        """Delete a snapshot's blob from the file store.

        Idempotent: a missing blob is treated as already deleted, so a caller
        that retries after a partial failure can still drop its DB row.

        Raises:
            RuntimeError: If deletion fails for a reason other than the blob
                already being gone.
        """
        try:
            self._file_store.delete_file(storage_path, error_on_missing=False)
            logger.info("Deleted snapshot: %s", storage_path)
        except Exception as e:
            logger.warning("Failed to delete snapshot %s: %s", storage_path, e)
            raise RuntimeError(f"Failed to delete snapshot: {e}") from e


def delete_sandbox_blobs_best_effort(storage_paths: list[str]) -> None:
    """Delete snapshot blobs; log failures instead of raising."""
    if not storage_paths:
        return
    try:
        snapshot_manager = SnapshotManager(get_default_file_store())
    except Exception:
        logger.warning(
            "Failed to open the file store; %d sandbox blobs not deleted",
            len(storage_paths),
            exc_info=True,
        )
        return
    for storage_path in storage_paths:
        try:
            snapshot_manager.delete_snapshot(storage_path)
        except Exception:
            logger.warning(
                "Failed to delete sandbox blob %s", storage_path, exc_info=True
            )
