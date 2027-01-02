"""Whether the tenant needs the personal index re-check.

The re-check (EE) runs only when the tenant has a user or content pair (in any
status: a DELETING pair's chunks can still be in the index) or a connector with
search_time_check. Until then, a search does what it did before the personal
index: no selection query, and no stale document drops.

The answer is cached per tenant. True is cached for _NEEDED_TTL_S. False is
cached for only _NOT_NEEDED_TTL_S, and only when no value is cached
(set_if_absent), so a reader whose database read is older than a write cannot
replace the writer's True. Each write that can make the answer True calls
mark_personal_index_recheck_needed before it commits, so a document of the new
pair or connector is never indexed while False is cached. Only a fresh database
read turns True back to False, when the cached True expires.
"""

from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.personal_index import any_pair_or_connector_needs_recheck
from onyx.utils.logger import setup_logger

logger = setup_logger()

_GATE_KEY = "personal_index:recheck_needed"
_NEEDED = b"1"
_NOT_NEEDED = b"0"
_NEEDED_TTL_S = 3600
_NOT_NEEDED_TTL_S = 60


def personal_index_recheck_needed(db_session: Session | None = None) -> bool:
    """True when the tenant has a pair or connector whose documents can need
    the personal index re-check. A cache error reads the database."""
    cache = get_cache_backend()
    try:
        cached = cache.get(_GATE_KEY)
    except CACHE_TRANSIENT_ERRORS:
        logger.exception("Personal index: could not read the re-check gate")
        cached = None
    if cached == _NEEDED:
        return True
    if cached == _NOT_NEEDED:
        return False
    if db_session is not None:
        needed = any_pair_or_connector_needs_recheck(db_session)
    else:
        with get_session_with_current_tenant() as session:
            needed = any_pair_or_connector_needs_recheck(session)
    try:
        if needed:
            cache.set(_GATE_KEY, _NEEDED, ex=_NEEDED_TTL_S)
        else:
            cache.set_if_absent(_GATE_KEY, _NOT_NEEDED, ex=_NOT_NEEDED_TTL_S)
    except CACHE_TRANSIENT_ERRORS:
        logger.exception("Personal index: could not write the re-check gate")
    return needed


def mark_personal_index_recheck_needed() -> None:
    """Caches True. Call it before the commit that adds a user or content pair
    or turns on search_time_check. A cache error raises, so that the write
    fails and no document is indexed while False is cached."""
    get_cache_backend().set(_GATE_KEY, _NEEDED, ex=_NEEDED_TTL_S)
