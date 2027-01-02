"""With REQUIRE_EMAIL_VERIFICATION on a single-tenant deployment, a password
registrant gets no admin access and no API access until they verify their
email. The first verified user becomes the admin; later ones do not."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi.security import OAuth2PasswordRequestForm
from fastapi_users.exceptions import InvalidVerifyToken
from fastapi_users.jwt import generate_jwt
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import onyx.auth.users as users_module
import onyx.db.users as db_users_module
from onyx.auth.schemas import UserCreate
from onyx.auth.users import UserManager, double_check_user, is_user_admin
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.models import OAuthAccount, User, User__UserGroup, UserGroup
from onyx.db.users import DEFAULT_BASIC_GROUP_NAME, get_user_by_email
from onyx.error_handling.exceptions import OnyxError
from onyx.server.security.models import SecuritySettings
from onyx.server.security.store import _build_env_defaults
from onyx.server.utils import BasicAuthenticationError
from tests.external_dependency_unit.conftest import delete_test_users_and_owned_rows

_PASSWORD = "Verified-First-Admin-1!"
_VERIFY_SECRET = "verified-first-admin-test-secret-0123456789"


@pytest.fixture
def emails(db_session: Session) -> Generator[list[str], None, None]:
    created: list[str] = []
    yield created
    db_session.expire_all()
    users = [u for u in (get_user_by_email(e, db_session) for e in created) if u]
    delete_test_users_and_owned_rows(db_session, [u.id for u in users], created)


@pytest.fixture
def verification_required(monkeypatch: pytest.MonkeyPatch, emails: list[str]) -> None:
    monkeypatch.setattr(users_module, "MULTI_TENANT", False)
    monkeypatch.setattr(
        users_module, "get_security_settings", lambda **_kwargs: _build_env_defaults()
    )
    monkeypatch.setattr(users_module, "workspace_invite_only_enabled", lambda: False)
    monkeypatch.setattr(users_module, "user_needs_to_be_verified", lambda: True)
    monkeypatch.setattr(users_module, "ADMIN_WAITS_FOR_VERIFICATION", True)
    monkeypatch.setattr(UserManager, "verification_token_secret", _VERIFY_SECRET)

    # The shared dev database can already hold verified admins, so only the
    # users of this test count as existing admins.
    def verified_admin_exists(db_session: Session, *, other_than: UUID) -> bool:
        for email in emails:
            user = get_user_by_email(email, db_session)
            if (
                user is not None
                and user.id != other_than
                and user.is_verified
                and user.is_active
                and is_user_admin(user)
            ):
                return True
        return False

    def admin_exists(db_session: Session, *, other_than: UUID) -> bool:
        for email in emails:
            user = get_user_by_email(email, db_session)
            if user is not None and user.id != other_than and is_user_admin(user):
                return True
        return False

    monkeypatch.setattr(db_users_module, "verified_admin_exists", verified_admin_exists)
    monkeypatch.setattr(db_users_module, "admin_exists", admin_exists)
    monkeypatch.setattr(users_module, "admin_exists", admin_exists)


async def _register(
    monkeypatch: pytest.MonkeyPatch,
    email: str,
    user_counts: list[int],
    *,
    verified: bool = False,
) -> User:
    # Counts seen by create() and then on_after_register().
    monkeypatch.setattr(
        users_module, "get_user_count", AsyncMock(side_effect=user_counts)
    )
    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        if verified:
            # The trusted path of SSO and JWT provisioning.
            return await manager.create(
                UserCreate(email=email, password=_PASSWORD, is_verified=True)
            )
        return await manager.create(
            UserCreate(email=email, password=_PASSWORD), safe=True
        )


async def _verify(user: User, password: str = _PASSWORD) -> None:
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
        await manager.verify(token, password)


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

    await _verify(registered)
    verified = _reload(db_session, first)
    assert verified.is_verified
    assert is_user_admin(verified)
    assert await double_check_user(verified) is verified

    # A later registrant gets neither admin before nor after verifying.
    later = await _register(monkeypatch, second, [0, 1])
    assert not is_user_admin(_reload(db_session, second))
    await _verify(later)
    assert not is_user_admin(_reload(db_session, second))


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_lost_first_admin_grant_is_repaired_at_login(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"lost_grant_{uuid4().hex[:8]}@example.com"
    emails.append(email)
    registered = await _register(monkeypatch, email, [0, 1])

    # The verify request commits is_verified, then the grant hits a lock
    # timeout.
    def lock_times_out(_db_session: Session) -> None:
        raise OperationalError("SELECT pg_advisory_xact_lock", {}, Exception())

    with monkeypatch.context() as lock_patch:
        lock_patch.setattr(db_users_module, "lock_group_membership", lock_times_out)
        with pytest.raises(OperationalError):
            await _verify(registered)
    stranded = _reload(db_session, email)
    assert stranded.is_verified
    assert not is_user_admin(stranded)

    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        await manager.on_after_login(stranded)
    assert is_user_admin(_reload(db_session, email))


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_login_does_not_replace_a_deactivated_admin(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = f"deactivated_admin_{uuid4().hex[:8]}@example.com"
    member = f"basic_member_{uuid4().hex[:8]}@example.com"
    emails.extend([admin, member])
    await _register(monkeypatch, admin, [0, 1], verified=True)
    await _register(monkeypatch, member, [1, 2], verified=True)
    assert is_user_admin(_reload(db_session, admin))

    # SCIM deactivates the only admin, so no active verified admin remains.
    _reload(db_session, admin).is_active = False
    db_session.commit()

    basic = _reload(db_session, member)
    assert basic.is_verified
    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        await manager.on_after_login(basic)
    assert not is_user_admin(_reload(db_session, member))


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_verified_signup_after_unverified_one_is_admin(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    abandoned = f"abandoned_{uuid4().hex[:8]}@example.com"
    sso = f"sso_first_{uuid4().hex[:8]}@example.com"
    sso_later = f"sso_later_{uuid4().hex[:8]}@example.com"
    emails.extend([abandoned, sso, sso_later])

    # An unverified registrant does not hold the first admin.
    await _register(monkeypatch, abandoned, [0, 1])
    await _register(monkeypatch, sso, [1, 2], verified=True)
    assert is_user_admin(_reload(db_session, sso))
    assert not is_user_admin(_reload(db_session, abandoned))

    await _register(monkeypatch, sso_later, [2, 3], verified=True)
    assert not is_user_admin(_reload(db_session, sso_later))


def _in_basic_group(db_session: Session, user_id: UUID) -> bool:
    return (
        db_session.query(User__UserGroup)
        .join(UserGroup, UserGroup.id == User__UserGroup.user_group_id)
        .filter(
            User__UserGroup.user_id == user_id,
            UserGroup.name == DEFAULT_BASIC_GROUP_NAME,
            UserGroup.is_default.is_(True),
        )
        .first()
        is not None
    )


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_verification_keeps_group_changes_made_before_it(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = f"existing_admin_{uuid4().hex[:8]}@example.com"
    pending = f"pending_{uuid4().hex[:8]}@example.com"
    emails.extend([admin, pending])
    await _register(monkeypatch, admin, [0, 1], verified=True)
    assert is_user_admin(_reload(db_session, admin))

    registered = await _register(monkeypatch, pending, [1, 2])
    assert _in_basic_group(db_session, registered.id)
    # An admin takes the pending user out of Basic before they verify.
    db_session.query(User__UserGroup).filter(
        User__UserGroup.user_id == registered.id
    ).delete()
    db_session.commit()

    await _verify(registered)
    db_session.expire_all()
    assert not _in_basic_group(db_session, registered.id)
    assert not is_user_admin(_reload(db_session, pending))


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
async def test_verification_refused_when_settings_cannot_be_read(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"settings_down_{uuid4().hex[:8]}@example.com"
    emails.append(email)
    registered = await _register(monkeypatch, email, [5, 6])

    # The fallback defaults allow every domain; a strict read must not use them.
    def settings_read_fails(**kwargs: Any) -> SecuritySettings:
        if kwargs.get("allow_fallback", True):
            return _build_env_defaults()
        raise RuntimeError("settings read failed")

    monkeypatch.setattr(users_module, "get_security_settings", settings_read_fails)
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
    monkeypatch.setattr(users_module, "ADMIN_WAITS_FOR_VERIFICATION", False)
    monkeypatch.setattr(users_module, "get_default_admin_user_emails", lambda: [email])

    registered = await _register(monkeypatch, email, [5, 6])
    assert not is_user_admin(_reload(db_session, email))

    await _verify(registered)
    assert is_user_admin(_reload(db_session, email))


async def _password_works(email: str) -> bool:
    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        credentials = OAuth2PasswordRequestForm(username=email, password=_PASSWORD)
        return await manager.authenticate(credentials) is not None


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_link_without_the_password_does_not_verify(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"registered_by_stranger_{uuid4().hex[:8]}@example.com"
    emails.append(email)
    registered = await _register(monkeypatch, email, [0, 1])

    with pytest.raises(OnyxError) as excinfo:
        await _verify(registered, password="Not-The-Password-1!")
    assert excinfo.value.detail == users_module.VERIFY_WRONG_PASSWORD_CODE
    unverified = _reload(db_session, email)
    assert not unverified.is_verified
    assert not is_user_admin(unverified)


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_deactivated_account_cannot_verify(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"deactivated_{uuid4().hex[:8]}@example.com"
    emails.append(email)
    registered = await _register(monkeypatch, email, [0, 1])
    _reload(db_session, email).is_active = False
    db_session.commit()

    with pytest.raises(InvalidVerifyToken):
        await _verify(registered)
    assert not _reload(db_session, email).is_verified


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_email_link_sign_in_removes_the_registrants_password(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"claimed_by_owner_{uuid4().hex[:8]}@example.com"
    emails.append(email)
    await _register(monkeypatch, email, [0, 1])
    assert await _password_works(email)

    revoke = AsyncMock()
    monkeypatch.setattr(UserManager, "revoke_sessions", revoke)
    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        await manager.magic_link_login(email)

    owner = _reload(db_session, email)
    assert owner.is_verified
    assert is_user_admin(owner)
    revoke.assert_awaited_once()
    assert not await _password_works(email)


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_email_link_keeps_the_password_when_verification_is_off(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"normal_password_user_{uuid4().hex[:8]}@example.com"
    emails.append(email)
    monkeypatch.setattr(users_module, "user_needs_to_be_verified", lambda: False)
    monkeypatch.setattr(users_module, "ADMIN_WAITS_FOR_VERIFICATION", False)
    await _register(monkeypatch, email, [5, 6])

    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        await manager.magic_link_login(email)

    assert _reload(db_session, email).is_verified
    assert await _password_works(email)


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_sso_sign_in_removes_the_registrants_password(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"claimed_by_sso_{uuid4().hex[:8]}@example.com"
    emails.append(email)
    await _register(monkeypatch, email, [0, 1])

    revoke = AsyncMock()
    monkeypatch.setattr(UserManager, "revoke_sessions", revoke)
    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        await manager.oauth_callback(
            "openid",
            "access-token",
            f"subject-{uuid4().hex}",
            email,
            associate_by_email=True,
            is_verified_by_default=True,
        )

    assert _reload(db_session, email).is_verified
    revoke.assert_awaited_once()
    assert not await _password_works(email)


@pytest.mark.usefixtures("tenant_context", "verification_required")
@pytest.mark.asyncio
async def test_owner_of_a_squatted_address_becomes_the_admin(
    db_session: Session, emails: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stranger registers the owner's address. The owner resets the password
    by email, and then the link makes them the admin."""
    email = f"squatted_{uuid4().hex[:8]}@example.com"
    emails.append(email)
    registered = await _register(monkeypatch, email, [0, 1])
    owner_password = "Owner-Password-2!"

    with pytest.raises(OnyxError):
        await _verify(registered, password=owner_password)

    tokens: list[str] = []

    async def capture(_self: UserManager, _user: User, token: str, *_args: Any) -> None:
        tokens.append(token)

    monkeypatch.setattr(UserManager, "on_after_forgot_password", capture)
    monkeypatch.setattr(UserManager, "reset_password_token_secret", _VERIFY_SECRET)
    async with get_async_session_context_manager() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User, OAuthAccount))
        await manager.forgot_password(await manager.get_by_email(email))
        await manager.reset_password(tokens[0], owner_password)
    assert not is_user_admin(_reload(db_session, email))

    await _verify(registered, password=owner_password)
    assert is_user_admin(_reload(db_session, email))
    assert not await _password_works(email)
