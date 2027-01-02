import contextlib
import contextvars
import threading
import time
from collections.abc import Callable, Generator, Iterable
from uuid import uuid4

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import (
    CACHE_TRANSIENT_ERRORS,
    CacheLockAcquisitionError,
    CacheLockLostError,
)
from onyx.utils.lease_heartbeat import LeaseHeartbeat
from onyx.utils.logger import setup_logger

logger = setup_logger()

_WRITE_LOCK_PREFIX = "document_index_write_lock"
_WRITE_LOCK_LEASE_S = 60
_WRITE_LOCK_RENEW_INTERVAL_S = 15
_WRITE_LOCK_WAIT_S = 90
_WRITE_LOCK_POLL_S = 0.2

_held_locks: contextvars.ContextVar[frozenset[tuple[str, str]]] = (
    contextvars.ContextVar("document_write_locks_held", default=frozenset())
)
# Confirms every lock that the context holds.
_confirm_held: contextvars.ContextVar[Callable[[], None] | None] = (
    contextvars.ContextVar("document_write_locks_confirm", default=None)
)
_check_before_writes: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "document_write_locks_check_before_writes", default=False
)


def confirm_document_write_locks() -> None:
    """Raise CacheLockLostError when a write lock of this context is gone. Does nothing
    unless a writer asked for it with `check_before_writes`. The document index calls
    it before it deletes or overwrites chunks: a worker that was frozen would replace
    those of the writer that took over."""
    confirm = _confirm_held.get()
    if _check_before_writes.get() and confirm is not None:
        confirm()


@contextlib.contextmanager
def document_write_lock(
    tenant_id: str,
    document_ids: Iterable[str],
    wait_s: float = _WRITE_LOCK_WAIT_S,
    *,
    check_before_writes: bool = False,
) -> Generator[Callable[[], None], None, None]:
    """Hold a write lock on each document until the block ends, so the writers
    of a document's chunks in the document index take turns. Each lock is a
    cache lease, so no database transaction has to stay open across the
    index I/O.

    Locks are taken in document id order, so two holders cannot deadlock. A
    background thread renews each lock from when it is taken. The block gets
    `confirm_held`, which renews every lock and raises CacheLockLostError when
    one is gone. Call it just before a commit of work the locks guard: a lock
    it renewed stays held for a whole lease. Raises CacheLockAcquisitionError
    when the locks are not all taken within `wait_s` in total.

    A nested call reuses the locks that its context already holds, so a
    holder can run a writer that takes the same documents' locks.

    With `check_before_writes` the document index also checks the locks before each
    group of chunks (`confirm_document_write_locks`), also those that this call reuses
    from its context. It costs one renewal for each document and group.
    """
    cache = get_cache_backend(tenant_id=tenant_id)
    token = uuid4().hex.encode()
    held_by_context = _held_locks.get()
    keys = [
        key
        for key in (
            f"{_WRITE_LOCK_PREFIX}:{document_id}"
            for document_id in sorted(set(document_ids))
        )
        if (tenant_id, key) not in held_by_context
    ]
    held: list[str] = []
    one_lost = threading.Event()
    renewing = threading.Lock()

    def renew_held() -> bool:
        # A lost lock does not stop the renewals: the write in flight still
        # needs the others.
        with renewing:
            renewed = [
                cache.renew_if_value(key, token, _WRITE_LOCK_LEASE_S)
                for key in tuple(held)
            ]
        if not all(renewed):
            one_lost.set()
        return True

    heartbeat = LeaseHeartbeat(
        name=f"document write locks of {len(keys)} documents",
        renew=renew_held,
        interval=_WRITE_LOCK_RENEW_INTERVAL_S,
        max_silence=_WRITE_LOCK_LEASE_S - _WRITE_LOCK_RENEW_INTERVAL_S,
        # No cap: a write in progress must keep its locks. A holder whose
        # thread hangs keeps them until its process exits.
        max_duration=None,
    )

    def confirm_held() -> None:
        renew_held()
        if one_lost.is_set() or heartbeat.is_lost():
            raise CacheLockLostError("A document write lock expired")

    confirm_outer = _confirm_held.get()

    def confirm_before_write() -> None:
        if confirm_outer is not None:
            confirm_outer()
        try:
            confirm_held()
        except CACHE_TRANSIENT_ERRORS:
            # No answer is not a lost lock. The commit still needs one. Until then
            # the time since the last renewal tells whether the lease can be over. A
            # cache that lost its keys and then does not answer can still let one
            # write through.
            if one_lost.is_set() or heartbeat.is_lost():
                raise CacheLockLostError("A document write lock expired") from None

    acquire_start = time.monotonic()
    try:
        with heartbeat:
            for key in keys:
                while not cache.set_if_absent(key, token, ex=_WRITE_LOCK_LEASE_S):
                    if one_lost.is_set() or heartbeat.is_lost():
                        raise CacheLockLostError(
                            "A document write lock expired while waiting for the others"
                        )
                    if time.monotonic() - acquire_start >= wait_s:
                        raise CacheLockAcquisitionError(
                            f"Timed out waiting for the write locks of documents: {keys}"
                        )
                    time.sleep(_WRITE_LOCK_POLL_S)
                held.append(key)
            # A lock taken early may have expired while the batch waited.
            confirm_held()
            context_token = _held_locks.set(
                held_by_context | {(tenant_id, key) for key in held}
            )
            confirm_token = _confirm_held.set(confirm_before_write)
            check_token = _check_before_writes.set(
                check_before_writes or _check_before_writes.get()
            )
            try:
                yield confirm_held
            finally:
                _check_before_writes.reset(check_token)
                _confirm_held.reset(confirm_token)
                _held_locks.reset(context_token)
    finally:
        for key in held:
            try:
                cache.delete_if_value(key, token)
            except CACHE_TRANSIENT_ERRORS:
                logger.warning(
                    "Could not release document write lock %s; it expires with its lease",
                    key,
                    exc_info=True,
                )
