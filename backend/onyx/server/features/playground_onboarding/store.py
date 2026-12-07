from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from uuid import UUID

from onyx.cache.locks import cache_shared_lock
from onyx.configs.constants import KV_PLAYGROUND_ONBOARDING_KEY
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.server.features.playground_onboarding.models import (
    CompanyInfo,
    OnboardingStep,
    OnboardingUpdate,
    PlaygroundOnboarding,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

_LOCK_TIMEOUT_S = 5.0
# Covers the control plane's 5 s answer time.
_LOOKUP_LOCK_TIMEOUT_S = 10.0


def load_onboarding(refresh_cache: bool = False) -> PlaygroundOnboarding | None:
    """The workspace's record, or None when onboarding never started for it."""
    try:
        stored = get_kv_store().load(
            KV_PLAYGROUND_ONBOARDING_KEY, refresh_cache=refresh_cache
        )
    except KvKeyNotFoundError:
        return None
    return PlaygroundOnboarding.model_validate(stored)


def _save(record: PlaygroundOnboarding) -> None:
    get_kv_store().store(KV_PLAYGROUND_ONBOARDING_KEY, record.model_dump(mode="json"))


def _lock(name: str, timeout_s: float) -> AbstractContextManager[None]:
    return cache_shared_lock(
        lock_name=f"{name}:{get_current_tenant_id()}",
        max_time_lock_held_s=timeout_s,
        wait_for_lock_s=timeout_s,
        logger=logger,
    )


def _record_lock() -> AbstractContextManager[None]:
    """Held around each read-change-store, so two tabs cannot drop each other's
    answers. Writers read Postgres, not the cache: an unlocked reader can refill
    the cache with an older value after a locked writer has saved."""
    return _lock("playground_onboarding", _LOCK_TIMEOUT_S)


def read_onboarding() -> PlaygroundOnboarding | None:
    """The committed record, read under the writer lock: an unlocked read that
    misses the cache could refill it with a record a writer just replaced."""
    with _record_lock():
        return load_onboarding(refresh_cache=True)


def _change(
    change: Callable[[PlaygroundOnboarding], PlaygroundOnboarding],
) -> PlaygroundOnboarding:
    """Applies `change` and stores the result when it differs."""
    with _record_lock():
        record = load_onboarding(refresh_cache=True)
        if record is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "No onboarding for this workspace")
        changed = change(record)
        if changed != record:
            _save(changed)
        return changed


def seed_onboarding(owner_user_id: UUID) -> None:
    """Starts onboarding for the workspace creator. Keeps an existing record.
    No lock: it runs once, at the first sign-up, before any other writer."""
    if load_onboarding(refresh_cache=True) is None:
        _save(PlaygroundOnboarding(owner_user_id=owner_user_id))


def update_onboarding(update: OnboardingUpdate) -> PlaygroundOnboarding:
    """Applies the fields the update sets."""

    def apply(record: PlaygroundOnboarding) -> PlaygroundOnboarding:
        changed = PlaygroundOnboarding.model_validate(
            record.model_dump() | update.model_dump(exclude_none=True)
        )
        if changed.step == OnboardingStep.DONE and changed.completed_at is None:
            changed.completed_at = datetime.now(UTC)
        return changed

    return _change(apply)


def lookup_company_once(
    lookup: Callable[[], CompanyInfo | None],
) -> PlaygroundOnboarding:
    """Runs `lookup` once per workspace and stores its result. A separate lock
    holds concurrent lookups back without blocking answer updates."""
    with _lock("playground_onboarding_lookup", _LOOKUP_LOCK_TIMEOUT_S):
        record = read_onboarding()
        if record is not None and record.lookup_done:
            return record
        company = lookup()
        # Rechecked here too: if this lock lapsed, an earlier answer stays.
        return _change(
            lambda current: (
                current
                if current.lookup_done
                else current.model_copy(
                    update={"company": company, "lookup_done": True}
                )
            )
        )
