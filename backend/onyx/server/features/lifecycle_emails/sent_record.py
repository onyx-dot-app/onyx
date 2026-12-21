"""The record of the lifecycle emails sent to one person, and whether they
unsubscribed, in the workspace's key-value store."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from uuid import UUID

from onyx.cache.locks import cache_shared_lock
from onyx.configs.constants import (
    KV_LIFECYCLE_EMAILS_KEY,
    KV_LIFECYCLE_EMAILS_OPT_OUT_KEY,
)
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.server.features.lifecycle_emails.models import (
    ClaimResult,
    OptOut,
    SentRecord,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_LOCK_TIMEOUT_S = 5.0


def _key(user_id: UUID) -> str:
    return KV_LIFECYCLE_EMAILS_KEY.format(user_id)


def _opt_out_key(user_id: UUID) -> str:
    return KV_LIFECYCLE_EMAILS_OPT_OUT_KEY.format(user_id)


def load_sent_record(user_id: UUID, refresh_cache: bool = False) -> SentRecord:
    try:
        stored = get_kv_store().load(_key(user_id), refresh_cache=refresh_cache)
    except KvKeyNotFoundError:
        return SentRecord()
    return SentRecord.model_validate(stored)


def load_opt_out(user_id: UUID, refresh_cache: bool = False) -> datetime | None:
    """When the person unsubscribed from the optional emails, or None."""
    try:
        stored = get_kv_store().load(_opt_out_key(user_id), refresh_cache=refresh_cache)
    except KvKeyNotFoundError:
        return None
    return OptOut.model_validate(stored).at


@contextmanager
def _locked(user_id: UUID) -> Iterator[None]:
    with cache_shared_lock(
        lock_name=f"lifecycle_emails:{get_current_tenant_id()}:{user_id}",
        max_time_lock_held_s=_LOCK_TIMEOUT_S,
        wait_for_lock_s=_LOCK_TIMEOUT_S,
        logger=logger,
    ):
        yield


def _change(user_id: UUID, change: Callable[[SentRecord], SentRecord]) -> SentRecord:
    """Applies ``change`` under the person's lock and stores the result when it
    differs. Writers read Postgres, not the cache, so a stale cached record
    never overwrites a newer one."""
    with _locked(user_id):
        record = load_sent_record(user_id, refresh_cache=True)
        changed = change(record)
        if changed != record:
            get_kv_store().store(_key(user_id), changed.model_dump(mode="json"))
        return changed


def claim(
    user_id: UUID,
    key: str,
    now: datetime,
    min_gap: timedelta,
    *,
    optional: bool = False,
) -> ClaimResult:
    """Records ``key`` as sent at ``now`` before the send, so it goes once.
    Refuses, and says why, when it was sent already, when ``optional`` and the
    person has unsubscribed, or when any email went out less than ``min_gap``
    ago, all read under the person's lock."""

    result = ClaimResult.CLAIMED

    def take(record: SentRecord) -> SentRecord:
        nonlocal result
        last = record.last_sent_at()
        if key in record.sent:
            result = ClaimResult.SENT_ALREADY
        elif optional and load_opt_out(user_id, refresh_cache=True) is not None:
            result = ClaimResult.OPTED_OUT
        elif last is not None and now - last < min_gap:
            result = ClaimResult.TOO_SOON
        else:
            return record.model_copy(update={"sent": {**record.sent, key: [now]}})
        return record

    _change(user_id, take)
    return result


def release(user_id: UUID, key: str) -> None:
    """Undoes a claim after a failed send, so a later run can try again. The
    stored next checks go too, since a run that overlapped may have counted
    the claim as sent."""
    _change(
        user_id,
        lambda record: record.model_copy(
            update={
                "sent": {k: v for k, v in record.sent.items() if k != key},
                "next_checks": {},
            }
        ),
    )


def store_next_check(
    user_id: UUID,
    check_key: str,
    next_check: Callable[[SentRecord], datetime | None],
    now: datetime,
) -> None:
    """Stores when to look at a sequence again, under its ``check_key``, worked
    out from the record as stored; None means nothing is left in it. A
    sequence that stays due keeps its stored time, so a run that sends
    nothing writes nothing."""

    def update(record: SentRecord) -> SentRecord:
        at = next_check(record)
        if at is not None and at <= now and record.due(check_key, now):
            return record
        return record.model_copy(
            update={"next_checks": {**record.next_checks, check_key: at}}
        )

    _change(user_id, update)


def opt_out(user_id: UUID, now: datetime) -> None:
    """Stops the person's optional emails. A second opt-out keeps the first
    time."""
    with _locked(user_id):
        if load_opt_out(user_id, refresh_cache=True) is None:
            get_kv_store().store(
                _opt_out_key(user_id), OptOut(at=now).model_dump(mode="json")
            )
