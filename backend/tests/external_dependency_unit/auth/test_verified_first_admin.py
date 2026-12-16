"""With REQUIRE_EMAIL_VERIFICATION on a single-tenant deployment, a password
registrant gets no admin access and no API access until they verify their
email. The first verified registrant becomes the admin; later ones do not."""

from collections.abc import Generator
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi_users.jwt import generate_jwt
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from sqlalchemy.orm import Session

import onyx.auth.users as users_module
import onyx.db.users as db_users_module
from onyx.auth.schemas import UserCreate
from onyx.auth.users import UserManager, double_check_user, is_user_admin
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.models import OAuthAccount, User
from onyx.db.users import get_user_by_email
from onyx.error_handling.exceptions import OnyxError
from onyx.server.security.store import _build_env_defaults
from onyx.server.utils import BasicAuthenticationError
from tests.external_dependency_unit.conftest import delete_test_users_and_owned_rows

_PASSWORD = "Verified-First-Admin-1!"


@pytest.fixture
def verification_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(users_module, "MULTI_TENANT", False)
    monkeypatch.setattr(
        users_module, "get_security_settings", lambda **_kwargs: _build_env_defaults()
    )
    monkeypatch.setattr(users_module, "workspace_invite_only_enabled", lambda: False)
    monkeypatch.setattr(users_module, "user_needs_to_be_verified", lambda: True)


@pytest.fixture
def emails(db_session: Session) -> Generator[list[str], None, None]:
    created: list[str] = []
    yield created
    db_session.expire_all()
    users = [u for u in (get_user_by_email(e, db_session) for e in created) if u]
    delete_test_users_and_owned_rows(db_session, [u.id for u in users], created)


async def _register(
    monkeypatch: pytest.MonkeyPatch, email: str, user_counts: list[int]
) -> User:
    # Counts seen by create() and then on_after_register().
    monkeypatch.setattr(
        users_module, "get_user_count", AsyncMock(side_effect=user_counts)
    )
    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        return await manager.create(
            UserCreate(email=email, password=_PASSWORD), safe=True
        )


async def _verify(user: User) -> None:
    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        token = generate_jwt(
            {
                "sub": str(user.id),
                "email": user.email,
                "aud": manager.verification_token_audience,
            },
            manager.verification_token_secret,
            manager.verification_token_lifetime_seconds,
        )
        await manager.verify(token)


def _reload(db_session: Session, email: str) -> User:
    db_session.expire_all()
    user = get_user_by_email(email, db_session)
    if user is None:
        raise AssertionError(f"No user row for {email}")
    return user


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_first_registrant_is_admin_only_after_verification(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = f"first_admin_{uuid4().hex[:8]}@example.com"
    second = f"second_user_{uuid4().hex[:8]}@example.com"
    emails.extend([first, second])

    registered = await _register(monkeypatch, first, [0, 1])
    unverified = _reload(db_session, first)
    assert not unverified.is_verified
    assert not is_user_admin(unverified)
    with pytest.raises(BasicAuthenticationError):
        await double_check_user(unverified)

    # The shared dev database may already hold verified admins.
    monkeypatch.setattr(
        db_users_module, "verified_admin_exists", lambda *_a, **_k: False
    )
    await _verify(registered)
    verified = _reload(db_session, first)
    assert verified.is_verified
    assert is_user_admin(verified)
    assert await double_check_user(verified) is verified
    monkeypatch.undo()

    # A later registrant gets neither admin before nor after verifying.
    monkeypatch.setattr(users_module, "MULTI_TENANT", False)
    monkeypatch.setattr(
        users_module, "get_security_settings", lambda **_kwargs: _build_env_defaults()
    )
    monkeypatch.setattr(users_module, "workspace_invite_only_enabled", lambda: False)
    monkeypatch.setattr(users_module, "user_needs_to_be_verified", lambda: True)
    later = await _register(monkeypatch, second, [0, 1])
    assert not is_user_admin(_reload(db_session, second))
    await _verify(later)
    assert not is_user_admin(_reload(db_session, second))


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_verification_rechecks_allowed_email_domains(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"domain_check_{uuid4().hex[:8]}@example.com"
    emails.append(email)
    registered = await _register(monkeypatch, email, [5, 6])

    restricted = _build_env_defaults().model_copy(
        update={"valid_email_domains": ("allowed.example",)}
    )
    monkeypatch.setattr(users_module, "get_security_settings", lambda **_k: restricted)
    with pytest.raises(OnyxError):
        await _verify(registered)
    assert not _reload(db_session, email).is_verified


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_seeded_admin_email_needs_verification_even_when_not_required(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"seeded_admin_{uuid4().hex[:8]}@example.com"
    emails.append(email)
    monkeypatch.setattr(users_module, "user_needs_to_be_verified", lambda: False)
    monkeypatch.setattr(users_module, "get_default_admin_user_emails", lambda: [email])

    registered = await _register(monkeypatch, email, [5, 6])
    assert not is_user_admin(_reload(db_session, email))

    await _verify(registered)
    assert is_user_admin(_reload(db_session, email))
