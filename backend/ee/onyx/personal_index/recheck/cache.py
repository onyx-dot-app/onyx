"""The personal index re-check cache: the source's last answer per
(connector, user, item), for RECHECK_CACHE_TTL_S. The keys are
recheck_document_cache_key and recheck_node_cache_key in
ee.onyx.personal_index.revocation, because the revoke task deletes entries.

Only GRANTED and REVOKED are cached. UNKNOWN and credential errors are not,
so the next search asks again. The revoke task deletes a REVOKED entry when it
finishes or finds GRANTED, so a cached REVOKED never hides a later re-grant
for long.

The key is per (connector, user), not per pair: a user has one user pair per
template, and the key also covers targets that have no user pair (stack B's
content window, stack C's SYNC_CHECK). get_cache_backend is per tenant, so the
tenant is in the namespace.

A cache error never fails a search: a read error is a miss (the source is
asked), and a write error is logged."""

from collections.abc import Collection, Iterable, Mapping

from onyx.cache.interface import CACHE_TRANSIENT_ERRORS, CacheBackend
from onyx.connectors.personal_index.models import AccessResult
from onyx.utils.logger import setup_logger

logger = setup_logger()

RECHECK_CACHE_TTL_S = 600

_CACHED_RESULTS = frozenset({AccessResult.GRANTED, AccessResult.REVOKED})


def get_cached_results(
    cache: CacheBackend, cache_keys: Iterable[str]
) -> dict[str, AccessResult]:
    """The cached answer of each key that has one."""
    cached: dict[str, AccessResult] = {}
    try:
        for cache_key in cache_keys:
            value = cache.get(cache_key)
            if value is None:
                continue
            try:
                result = AccessResult(value.decode())
            except ValueError:
                continue
            if result in _CACHED_RESULTS:
                cached[cache_key] = result
    except CACHE_TRANSIENT_ERRORS:
        logger.exception("Personal index: could not read the re-check cache")
    return cached


def cache_results(cache: CacheBackend, results: Mapping[str, AccessResult]) -> None:
    """Caches each GRANTED or REVOKED answer for RECHECK_CACHE_TTL_S. Other
    answers are not cached."""
    try:
        for cache_key, result in results.items():
            if result in _CACHED_RESULTS:
                cache.set(cache_key, result.value, ex=RECHECK_CACHE_TTL_S)
    except CACHE_TRANSIENT_ERRORS:
        logger.exception("Personal index: could not write the re-check cache")


def cache_after_credential_errors(
    cache: CacheBackend,
    fresh: Mapping[str, AccessResult],
    known: Mapping[str, AccessResult],
    errored_keys: Collection[str],
) -> None:
    """Caches the fresh answers (``cache_results``). ``errored_keys`` are the
    keys of the targets with a credential error: their items drop from this
    request, so no GRANTED answer of them, fresh or cached before, may keep
    an item in a later request for the rest of its TTL. A REVOKED answer
    stays cached: it only hides."""
    cache_results(
        cache,
        {
            key: result
            for key, result in fresh.items()
            if key not in errored_keys or result != AccessResult.GRANTED
        },
    )
    granted = AccessResult.GRANTED.value.encode()
    try:
        for cache_key in errored_keys:
            if known.get(cache_key) == AccessResult.GRANTED:
                cache.delete_if_value(cache_key, granted)
    except CACHE_TRANSIENT_ERRORS:
        logger.exception("Personal index: could not clear the re-check cache")
