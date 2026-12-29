from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import timedelta

from onyx.cache.factory import get_cache_backend
from onyx.cache.locks import cache_shared_lock
from onyx.configs.app_configs import (
    DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB,
    DISABLE_USER_KNOWLEDGE,
    DISABLE_VECTOR_DB,
    HIDE_QUERY_HISTORY_FROM_ADMIN_PANEL,
    MAX_ALLOWED_UPLOAD_SIZE_MB,
    ONYX_QUERY_HISTORY_TYPE,
    SHOW_EXTRA_CONNECTORS,
)
from onyx.configs.constants import KV_SETTINGS_KEY, OnyxRedisLocks
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.server.playground import (
    PlaygroundRestrictedFeature,
    is_restricted_in_playground,
)
from onyx.server.settings.models import (
    DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_NO_VECTOR_DB,
    DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_VECTOR_DB,
    DERIVED_SETTINGS_FIELDS,
    Settings,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

SETTINGS_TTL = 30 * 24 * 60 * 60

_SETTINGS_WRITE_LOCK_TIMEOUT_S = 10.0


@contextmanager
def settings_write_lock() -> Iterator[None]:
    """Serialize read-modify-write of the workspace Settings record so concurrent
    writers cannot each merge onto a stale snapshot and drop another's field. Any
    code that loads the Settings record, mutates it, and stores it back must hold
    this lock. Tenant-scoped, and works on both the Redis and Postgres cache
    backends."""
    with cache_shared_lock(
        lock_name=f"settings_write:{get_current_tenant_id()}",
        max_time_lock_held_s=_SETTINGS_WRITE_LOCK_TIMEOUT_S,
        wait_for_lock_s=_SETTINGS_WRITE_LOCK_TIMEOUT_S,
        logger=logger,
    ):
        yield


def resolve_user_language(stored_language: str | None) -> str:
    """The stored language wins, else the workspace default."""
    return stored_language or load_settings().default_language.value


def load_settings(raise_on_error: bool = False) -> Settings:
    kv_store = get_kv_store()
    try:
        stored_settings = kv_store.load(KV_SETTINGS_KEY)
        if isinstance(stored_settings, Mapping):
            # A derived field that an older version stored is never read.
            stored_settings = {
                field: value
                for field, value in stored_settings.items()
                if field not in DERIVED_SETTINGS_FIELDS
            }
        settings = (
            Settings.model_validate(stored_settings) if stored_settings else Settings()
        )
    except KvKeyNotFoundError:
        # Default to empty settings if no settings have been set yet
        logger.debug("No settings found in KV store for key: %s", KV_SETTINGS_KEY)
        settings = Settings()
    except Exception as e:
        logger.error("Error loading settings from KV store: %s", str(e))
        # Callers guarding access control (e.g. the invite-only check) opt in to
        # re-raise so they can fail closed instead of trusting the default.
        if raise_on_error:
            raise
        settings = Settings()

    cache = get_cache_backend()

    try:
        value = cache.get(OnyxRedisLocks.ANONYMOUS_USER_ENABLED)
        if value is not None:
            anonymous_user_enabled = int(value.decode("utf-8")) == 1
        else:
            anonymous_user_enabled = False
            cache.set(OnyxRedisLocks.ANONYMOUS_USER_ENABLED, "0", ex=SETTINGS_TTL)
    except Exception as e:
        logger.error("Error loading anonymous user setting from cache: %s", str(e))
        anonymous_user_enabled = False

    settings.anonymous_user_enabled = anonymous_user_enabled

    # Restricted on the playground whatever is stored, so the gateway and the
    # anonymous login refuse and the web app shows the switches off.
    if is_restricted_in_playground(PlaygroundRestrictedFeature.ANONYMOUS_ACCESS):
        settings.anonymous_user_enabled = False
    if is_restricted_in_playground(PlaygroundRestrictedFeature.LLM_GATEWAY):
        settings.llm_gateway_enabled = False
    if settings.query_history_type is None:
        settings.query_history_type = ONYX_QUERY_HISTORY_TYPE

    if DISABLE_USER_KNOWLEDGE:
        settings.user_knowledge_enabled = False

    settings.show_extra_connectors = SHOW_EXTRA_CONNECTORS
    settings.opensearch_indexing_enabled = True
    settings.hide_query_history_from_admin_panel = HIDE_QUERY_HISTORY_FROM_ADMIN_PANEL

    # Resolve context-aware defaults for token threshold.
    # None = admin hasn't set a value yet → use context-aware default.
    # 0 = admin explicitly chose "no limit" → preserve as-is.
    if settings.file_token_count_threshold_k is None:
        settings.file_token_count_threshold_k = (
            DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_NO_VECTOR_DB
            if DISABLE_VECTOR_DB
            else DEFAULT_FILE_TOKEN_COUNT_THRESHOLD_K_VECTOR_DB
        )

    # Upload size: 0 and None are treated as "unset" (not "no limit") →
    # fall back to min(configured default, hard ceiling).
    if not settings.user_file_max_upload_size_mb:
        settings.user_file_max_upload_size_mb = min(
            DEFAULT_USER_FILE_MAX_UPLOAD_SIZE_MB,
            MAX_ALLOWED_UPLOAD_SIZE_MB,
        )

    # Clamp to env ceiling so stale KV values are capped even if the
    # operator lowered MAX_ALLOWED_UPLOAD_SIZE_MB after a higher value
    # was already saved (api.py only guards new writes).
    if (
        settings.user_file_max_upload_size_mb > 0
        and settings.user_file_max_upload_size_mb > MAX_ALLOWED_UPLOAD_SIZE_MB
    ):
        settings.user_file_max_upload_size_mb = MAX_ALLOWED_UPLOAD_SIZE_MB

    return settings


def load_browser_enabled(*, chrome: bool = False) -> bool:
    """The `browser_enabled` setting; with `chrome`, also
    `chrome_browser_enabled` (chats driving the user's own Chrome). False when
    the settings cannot be read, so a read error never turns on a browser that
    an admin turned off."""
    try:
        settings = load_settings(raise_on_error=True)
    except Exception:
        logger.exception("Could not load the browser setting; the browser is off")
        return False
    return settings.browser_enabled and (not chrome or settings.chrome_browser_enabled)


def load_memory_enabled() -> bool:
    """The `memory_enabled` setting. False when the settings cannot be read,
    so a read error never turns on memory that an admin turned off."""
    try:
        return load_settings(raise_on_error=True).memory_enabled
    except Exception:
        logger.exception("Could not load the memory setting; memory is off")
        return False


def load_hosted_pages_enabled() -> bool:
    """The `hosted_pages_enabled` setting. False when the settings cannot be
    read, so a read error never turns on pages that an admin turned off."""
    try:
        return load_settings(raise_on_error=True).hosted_pages_enabled
    except Exception:
        logger.exception("Could not load the hosted pages setting; pages are off")
        return False


def load_hosted_page_retention() -> timedelta | None:
    """How long an unused hosted page is kept. None while hosted pages are off
    or the settings cannot be read, so that neither deletes a page."""
    try:
        settings = load_settings(raise_on_error=True)
    except Exception:
        logger.exception("Could not load the hosted page retention; no page is deleted")
        return None
    if not settings.hosted_pages_enabled:
        return None
    return timedelta(days=settings.hosted_page_retention_days)


def clear_chat_retention() -> None:
    """Stops the retention task from deleting chats. Raises if the stored
    settings cannot be read, so a failed read never passes for cleared."""
    with settings_write_lock():
        settings: Settings = load_settings(raise_on_error=True)
        if settings.maximum_chat_retention_days is not None:
            settings.maximum_chat_retention_days = None
            store_settings(settings)


def store_settings(settings: Settings) -> None:
    cache = get_cache_backend()

    if settings.anonymous_user_enabled is not None:
        cache.set(
            OnyxRedisLocks.ANONYMOUS_USER_ENABLED,
            "1" if settings.anonymous_user_enabled else "0",
            ex=SETTINGS_TTL,
        )

    get_kv_store().store(
        KV_SETTINGS_KEY, settings.model_dump(exclude=DERIVED_SETTINGS_FIELDS)
    )
