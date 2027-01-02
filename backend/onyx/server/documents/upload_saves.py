"""Stores the files of one upload side by side."""

from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_for_futures
from contextvars import copy_context
from typing import NamedTuple

from onyx.file_store.file_store import RecordSlotClosedError

_HELPER_THREADS = 8
# A save reads the whole file into memory. Helpers take only files up to this
# size, so all of them together hold at most 64 MB. The request thread stores
# the larger files one at a time.
_HELPER_MAX_FILE_BYTES = 8 * 1024 * 1024

# Shared by every upload of the process.
_helpers = ThreadPoolExecutor(_HELPER_THREADS, thread_name_prefix="upload-save")


class UploadSave(NamedTuple):
    size: int
    run: Callable[[], None]


def run_upload_saves(saves: Sequence[UploadSave]) -> None:
    """Runs each save once, on the calling thread and on the helper threads
    that are free. The calling thread never waits for a busy helper to start,
    so an upload is not slower while another one uses all of them. After a
    failure no further save starts. Returns or raises only when no save runs
    any more, so the caller can delete what was stored."""
    small = deque(save for save in saves if save.size <= _HELPER_MAX_FILE_BYTES)
    large = deque(save for save in saves if save.size > _HELPER_MAX_FILE_BYTES)

    errors: list[BaseException] = []

    def run_from(pending: deque[UploadSave]) -> None:
        while True:
            try:
                save = pending.popleft()
            except IndexError:
                return
            try:
                save.run()
            except BaseException as error:
                small.clear()
                large.clear()
                errors.append(error)
                return

    # The calling thread takes one save itself.
    helper_count = min(_HELPER_THREADS, len(small) - (0 if large else 1))
    futures = [
        _helpers.submit(copy_context().run, run_from, small)
        for _ in range(helper_count)
    ]
    run_from(large)
    run_from(small)
    # `wait` does not see a cancelled future as done before its helper is free.
    wait_for_futures([future for future in futures if not future.cancel()])

    if errors:
        # A save that gave up because of another one does not name the cause.
        raise next(
            (e for e in errors if not isinstance(e, RecordSlotClosedError)), errors[0]
        )
