import json
from collections.abc import Callable
from typing import cast

from onyx.cache.interface import CacheBackend
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.kv_store import (
    delete_kv_store_row__no_commit,
    fetch_kv_store_row,
    lock_kv_store_row__no_commit,
    upsert_kv_store_row__no_commit,
)
from onyx.db.models import KVStore
from onyx.key_value_store.interface import KeyValueStore, KvKeyNotFoundError
from onyx.utils.logger import setup_logger
from onyx.utils.special_types import JSON_ro

logger = setup_logger()


REDIS_KEY_PREFIX = "onyx_kv_store:"
KV_REDIS_KEY_EXPIRATION = 60 * 60 * 24  # 1 Day


def _row_value(row: KVStore) -> JSON_ro | None:
    if row.value is not None:
        return cast(JSON_ro, row.value)
    if row.encrypted_value is not None:
        return cast(JSON_ro, row.encrypted_value.get_value(apply_mask=False))
    return None


class PgRedisKVStore(KeyValueStore):
    def __init__(self, cache: CacheBackend | None = None) -> None:
        self._cache = cache

    def _get_cache(self) -> CacheBackend:
        if self._cache is None:
            from onyx.cache.factory import get_cache_backend

            self._cache = get_cache_backend()
        return self._cache

    def _cache_value(self, key: str, val: JSON_ro | None) -> None:
        # Not encrypted in Cache backend (typically Redis)
        try:
            self._get_cache().set(
                REDIS_KEY_PREFIX + key, json.dumps(val), ex=KV_REDIS_KEY_EXPIRATION
            )
        except Exception as e:
            # Fallback gracefully to Postgres if Cache backend fails
            logger.error(
                "Failed to set value in Cache backend for key '%s': %s", key, str(e)
            )

    def store(self, key: str, val: JSON_ro) -> None:
        self._cache_value(key, val)
        with get_session_with_current_tenant() as db_session:
            upsert_kv_store_row__no_commit(db_session, key, val)
            db_session.commit()

    def load(self, key: str, refresh_cache: bool = False) -> JSON_ro:
        if not refresh_cache:
            try:
                cached = self._get_cache().get(REDIS_KEY_PREFIX + key)
                if cached is not None:
                    return json.loads(cached.decode("utf-8"))
            except Exception as e:
                logger.error(
                    "Failed to get value from cache for key '%s': %s", key, str(e)
                )

        with get_session_with_current_tenant() as db_session:
            obj = fetch_kv_store_row(db_session, key)
            if not obj:
                raise KvKeyNotFoundError

            value = _row_value(obj)
        self._cache_value(key, value)
        return cast(JSON_ro, value)

    def update(self, key: str, change: Callable[[JSON_ro | None], JSON_ro]) -> JSON_ro:
        with get_session_with_current_tenant() as db_session:
            value = change(_row_value(lock_kv_store_row__no_commit(db_session, key)))
            upsert_kv_store_row__no_commit(db_session, key, value)
            db_session.commit()
        # After the session gives its connection back: the Postgres cache takes one
        # of its own. A delete, because two updates could set their values in the
        # wrong order here.
        self._uncache(key)
        return value

    def _uncache(self, key: str) -> None:
        try:
            self._get_cache().delete(REDIS_KEY_PREFIX + key)
        except Exception as e:
            logger.error(
                "Failed to delete value from cache for key '%s': %s", key, str(e)
            )

    def delete(self, key: str) -> None:
        self._uncache(key)
        with get_session_with_current_tenant() as db_session:
            result = delete_kv_store_row__no_commit(db_session, key)
            if result == 0:
                raise KvKeyNotFoundError
            db_session.commit()
