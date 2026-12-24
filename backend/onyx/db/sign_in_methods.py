"""Writes and reads of `user_sign_in_method`: the ways that a user signed in.

Each sign-in path records its method here. The rules that keep users able to
sign in (`onyx.db.sso_provider`) read the rows.
"""

from uuid import UUID

from sqlalchemy import Delete, delete, func, literal, select, text, update
from sqlalchemy.dialects.postgresql import Insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from onyx.db.enums import SignInMethodKind
from onyx.db.models import OAuthAccount, User, UserSignInMethod

_METHODS = UserSignInMethod.__table__.c


def _used_again(stmt: Insert, provider_name: str | None) -> Insert:
    """A method that is already there only gets a new time of last use."""
    if provider_name is None:
        return stmt.on_conflict_do_update(
            index_elements=["user_id", "kind"],
            index_where=text("provider_name IS NULL"),
            set_={"last_used_at": func.now()},
        )
    return stmt.on_conflict_do_update(
        index_elements=["user_id", "provider_name"],
        index_where=text("provider_name IS NOT NULL"),
        set_={"last_used_at": func.now()},
    )


def _record_stmt(
    user_id: UUID, kind: SignInMethodKind, provider_name: str | None
) -> Insert:
    if (kind == SignInMethodKind.SSO) != (provider_name is not None):
        raise ValueError("Bug: only an SSO sign-in method names a provider")
    return _used_again(
        pg_insert(UserSignInMethod).values(
            user_id=user_id, kind=kind.value, provider_name=provider_name
        ),
        provider_name,
    )


async def record_sign_in_method(
    db_session: AsyncSession,
    user_id: UUID,
    kind: SignInMethodKind,
    provider_name: str | None = None,
) -> None:
    """Record that the user signed in this way, and commit."""
    await db_session.execute(_record_stmt(user_id, kind, provider_name))
    await db_session.commit()


def record_sign_in_method__no_commit(
    db_session: Session,
    user_id: UUID,
    kind: SignInMethodKind,
    provider_name: str | None = None,
) -> None:
    db_session.execute(_record_stmt(user_id, kind, provider_name))


async def set_password_sign_in__no_commit(
    db_session: AsyncSession, user_id: UUID, known: bool
) -> None:
    """For the transaction that writes a new password hash: the user has the
    PASSWORD method when a person holds the new password, and does not have
    it when the password is a random one."""
    await db_session.execute(
        _record_stmt(user_id, SignInMethodKind.PASSWORD, None)
        if known
        else _forget_password_stmt(user_id)
    )


async def record_password_sign_in(
    db_session: AsyncSession,
    user_id: UUID,
    verified_hash: str,
    upgraded_hash: str | None,
) -> bool:
    """Record that the user knows the password, after a sign-in with it, and
    store ``upgraded_hash`` when the hash needs an upgrade. Both only while
    ``verified_hash`` is still the stored hash: another request can replace
    it with a random one that nobody holds, and that one must stay. False
    when it was replaced: the sign-in must fail."""
    # The row lock makes this wait for a password write that is not yet
    # committed. Postgres then checks the hash again.
    locked = await db_session.execute(
        select(User.__table__.c.id)
        .where(
            User.__table__.c.id == user_id,
            User.__table__.c.hashed_password == verified_hash,
        )
        .with_for_update()
    )
    if locked.first() is None:
        await db_session.rollback()
        return False
    hashed_password = verified_hash
    if upgraded_hash is not None:
        await db_session.execute(
            update(User)
            .where(
                User.__table__.c.id == user_id,
                User.__table__.c.hashed_password == verified_hash,
            )
            .values(hashed_password=upgraded_hash)
        )
        hashed_password = upgraded_hash
    still_this_password = select(
        User.__table__.c.id, literal(SignInMethodKind.PASSWORD.value)
    ).where(
        User.__table__.c.id == user_id,
        User.__table__.c.hashed_password == hashed_password,
    )
    recorded = await db_session.execute(
        _used_again(
            pg_insert(UserSignInMethod).from_select(
                ["user_id", "kind"], still_this_password
            ),
            None,
        ).returning(_METHODS.id)
    )
    still_stored = recorded.first() is not None
    await db_session.commit()
    return still_stored


def fetch_sso_account_ids(
    db_session: Session, user_id: UUID, provider_name: str
) -> list[str]:
    """The subjects of a user's links to one provider."""
    links = OAuthAccount.__table__.c
    return list(
        db_session.scalars(
            select(links.account_id).where(
                links.user_id == user_id, links.oauth_name == provider_name
            )
        )
    )


def _forget_password_stmt(user_id: UUID) -> Delete:
    return delete(UserSignInMethod).where(
        _METHODS.user_id == user_id,
        _METHODS.kind == SignInMethodKind.PASSWORD.value,
    )


def fetch_user_sign_in_methods(
    db_session: Session, user_id: UUID
) -> list[UserSignInMethod]:
    """The user's sign-in methods, oldest first."""
    return list(
        db_session.scalars(
            select(UserSignInMethod)
            .where(UserSignInMethod.user_id == user_id)
            .order_by(UserSignInMethod.created_at, UserSignInMethod.id)
        ).all()
    )


def fetch_user_sign_in_method(
    db_session: Session, user_id: UUID, method_id: int
) -> UserSignInMethod | None:
    return db_session.scalar(
        select(UserSignInMethod).where(
            UserSignInMethod.id == method_id, UserSignInMethod.user_id == user_id
        )
    )


def delete_sso_sign_in_method__no_commit(
    db_session: Session, user_id: UUID, provider_name: str
) -> None:
    """Take a provider from a user: the method row, and the link that lets the
    provider's identity sign in to this account."""
    db_session.execute(
        delete(UserSignInMethod).where(
            _METHODS.user_id == user_id, _METHODS.provider_name == provider_name
        )
    )
    links = OAuthAccount.__table__.c
    db_session.execute(
        delete(OAuthAccount).where(
            links.user_id == user_id, links.oauth_name == provider_name
        )
    )
