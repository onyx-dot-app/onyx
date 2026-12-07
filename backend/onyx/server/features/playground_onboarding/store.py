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


def _record_lock() -> AbstractContextManager[None]:
    """Held around each read-change-store, so two tabs cannot drop each other's
    answers. Writers read Postgres, not the cache: an unlocked reader can refill
    the cache with an older value after a locked writer has saved."""
    return cache_shared_lock(
        lock_name=f"playground_onboarding:{get_current_tenant_id()}",
        max_time_lock_held_s=_LOCK_TIMEOUT_S,
        wait_for_lock_s=_LOCK_TIMEOUT_S,
        logger=logger,
    )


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


def save_company_lookup(company: CompanyInfo | None) -> PlaygroundOnboarding:
    """Stores the lookup result once. A later result is dropped, so the first
    answer the creator saw stays."""
    return _change(
        lambda record: (
            record
            if record.lookup_done
            else record.model_copy(update={"company": company, "lookup_done": True})
        )
    )
