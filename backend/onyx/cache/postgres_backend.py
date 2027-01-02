"""PostgreSQL-backed ``CacheBackend`` for NO_VECTOR_DB deployments.

Uses the ``cache_store`` table for key-value storage, PostgreSQL advisory locks
for distributed locking, and a polling loop for the BLPOP pattern.
"""

import builtins
import hashlib
import struct
import time
import uuid
from collections.abc import Collection
from contextlib import AbstractContextManager
from datetime import datetime, timedelta, timezone
from itertools import batched
from typing import cast

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    String,
    and_,
    case,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlalchemy import cast as cast_sql
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.cache.interface import (
    TTL_KEY_NOT_FOUND,
    TTL_NO_EXPIRY,
    CacheBackend,
    CacheLock,
)
from onyx.db.models import CacheStore

_LIST_KEY_PREFIX = "_q:"
_SET_KEY_PREFIX = "_s:"
_EXPIRING_SET_KEY_PREFIX = "_x:"
# ASCII: ':' (0x3A) < ';' (0x3B). Upper bound for range queries so [prefix+, prefix;)
# captures all list-item keys (e.g. _q:mylist:123:uuid) without including other
# lists whose names share a prefix (e.g. _q:mylist2:...).
_COLLECTION_KEY_RANGE_TERMINATOR = ";"
_LIST_ITEM_TTL_SECONDS = 3600
_LOCK_POLL_INTERVAL = 0.1
_BLPOP_POLL_INTERVAL = 0.25
_EXISTS_BATCH_SIZE = 1000


def _list_item_key(key: str) -> str:
    """Unique key for a list item. Timestamp for FIFO ordering; UUID prevents
    collision when concurrent rpush calls occur within the same nanosecond.
    """
    return f"{_LIST_KEY_PREFIX}{key}:{time.time_ns()}:{uuid.uuid4().hex}"


def _set_key_prefix(key: str) -> str:
    # A fixed-width digest prevents one set's name from matching another set's prefix.
    return f"{_SET_KEY_PREFIX}{hashlib.sha256(key.encode()).hexdigest()}:"


def _expiring_set_key_prefix(key: str) -> str:
    return f"{_EXPIRING_SET_KEY_PREFIX}{hashlib.sha256(key.encode()).hexdigest()}:"


def _collection_range(prefix: str) -> ColumnElement[bool]:
    """The member rows of one set: keys in [prefix, prefix-without-colon + ';')."""
    return and_(
        CacheStore.key >= prefix,
        CacheStore.key < prefix[:-1] + _COLLECTION_KEY_RANGE_TERMINATOR,
    )


def _to_bytes(value: str | bytes | int | float) -> bytes:
    if isinstance(value, bytes):
        return value
    return str(value).encode()


def _set_statement_timeout(session: Session, timeout_ms: int | None) -> None:
    """Limit statements and lock waits for this transaction, not connection acquisition."""
    if timeout_ms is None:
        return
    for setting in ("statement_timeout", "lock_timeout"):
        session.execute(select(func.set_config(setting, str(timeout_ms), True)))


class PostgresCacheLock(CacheLock):
    """Advisory-lock-based distributed lock.

    Uses ``get_session_with_tenant`` for connection lifecycle.  The lock is tied
    to the session's connection; releasing or closing the session frees it.

    NOTE: Unlike Redis locks, advisory locks do not auto-expire after
    ``timeout`` seconds.  They are released when ``release()`` is
    called or when the session is closed.
    """

    def __init__(
        self,
        lock_id: int,
        timeout: float | None,
        tenant_id: str,
        statement_timeout_ms: int | None = None,
    ) -> None:
        self._lock_id = lock_id
        self._timeout = timeout
        self._tenant_id = tenant_id
        self._statement_timeout_ms = statement_timeout_ms
        self._session_cm: AbstractContextManager[Session] | None = None
        self._session: Session | None = None
        self._acquired = False

    def acquire(
        self,
        blocking: bool = True,
        blocking_timeout: float | None = None,
    ) -> bool:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        self._session_cm = get_session_with_tenant(tenant_id=self._tenant_id)
        self._session = self._session_cm.__enter__()
        try:
            _set_statement_timeout(self._session, self._statement_timeout_ms)
            if not blocking:
                return self._try_lock()

            effective_timeout = blocking_timeout or self._timeout
            deadline = (
                (time.monotonic() + effective_timeout) if effective_timeout else None
            )
            while True:
                if self._try_lock():
                    return True
                if deadline is not None and time.monotonic() >= deadline:
                    return False
                time.sleep(_LOCK_POLL_INTERVAL)
        finally:
            if not self._acquired:
                self._close_session()

    def release(self) -> None:
        if not self._acquired or self._session is None:
            return
        try:
            self._session.execute(select(func.pg_advisory_unlock(self._lock_id)))
        finally:
            self._acquired = False
            self._close_session()

    def extend(self, ttl_seconds: float) -> None:
        # Advisory locks have no TTL; they live until release() or the connection dies.
        pass

    def owned(self) -> bool:
        return self._acquired

    def _close_session(self) -> None:
        if self._session_cm is not None:
            try:
                self._session_cm.__exit__(None, None, None)
            finally:
                self._session_cm = None
                self._session = None

    def _try_lock(self) -> bool:
        if self._session is None:
            raise RuntimeError("Advisory lock has no open session.")
        result = self._session.execute(
            select(func.pg_try_advisory_lock(self._lock_id))
        ).scalar()
        if result:
            self._acquired = True
            return True
        return False


class PostgresCacheBackend(CacheBackend):
    """``CacheBackend`` backed by the ``cache_store`` table in PostgreSQL.

    Each operation opens and closes its own database session so the backend
    is safe to share across threads.  Tenant isolation is handled by
    SQLAlchemy's ``schema_translate_map`` (set by ``get_session_with_tenant``).
    """

    def __init__(
        self, tenant_id: str, *, statement_timeout_ms: int | None = None
    ) -> None:
        self._tenant_id = tenant_id
        self._statement_timeout_ms = statement_timeout_ms

    # -- basic key/value ---------------------------------------------------

    def get(self, key: str) -> bytes | None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        stmt = select(CacheStore.value).where(
            CacheStore.key == key,
            or_(CacheStore.expires_at.is_(None), CacheStore.expires_at > func.now()),
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            value = session.execute(stmt).scalar_one_or_none()
        if value is None:
            return None
        return bytes(value)

    def getdel(self, key: str) -> bytes | None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        stmt = (
            delete(CacheStore)
            .where(
                CacheStore.key == key,
                or_(
                    CacheStore.expires_at.is_(None),
                    CacheStore.expires_at > func.now(),
                ),
            )
            .returning(CacheStore.value)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            # Execute through Core; this session has no ORM objects to synchronize.
            value = session.connection().execute(stmt).scalar_one_or_none()
            session.commit()
        if value is None:
            return None
        return bytes(value)

    def set(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        value_bytes = _to_bytes(value)
        expires_at = (
            datetime.now(timezone.utc) + timedelta(seconds=ex)
            if ex is not None
            else None
        )
        stmt = (
            pg_insert(CacheStore)
            .values(key=key, value=value_bytes, expires_at=expires_at)
            .on_conflict_do_update(
                index_elements=[CacheStore.key],
                set_={"value": value_bytes, "expires_at": expires_at},
            )
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            session.execute(stmt)
            session.commit()

    def set_if_absent(
        self,
        key: str,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> bool:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        value_bytes = _to_bytes(value)
        expires_at = (
            datetime.now(timezone.utc) + timedelta(seconds=ex)
            if ex is not None
            else None
        )
        stmt = (
            pg_insert(CacheStore)
            .values(key=key, value=value_bytes, expires_at=expires_at)
            .on_conflict_do_update(
                index_elements=[CacheStore.key],
                set_={"value": value_bytes, "expires_at": expires_at},
                where=(
                    CacheStore.expires_at.is_not(None)
                    & (CacheStore.expires_at <= func.now())
                ),
            )
            .returning(CacheStore.key)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            stored_key = session.execute(stmt).scalar_one_or_none()
            session.commit()
        return stored_key is not None

    def replace_if_value(
        self,
        key: str,
        expected: bytes,
        value: str | bytes | int | float,
        ex: int | None = None,
    ) -> bool:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        now = func.clock_timestamp()
        stmt = (
            update(CacheStore)
            .where(
                CacheStore.key == key,
                CacheStore.value == expected,
                or_(CacheStore.expires_at.is_(None), CacheStore.expires_at > now),
            )
            .values(
                value=_to_bytes(value),
                expires_at=now + timedelta(seconds=ex) if ex is not None else None,
            )
            .returning(CacheStore.key)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            replaced = session.execute(stmt).scalar_one_or_none()
            session.commit()
        return replaced is not None

    def delete_if_value(self, key: str, expected: bytes) -> bool:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        stmt = (
            delete(CacheStore)
            .where(
                CacheStore.key == key,
                CacheStore.value == expected,
                or_(
                    CacheStore.expires_at.is_(None),
                    CacheStore.expires_at > func.clock_timestamp(),
                ),
            )
            .returning(CacheStore.key)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            deleted = session.execute(stmt).scalar_one_or_none()
            session.commit()
        return deleted is not None

    def incr(self, key: str, ex: int | None = None) -> int:
        return self._add(key, 1, ex)

    def decr(self, key: str) -> int:
        return self._add(key, -1, None)

    def _add(self, key: str, amount: int, ex: int | None) -> int:
        """Atomically add ``amount`` to a counter; see ``incr`` for the TTL rules."""
        from onyx.db.engine.sql_engine import get_session_with_tenant

        now = func.clock_timestamp()
        expired = CacheStore.expires_at.is_not(None) & (CacheStore.expires_at <= now)
        current = cast_sql(func.convert_from(CacheStore.value, "UTF8"), BigInteger)
        new_expiry = now + timedelta(seconds=ex) if ex is not None else None
        start = str(amount).encode()
        stmt = (
            pg_insert(CacheStore)
            .values(key=key, value=start, expires_at=new_expiry)
            .on_conflict_do_update(
                index_elements=[CacheStore.key],
                set_={
                    "value": case(
                        (expired, start),
                        else_=func.convert_to(
                            cast_sql(current + amount, String), "UTF8"
                        ),
                    ),
                    "expires_at": (
                        new_expiry
                        if ex is not None
                        else case((expired, None), else_=CacheStore.expires_at)
                    ),
                },
            )
            .returning(CacheStore.value)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            # Counter rows always hold bytes; other cache rows may have NULL values.
            value = cast(bytes, session.execute(stmt).scalar_one())
            session.commit()
        return int(value)

    def delete(self, key: str) -> None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            session.execute(delete(CacheStore).where(CacheStore.key == key))
            session.commit()

    def delete_prefix(self, prefix: str) -> None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        if not prefix:
            raise ValueError("Cache deletion requires a nonempty prefix")
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            session.execute(
                delete(CacheStore).where(
                    CacheStore.key.startswith(prefix, autoescape=True)
                )
            )
            session.commit()

    def delete_all_keys(self) -> None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            session.execute(delete(CacheStore))
            session.commit()

    def count_keys(self) -> int:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        stmt = (
            select(func.count())
            .select_from(CacheStore)
            .where(
                or_(CacheStore.expires_at.is_(None), CacheStore.expires_at > func.now())
            )
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            return int(session.execute(stmt).scalar_one())

    def exists(self, key: str) -> bool:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        stmt = (
            select(CacheStore.key)
            .where(
                CacheStore.key == key,
                or_(
                    CacheStore.expires_at.is_(None),
                    CacheStore.expires_at > func.now(),
                ),
            )
            .limit(1)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            return session.execute(stmt).first() is not None

    def exists_many(self, keys: Collection[str]) -> builtins.set[str]:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        if not keys:
            return set()
        existing: set[str] = set()
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            for batch in batched(keys, _EXISTS_BATCH_SIZE, strict=False):
                stmt = select(CacheStore.key).where(
                    CacheStore.key.in_(batch),
                    or_(
                        CacheStore.expires_at.is_(None),
                        CacheStore.expires_at > func.now(),
                    ),
                )
                existing.update(session.scalars(stmt))
        return existing

    def set_add(self, key: str, member: str | bytes) -> None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        value = _to_bytes(member)
        member_key = _set_key_prefix(key) + hashlib.sha256(value).hexdigest()
        stmt = (
            pg_insert(CacheStore)
            .values(key=member_key, value=value)
            .on_conflict_do_nothing(index_elements=[CacheStore.key])
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            session.execute(stmt)
            session.commit()

    def set_remove(self, key: str, member: str | bytes) -> None:
        self.delete(
            _set_key_prefix(key) + hashlib.sha256(_to_bytes(member)).hexdigest()
        )

    def set_contains(self, key: str, member: str | bytes) -> bool:
        return self.exists(
            _set_key_prefix(key) + hashlib.sha256(_to_bytes(member)).hexdigest()
        )

    def set_replace(self, key: str, members: Collection[str | bytes]) -> None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        prefix = _set_key_prefix(key)
        values = {_to_bytes(member) for member in members}
        rows = [
            {"key": prefix + hashlib.sha256(value).hexdigest(), "value": value}
            for value in values
        ]
        clear = delete(CacheStore).where(
            CacheStore.key >= prefix,
            CacheStore.key < prefix[:-1] + _COLLECTION_KEY_RANGE_TERMINATOR,
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            # Two replacements must not interleave: under READ COMMITTED both
            # could clear first and then both insert, which merges their members.
            session.execute(
                select(func.pg_advisory_xact_lock(self._lock_id_for(prefix)))
            )
            session.execute(clear)
            for batch in batched(rows, _EXISTS_BATCH_SIZE, strict=False):
                # A concurrent set_add can insert the same member first.
                session.execute(
                    pg_insert(CacheStore)
                    .values(list(batch))
                    .on_conflict_do_nothing(index_elements=[CacheStore.key])
                )
            session.commit()

    def set_members(self, key: str, *, limit: int) -> list[bytes]:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        if limit < 1:
            raise ValueError("Cache set member limit must be positive")
        prefix = _set_key_prefix(key)
        stmt = (
            select(CacheStore.value)
            .where(
                CacheStore.key >= prefix,
                CacheStore.key < prefix[:-1] + _COLLECTION_KEY_RANGE_TERMINATOR,
            )
            .limit(limit)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            # Set entries always contain bytes; other cache rows may have NULL values.
            return [cast(bytes, value) for value in session.scalars(stmt)]

    # -- expiring sets -----------------------------------------------------
    # One row per member, with the member's own expires_at.

    def expiring_set_add(self, key: str, member: str, ttl_s: int, cap: int) -> None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        if ttl_s < 1 or cap < 1:
            raise ValueError("Expiring set TTL and cap must be positive")
        prefix = _expiring_set_key_prefix(key)
        value = member.encode()
        now = func.clock_timestamp()
        expires_at = now + timedelta(seconds=ttl_s)
        in_set = _collection_range(prefix)
        upsert = (
            pg_insert(CacheStore)
            .values(
                key=prefix + hashlib.sha256(value).hexdigest(),
                value=value,
                expires_at=expires_at,
            )
            .on_conflict_do_update(
                index_elements=[CacheStore.key],
                set_={"value": value, "expires_at": expires_at},
            )
        )
        over_cap = (
            select(CacheStore.key)
            .where(in_set, CacheStore.expires_at > now)
            .order_by(CacheStore.expires_at.desc(), CacheStore.key)
            .offset(cap)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            # Two adds must not both read the count before either trims.
            session.execute(
                select(func.pg_advisory_xact_lock(self._lock_id_for(prefix)))
            )
            session.execute(
                delete(CacheStore).where(in_set, CacheStore.expires_at <= now)
            )
            session.execute(upsert)
            session.execute(
                delete(CacheStore).where(in_set, CacheStore.key.in_(over_cap))
            )
            session.commit()

    def expiring_set_members(self, key: str, *, limit: int) -> list[str]:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        if limit < 1:
            raise ValueError("Expiring set member limit must be positive")
        stmt = (
            select(CacheStore.value)
            .where(
                _collection_range(_expiring_set_key_prefix(key)),
                CacheStore.expires_at > func.now(),
            )
            .order_by(CacheStore.expires_at.desc(), CacheStore.key)
            .limit(limit)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            # Expiring set entries always contain bytes.
            return [cast(bytes, value).decode() for value in session.scalars(stmt)]

    def expiring_set_remove(self, key: str, members: Collection[str]) -> None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        if not members:
            return
        prefix = _expiring_set_key_prefix(key)
        member_keys = [
            prefix + hashlib.sha256(member.encode()).hexdigest() for member in members
        ]
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            for batch in batched(member_keys, _EXISTS_BATCH_SIZE, strict=False):
                session.execute(delete(CacheStore).where(CacheStore.key.in_(batch)))
            session.commit()

    # -- TTL ---------------------------------------------------------------

    def expire(self, key: str, seconds: int) -> None:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        new_exp = datetime.now(timezone.utc) + timedelta(seconds=seconds)
        stmt = (
            update(CacheStore).where(CacheStore.key == key).values(expires_at=new_exp)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            session.execute(stmt)
            session.commit()

    def renew_if_value(self, key: str, expected: bytes, seconds: int) -> bool:
        """Renew a matching unexpired lease and commit the update.

        The row lock is taken first so the expiry check and the new deadline
        use the clock after any lock wait, not the transaction start time.
        """
        from onyx.db.engine.sql_engine import get_session_with_tenant

        lock_stmt = (
            select(CacheStore.key).where(CacheStore.key == key).with_for_update()
        )
        now = func.clock_timestamp()
        stmt = (
            update(CacheStore)
            .where(
                CacheStore.key == key,
                CacheStore.value == expected,
                or_(CacheStore.expires_at.is_(None), CacheStore.expires_at > now),
            )
            .values(expires_at=now + timedelta(seconds=seconds))
            .returning(CacheStore.key)
        )
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            session.execute(lock_stmt)
            renewed = session.execute(stmt).scalar_one_or_none()
            session.commit()
        return renewed is not None

    def ttl(self, key: str) -> int:
        from onyx.db.engine.sql_engine import get_session_with_tenant

        stmt = select(CacheStore.expires_at).where(CacheStore.key == key)
        with get_session_with_tenant(tenant_id=self._tenant_id) as session:
            _set_statement_timeout(session, self._statement_timeout_ms)
            result = session.execute(stmt).first()
        if result is None:
            return TTL_KEY_NOT_FOUND
        expires_at: datetime | None = result[0]
        if expires_at is None:
            return TTL_NO_EXPIRY
        remaining = (expires_at - datetime.now(timezone.utc)).total_seconds()
        if remaining <= 0:
            return TTL_KEY_NOT_FOUND
        return int(remaining)

    # -- distributed lock --------------------------------------------------

    def lock(self, name: str, timeout: float | None = None) -> CacheLock:
        return PostgresCacheLock(
            self._lock_id_for(name),
            timeout,
            tenant_id=self._tenant_id,
            statement_timeout_ms=self._statement_timeout_ms,
        )

    # -- blocking list (MCP OAuth BLPOP pattern) ---------------------------

    def rpush(self, key: str, value: str | bytes) -> None:
        self.set(_list_item_key(key), value, ex=_LIST_ITEM_TTL_SECONDS)

    def blpop(self, keys: list[str], timeout: int = 0) -> tuple[bytes, bytes] | None:
        if timeout <= 0:
            raise ValueError(
                "PostgresCacheBackend.blpop requires timeout > 0. "
                "timeout=0 would block the calling thread indefinitely "
                "with no way to interrupt short of process termination."
            )
        from onyx.db.engine.sql_engine import get_session_with_tenant

        deadline = time.monotonic() + timeout
        while True:
            for key in keys:
                lower = f"{_LIST_KEY_PREFIX}{key}:"
                upper = f"{_LIST_KEY_PREFIX}{key}{_COLLECTION_KEY_RANGE_TERMINATOR}"
                stmt = (
                    select(CacheStore)
                    .where(
                        CacheStore.key >= lower,
                        CacheStore.key < upper,
                        or_(
                            CacheStore.expires_at.is_(None),
                            CacheStore.expires_at > func.now(),
                        ),
                    )
                    .order_by(CacheStore.key)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
                with get_session_with_tenant(tenant_id=self._tenant_id) as session:
                    _set_statement_timeout(session, self._statement_timeout_ms)
                    row = session.execute(stmt).scalars().first()
                    if row is not None:
                        value = bytes(row.value) if row.value else b""
                        session.delete(row)
                        session.commit()
                        return (key.encode(), value)
            if time.monotonic() >= deadline:
                return None
            time.sleep(_BLPOP_POLL_INTERVAL)

    # -- helpers -----------------------------------------------------------

    def _lock_id_for(self, name: str) -> int:
        """Map *name* to a 64-bit signed int for ``pg_advisory_lock``."""
        h = hashlib.md5(
            f"{self._tenant_id}:{name}".encode(), usedforsecurity=False
        ).digest()
        return struct.unpack("q", h[:8])[0]


def cleanup_expired_cache_entries() -> None:
    """Delete rows whose ``expires_at`` is in the past.

    Called by the periodic poller every 5 minutes.
    """
    from onyx.db.engine.sql_engine import get_session_with_current_tenant

    with get_session_with_current_tenant() as session:
        session.execute(
            delete(CacheStore).where(
                CacheStore.expires_at.is_not(None),
                CacheStore.expires_at < func.now(),
            )
        )
        session.commit()
