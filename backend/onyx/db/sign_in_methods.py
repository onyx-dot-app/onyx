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
from onyx.db.models import OAuthAccount, SSOProvider, User, UserSignInMethod

_METHODS = UserSignInMethod.__table__.c


def _record_stmt(
    user_id: UUID,
    kind: SignInMethodKind,
    sso_provider_id: int | None = None,
    legacy_oauth_name: str | None = None,
) -> Insert:
    """A method that is already there only gets a new time of last use."""
    names_a_provider = sso_provider_id is not None or legacy_oauth_name is not None
    if (kind == SignInMethodKind.SSO) != names_a_provider or (
        sso_provider_id is not None and legacy_oauth_name is not None
    ):
        raise ValueError("Bug: an SSO sign-in method, and no other, has one provider")
    stmt = pg_insert(UserSignInMethod).values(
        user_id=user_id,
        kind=kind.value,
        sso_provider_id=sso_provider_id,
        legacy_oauth_name=legacy_oauth_name,
    )
    if sso_provider_id is not None:
        index_elements = ["user_id", "sso_provider_id"]
        index_where = "sso_provider_id IS NOT NULL"
    elif legacy_oauth_name is not None:
        index_elements = ["user_id", "legacy_oauth_name"]
        index_where = "legacy_oauth_name IS NOT NULL"
    else:
        index_elements = ["user_id", "kind"]
        index_where = "sso_provider_id IS NULL AND legacy_oauth_name IS NULL"
    return stmt.on_conflict_do_update(
        index_elements=index_elements,
        index_where=text(index_where),
        set_={"last_used_at": func.now()},
    )


async def record_sign_in_method(
    db_session: AsyncSession,
    user_id: UUID,
    kind: SignInMethodKind,
    *,
    sso_provider_id: int | None = None,
    legacy_oauth_name: str | None = None,
) -> None:
    """Record that the user signed in this way, and commit. An SSO sign-in
    gives its provider, or the oauth name of a login with no provider row."""
    await db_session.execute(
        _record_stmt(user_id, kind, sso_provider_id, legacy_oauth_name)
    )
    await db_session.commit()


def record_sign_in_method__no_commit(
    db_session: Session,
    user_id: UUID,
    kind: SignInMethodKind,
    *,
    sso_provider_id: int | None = None,
    legacy_oauth_name: str | None = None,
) -> None:
    db_session.execute(_record_stmt(user_id, kind, sso_provider_id, legacy_oauth_name))


async def set_password_sign_in__no_commit(
    db_session: AsyncSession, user_id: UUID, known: bool
) -> None:
    """For the transaction that writes a new password hash: the user has the
    PASSWORD method when a person holds the new password, and does not have
    it when the password is a random one."""
    await db_session.execute(
        _record_stmt(user_id, SignInMethodKind.PASSWORD)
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
        pg_insert(UserSignInMethod)
        .from_select(["user_id", "kind"], still_this_password)
        .on_conflict_do_update(
            index_elements=["user_id", "kind"],
            index_where=text("sso_provider_id IS NULL AND legacy_oauth_name IS NULL"),
            set_={"last_used_at": func.now()},
        )
        .returning(_METHODS.id)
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


def fetch_sign_in_method_oauth_name(
    db_session: Session, method: UserSignInMethod
) -> str | None:
    """The oauth_account.oauth_name of an SSO method, None for another kind."""
    if method.sso_provider_id is None:
        return method.legacy_oauth_name
    return db_session.scalar(
        select(SSOProvider.name).where(SSOProvider.id == method.sso_provider_id)
    )


def delete_sso_sign_in_method__no_commit(
    db_session: Session, user_id: UUID, method_id: int, oauth_name: str
) -> None:
    """Take a provider from a user: the method row, and the link that lets the
    provider's identity sign in to this account."""
    db_session.execute(
        delete(UserSignInMethod).where(
            _METHODS.user_id == user_id, _METHODS.id == method_id
        )
    )
    links = OAuthAccount.__table__.c
    db_session.execute(
        delete(OAuthAccount).where(
            links.user_id == user_id, links.oauth_name == oauth_name
        )
    )
