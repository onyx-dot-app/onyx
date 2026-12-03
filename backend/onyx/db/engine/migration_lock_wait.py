"""Bounded lock waits for DDL in an Alembic migration.

Alembic runs all pending revisions of a schema in one transaction, so the locks
of earlier revisions stay held while a later revision waits for a lock. Other
queries on a table also queue behind a waiting lock request. A short
lock_timeout keeps each wait short, and a retry rides out a transaction that
holds the table for a few seconds, such as a worker that the deploy has not
stopped yet.

Migration revisions import this module, so keep its path and the signature of
with_bounded_lock_wait unchanged.
"""

import logging
import time
from collections.abc import Callable

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

logger = logging.getLogger("alembic.runtime.migration")

# The total wait is about LOCK_ATTEMPTS * LOCK_TIMEOUT plus the retry delays.
LOCK_TIMEOUT = "5s"
LOCK_ATTEMPTS = 6
RETRY_DELAY_SECONDS = 2.0
# SQLSTATE lock_not_available: the error that a lock_timeout raises.
_LOCK_NOT_AVAILABLE = "55P03"


def with_bounded_lock_wait(
    bind: Connection, change: Callable[[], None], description: str
) -> None:
    """Run `change` in a savepoint with a short lock_timeout, and retry it after
    a lock timeout. Other errors, and a lock timeout on the last attempt, are
    raised. A failed attempt leaves no part of `change` behind. Afterwards the
    transaction's lock_timeout is back at its default."""
    for attempt in range(1, LOCK_ATTEMPTS + 1):
        try:
            with bind.begin_nested():
                bind.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
                change()
            break
        except DBAPIError as e:
            # psycopg2 and SQLAlchemy's asyncpg adapter both set `pgcode` on the
            # driver error, but the DBAPI error type does not declare it.
            pgcode = getattr(e.orig, "pgcode", None)  # ods: ignore[getattr]
            if attempt == LOCK_ATTEMPTS or pgcode != _LOCK_NOT_AVAILABLE:
                raise
            logger.warning(
                "%s timed out waiting for a lock (attempt %s/%s). Retrying in %ss.",
                description,
                attempt,
                LOCK_ATTEMPTS,
                RETRY_DELAY_SECONDS,
            )
            time.sleep(RETRY_DELAY_SECONDS)
    bind.execute(text("SET LOCAL lock_timeout = DEFAULT"))
