"""Whether a person unsubscribed from the optional emails, in the workspace's
key-value store, and the per-person lock that its writers and the sent record
share."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from uuid import UUID

from onyx.cache.locks import cache_shared_lock
from onyx.configs.constants import KV_LIFECYCLE_EMAILS_OPT_OUT_KEY
from onyx.email.models import OptOut
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_LOCK_TIMEOUT_S = 5.0


def _opt_out_key(user_id: UUID) -> str:
    return KV_LIFECYCLE_EMAILS_OPT_OUT_KEY.format(user_id)


def load_opt_out(user_id: UUID, refresh_cache: bool = False) -> datetime | None:
    """When the person unsubscribed from the optional emails, or None."""
    try:
        stored = get_kv_store().load(_opt_out_key(user_id), refresh_cache=refresh_cache)
    except KvKeyNotFoundError:
        return None
    return OptOut.model_validate(stored).at


@contextmanager
def person_lock(user_id: UUID) -> Iterator[None]:
    """The person's email lock. The opt-out and the sent record share it."""
    with cache_shared_lock(
        lock_name=f"lifecycle_emails:{get_current_tenant_id()}:{user_id}",
        max_time_lock_held_s=_LOCK_TIMEOUT_S,
        wait_for_lock_s=_LOCK_TIMEOUT_S,
        logger=logger,
    ):
        yield


def opt_out(user_id: UUID, now: datetime) -> None:
    """Stops the person's optional emails. A second opt-out keeps the first
    time."""
    with person_lock(user_id):
        if load_opt_out(user_id, refresh_cache=True) is None:
            get_kv_store().store(
                _opt_out_key(user_id), OptOut(at=now).model_dump(mode="json")
            )
