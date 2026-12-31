"""One pause for all uploads and published files of a tenant while the embedding
provider rate-limits. They share the few threads of the user file worker, so not
each of them may wait for the same answer."""

from onyx.background.celery.apps.app_base import task_logger
from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS
from onyx.configs.constants import OnyxRedisLocks
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.search_settings import get_current_search_settings
from onyx.indexing.embedder import DefaultIndexingEmbedder
from onyx.natural_language_processing.embedding_providers.errors import is_quota_error
from onyx.natural_language_processing.embedding_rate_limit import (
    EmbeddingWaitTimeoutError,
)
from shared_configs.enums import EmbedTextType

_PAUSE_S = 30
# After a refusal, the first request of a pickup does not wait in the thread.
_REFUSED_S = 10 * 60


def is_provider_rate_limit(error: BaseException | None) -> bool:
    """Whether the provider still rate-limited at the end of the wait. An account
    with no money left gets the same answer, but another try does not help it."""
    while error is not None and not isinstance(error, EmbeddingWaitTimeoutError):
        error = error.__cause__
    if error is None:
        return False
    return error.__cause__ is None or not is_quota_error(error.__cause__)


def pause_embedding_provider(tenant_id: str) -> None:
    cache = get_cache_backend(tenant_id=tenant_id)
    try:
        cache.set(OnyxRedisLocks.USER_FILE_EMBEDDING_REFUSED, 1, ex=_REFUSED_S)
        cache.set(OnyxRedisLocks.USER_FILE_EMBEDDING_PAUSE, 1, ex=_PAUSE_S)
    except CACHE_TRANSIENT_ERRORS:
        task_logger.warning("pause_embedding_provider - Could not set the pause")


def embedding_provider_is_paused(tenant_id: str) -> bool:
    return get_cache_backend(tenant_id=tenant_id).exists(
        OnyxRedisLocks.USER_FILE_EMBEDDING_PAUSE
    )


def check_refused_embedding_provider(tenant_id: str) -> None:
    """After a refusal, ask the provider with one short text before the work on a
    file starts. Raises EmbeddingWaitTimeoutError at once if it still refuses."""
    cache = get_cache_backend(tenant_id=tenant_id)
    if not cache.exists(OnyxRedisLocks.USER_FILE_EMBEDDING_REFUSED):
        return
    with get_session_with_current_tenant() as db_session:
        embedder = DefaultIndexingEmbedder.from_db_search_settings(
            get_current_search_settings(db_session), max_provider_wait_seconds=0
        )
    embedder.embedding_model.encode(["test"], text_type=EmbedTextType.PASSAGE)
    cache.delete(OnyxRedisLocks.USER_FILE_EMBEDDING_REFUSED)
