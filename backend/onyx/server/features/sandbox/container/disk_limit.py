"""Disk-limit enforcement of the harness container sweep.

A Docker daemon with a storage quota stops a sandbox at its limit. Without
one, the sweep sees the writable-layer size and deletes a sandbox above the
limit. The sandbox then starts again on its next call, like an evicted pod.
"""

from onyx.server.features.sandbox.container.models import RuntimeContainer
from onyx.server.features.sandbox.container.runtime import ContainerRuntime
from onyx.utils.logger import setup_logger

logger = setup_logger()


def delete_if_over_disk_limit(
    runtime: ContainerRuntime, found: RuntimeContainer
) -> bool:
    """Delete a container whose writable layer passed the runtime's disk
    limit; True when it did. A failed delete leaves it for the next sweep."""
    if not found.disk_limit_exceeded:
        return False
    logger.error(
        "sandbox_container_disk_limit_exceeded name=%s size_bytes=%s",
        found.name,
        found.size_rw,
    )
    try:
        runtime.delete(found.name)
    except Exception:
        logger.warning(
            "sandbox_container_disk_limit_delete_failed name=%s",
            found.name,
            exc_info=True,
        )
    return True
