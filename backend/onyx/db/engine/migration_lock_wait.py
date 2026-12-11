"""Bounded lock waits for DDL in an Alembic migration.

Alembic runs all pending revisions of a schema in one transaction, so the locks
of earlier revisions stay held while a later revision waits for a lock. Other
queries on a table also queue behind a waiting lock request. A short
lock_timeout keeps each wait short, and a retry rides out a transaction that
holds the table for a few seconds, such as a worker that the deploy has not
stopped yet.

A change that locks two tables, such as a column with a foreign key, can
deadlock with a worker that locks them in the other order. Postgres cancels
one of the two statements. When it cancels the migration's statement, the
rollback to the savepoint releases the locks of that attempt, and the change
retries. A retry cannot clear a cycle through a lock taken before the
savepoint, so that deadlock fails the schema after the last attempt.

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
# The SQLSTATEs that a retry can clear, with the name of each for the log.
_RETRIED_ERRORS = {"55P03": "lock timeout", "40P01": "deadlock"}


def with_bounded_lock_wait(
    bind: Connection, change: Callable[[], None], description: str
) -> None:
    """Run `change` in a savepoint with a short lock_timeout, and retry it after
    a lock timeout or a deadlock. Other errors, and the error of the last
    attempt, are raised. A failed attempt leaves no part of `change` behind.
    Afterwards the transaction's lock_timeout is back at its default.

    `change` must not commit: a commit ends the savepoint, so a retry cannot
    roll back the attempt."""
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
            if attempt == LOCK_ATTEMPTS or pgcode not in _RETRIED_ERRORS:
                raise
            logger.warning(
                "%s failed on a %s (attempt %s/%s). Retrying in %ss.",
                description,
                _RETRIED_ERRORS[pgcode],
                attempt,
                LOCK_ATTEMPTS,
                RETRY_DELAY_SECONDS,
            )
            time.sleep(RETRY_DELAY_SECONDS)
    bind.execute(text("SET LOCAL lock_timeout = DEFAULT"))
