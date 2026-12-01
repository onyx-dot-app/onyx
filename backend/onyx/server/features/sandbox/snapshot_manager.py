"""Deletion of the sandbox snapshot blobs that Craft stored in the file store.

Craft no longer writes these blobs. User deletion still removes the blobs
that earlier releases stored. Every blob of a sandbox is under
`sandbox_blob_prefix`.
"""

from onyx.file_store.file_store import get_default_file_store
from onyx.utils.logger import setup_logger

logger = setup_logger()

# File type of the stored snapshot archives.
SNAPSHOT_FILE_TYPE = "application/gzip"


def sandbox_blob_prefix(tenant_id: str, sandbox_id: str) -> str:
    """File store prefix of the snapshot and opencode history blobs of a
    sandbox."""
    return f"sandbox-snapshots/{tenant_id}/{sandbox_id}/"


def delete_sandbox_blobs_best_effort(prefixes: list[str]) -> None:
    """Delete every blob under each prefix; log failures instead of raising.
    A missing blob counts as deleted."""
    if not prefixes:
        return
    try:
        file_store = get_default_file_store()
    except Exception:
        logger.warning(
            "Failed to open the file store; sandbox blobs under %d prefixes "
            "not deleted",
            len(prefixes),
            exc_info=True,
        )
        return
    for prefix in prefixes:
        try:
            records = file_store.list_files_by_prefix(prefix)
        except Exception:
            logger.warning(
                "Failed to list sandbox blobs under %s", prefix, exc_info=True
            )
            continue
        for record in records:
            try:
                file_store.delete_file(record.file_id, error_on_missing=False)
            except Exception:
                logger.warning(
                    "Failed to delete sandbox blob %s", record.file_id, exc_info=True
                )
