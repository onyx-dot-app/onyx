from collections.abc import AsyncGenerator, Callable
from typing import Any, TypeVar
from uuid import UUID

from fastapi import Depends
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from fastapi_users_db_sqlalchemy.access_token import SQLAlchemyAccessTokenDatabase
from sqlalchemy import Select, delete, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import Session

from onyx.configs.constants import ANONYMOUS_USER_EMAIL, NO_AUTH_PLACEHOLDER_USER_EMAIL
from onyx.db.api_key import get_api_key_email_pattern
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.enums import AccountType, Permission
from onyx.db.models import AccessToken, OAuthAccount, User
from onyx.db.permissions import holds_granted_permission
from onyx.utils.variable_functionality import (
    fetch_versioned_implementation_with_fallback,
)
from shared_configs.contextvars import get_optional_tenant_id

T = TypeVar("T", bound=tuple[Any, ...])


async def lock_user_for_password_change(
    db_session: AsyncSession, user_id: UUID
) -> str | None:
    """Lock the user before their PATs and return the current email, if present."""
    users = User.__table__.c
    return await db_session.scalar(
        select(users.email).where(users.id == user_id).with_for_update()
    )


async def reload_user_oidc_expiry(db_session: AsyncSession, user: User) -> None:
    """Re-reads only oidc_expiry, which a concurrent request may have rewritten."""
    await db_session.refresh(user, attribute_names=["oidc_expiry"])


def get_default_admin_user_emails() -> list[str]:
    """Returns a list of emails who should default to Admin role.
    Only used in the EE version. For MIT, just return empty list."""
    get_default_admin_user_emails_fn: Callable[[], list[str]] = (
        fetch_versioned_implementation_with_fallback(
            "onyx.auth.users", "get_default_admin_user_emails_", lambda: list[str]()
        )
    )
    return get_default_admin_user_emails_fn()


def _add_live_user_count_where_clause(
    select_stmt: Select[T],
    only_admin_users: bool,
) -> Select[T]:
    """
    Builds a SQL column expression that can be used to filter out
    users who should not be included in the live user count.

    Excludes:
    - API key users (by email pattern)
    - System users (anonymous user, no-auth placeholder)
    - External permission users (unless only_admin_users is True)
    """
    select_stmt = select_stmt.where(
        ~User.email.endswith(get_api_key_email_pattern())  # ty: ignore[invalid-argument-type]
    )

    select_stmt = select_stmt.where(
        User.email != ANONYMOUS_USER_EMAIL  # ty: ignore[invalid-argument-type]
    )
    select_stmt = select_stmt.where(
        User.email != NO_AUTH_PLACEHOLDER_USER_EMAIL  # ty: ignore[invalid-argument-type]
    )

    if only_admin_users:
        return select_stmt.where(
            holds_granted_permission(User.id, Permission.FULL_ADMIN_PANEL_ACCESS)
        )

    return select_stmt.where(
        User.account_type != AccountType.EXT_PERM_USER,
    )


def get_live_user_emails(db_session: Session) -> set[str]:
    """The emails of the users ``get_live_users_count`` counts."""
    select_stmt = _add_live_user_count_where_clause(
        # User.email is mistyped by ty, breaking the select() overload match.
        select(User.email),  # ty: ignore[no-matching-overload]
        False,
    )
    return set(db_session.scalars(select_stmt))


def get_live_users_count(db_session: Session) -> int:
    """
    Returns the number of users in the system.
    This does NOT include invited users, "users" pulled in
    from external connectors, or API keys.
    """
    count_stmt = func.count(User.id)  # ty: ignore[invalid-argument-type]
    select_stmt = select(count_stmt)
    select_stmt_w_filters = _add_live_user_count_where_clause(select_stmt, False)
    user_count = db_session.scalar(select_stmt_w_filters)
    if user_count is None:
        raise RuntimeError("Was not able to fetch the user count.")
    return user_count


async def get_user_count(only_admin_users: bool = False) -> int:
    async with get_async_session_context_manager() as session:
        count_stmt = func.count(User.id)  # ty: ignore[invalid-argument-type]
        stmt = select(count_stmt)
        stmt_w_filters = _add_live_user_count_where_clause(stmt, only_admin_users)
        user_count = await session.scalar(stmt_w_filters)
        if user_count is None:
            raise RuntimeError("Was not able to fetch the user count.")
        return user_count


async def get_auth_session() -> AsyncGenerator[AsyncSession, None]:
    # FastAPI Users constructs its user manager before login or registration
    # resolves a workspace. An unbound session cannot issue SQL. The manager
    # binds its user database once it resolves the workspace.
    if get_optional_tenant_id() is None:
        async with AsyncSession(expire_on_commit=False) as session:
            yield session
        return
    async with get_async_session_context_manager() as session:
        yield session


async def get_user_db(
    session: AsyncSession = Depends(get_auth_session),
) -> AsyncGenerator[SQLAlchemyUserDatabase, None]:
    yield SQLAlchemyUserDatabase(session, User, OAuthAccount)


async def get_access_token_db(
    session: AsyncSession = Depends(get_auth_session),
) -> AsyncGenerator[SQLAlchemyAccessTokenDatabase, None]:
    yield SQLAlchemyAccessTokenDatabase(session, AccessToken)


async def delete_access_tokens_for_user(
    db_session: AsyncSession, user_id: UUID, keep_token: str | None = None
) -> None:
    stmt = delete(AccessToken).where(
        AccessToken.user_id == user_id  # ty: ignore[invalid-argument-type]
    )
    if keep_token is not None:
        stmt = stmt.where(
            AccessToken.token != keep_token  # ty: ignore[invalid-argument-type]
        )
    await db_session.execute(stmt)
    await db_session.commit()
