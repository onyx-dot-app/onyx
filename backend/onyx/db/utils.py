from enum import Enum
from typing import Any, Final, TypeGuard, TypeVar

from asyncpg.exceptions import CheckViolationError as AsyncpgCheckViolationError
from psycopg2 import Error as Psycopg2Error
from psycopg2 import InterfaceError, OperationalError, errorcodes
from psycopg2.errors import CheckViolation, ForeignKeyViolation, UniqueViolation
from pydantic import BaseModel, Field
from sqlalchemy import inspect
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from onyx.db.models import Base

_T = TypeVar("_T")


class UnsetType:
    """Sentinel distinguishing 'not provided' from None/falsy in patch helpers.

    Use as the default for optional parameters whose caller might legitimately
    want to set the column to `None`. Typed as a dedicated class so unions
    like `str | UnsetType` survive type checking — `str | Any` would collapse
    to `Any` and silently disable enforcement at the call site.
    """


UNSET: Final[UnsetType] = UnsetType()


def is_set(value: _T | UnsetType) -> TypeGuard[_T]:
    """True if a patch field was provided. Narrows away ``UnsetType`` so the
    value can be assigned in the guarded branch."""
    return not isinstance(value, UnsetType)


def none_as_unset(value: _T | None) -> _T | UnsetType:
    """Map a request field's ``None`` (omitted) to ``UNSET`` for a patch helper.

    ONLY for non-nullable patch fields. If the column is nullable — i.e. ``None``
    is a legitimate "clear to NULL" value — this silently turns that clear into a
    no-op; use ``model_fields_set`` to tell omitted from explicit null instead.
    """
    return UNSET if value is None else value


def is_unique_violation(exc: IntegrityError, constraint: str) -> bool:
    """True iff the IntegrityError came from the named unique constraint/index.

    Postgres surfaces the violated constraint via `diag.constraint_name` on
    the underlying psycopg2 error. Callers can use this to translate the
    specific collision into a structured `OnyxError(DUPLICATE_RESOURCE)` while
    letting unrelated integrity errors (FK violations, NOT NULL, etc.) bubble
    up unchanged.
    """
    orig = exc.orig
    return (
        isinstance(orig, UniqueViolation)
        and getattr(orig.diag, "constraint_name", None)  # ods: ignore[getattr]
        == constraint
    )


def is_check_violation(exc: IntegrityError, constraint: str) -> bool:
    """True when a database write violates the named check constraint."""
    if isinstance(exc.orig, CheckViolation):
        return exc.orig.diag.constraint_name == constraint
    # SQLAlchemy wraps asyncpg errors and retains the driver error as the cause.
    cause = exc.orig.__cause__ if exc.orig is not None else None
    return (
        isinstance(cause, AsyncpgCheckViolationError)
        and cause.as_dict().get("constraint_name") == constraint
    )


def is_fk_violation(exc: IntegrityError, constraint: str | None = None) -> bool:
    """True iff the IntegrityError is a foreign-key violation, of the named
    constraint when one is given."""
    if not isinstance(exc.orig, ForeignKeyViolation):
        return False
    return constraint is None or exc.orig.diag.constraint_name == constraint


def model_to_dict(model: Base) -> dict[str, Any]:
    return {
        c.key: getattr(model, c.key)  # ods: ignore[getattr]
        for c in inspect(model).mapper.column_attrs
    }


RETRYABLE_PG_CODES = {
    errorcodes.SERIALIZATION_FAILURE,  # '40001'
    errorcodes.DEADLOCK_DETECTED,  # '40P01'
    errorcodes.CONNECTION_EXCEPTION,  # '08000'
    errorcodes.CONNECTION_DOES_NOT_EXIST,  # '08003'
    errorcodes.CONNECTION_FAILURE,  # '08006'
    errorcodes.TRANSACTION_ROLLBACK,  # '40000'
}


def is_retryable_sqlalchemy_error(exc: BaseException) -> bool:
    """Helper function for use with tenacity's retry_if_exception as the callback"""
    if isinstance(exc, OperationalError):
        pgcode = getattr(  # ods: ignore[getattr]
            getattr(exc, "orig", None),  # ods: ignore[getattr]
            "pgcode",
            None,
        )
        return pgcode in RETRYABLE_PG_CODES
    return False


# The server gave no session or ended it: connection errors, no resources (disk,
# memory, connections), a shutdown or a start, and a standby after a failover.
_UNAVAILABLE_PG_CODE_PREFIXES = (
    "08",
    "53",
    "57P",
    errorcodes.READ_ONLY_SQL_TRANSACTION,
)


def is_database_unavailable(exc: BaseException) -> bool:
    """Whether the database could not take any work. A deadlock, a lock timeout and a
    statement timeout concern one transaction, so they do not count."""
    if isinstance(exc, PoolTimeoutError):
        return True
    if not isinstance(exc, DBAPIError):
        return False
    if exc.connection_invalidated:
        return True
    if not isinstance(exc.orig, Psycopg2Error):
        return False
    if exc.orig.pgcode is None:
        return isinstance(exc.orig, OperationalError | InterfaceError)
    return exc.orig.pgcode.startswith(_UNAVAILABLE_PG_CODE_PREFIXES)


class DocumentRow(BaseModel):
    id: str
    doc_metadata: dict[str, Any]
    external_user_group_ids: list[str]
    external_user_emails: list[str] = Field(default_factory=list)


class SortOrder(str, Enum):
    ASC = "asc"
    DESC = "desc"


class DiscordChannelView(BaseModel):
    channel_id: int
    channel_name: str
    channel_type: str = "text"  # text, forum
    is_private: bool = False  # True if @everyone cannot view the channel
