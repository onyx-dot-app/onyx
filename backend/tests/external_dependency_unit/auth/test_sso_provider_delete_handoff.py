"""Deleting a provider hands its users to the providers that remain. A row linked
to the old provider rejects a second provider's login, and once the old provider
is deleted the same login claims the row by email instead of creating a new one.
A renamed row stays closed until an admin opens the renamed-account claim
window, and a login whose provider was deleted mid-flight writes no link.
"""

from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi_users import exceptions
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

import onyx.auth.users as users_module
from onyx.auth.users import UserManager
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.enums import SignInMethodKind, SSOProviderType
from onyx.db.models import OAuthAccount, SSOProvider, User, UserSignInMethod
from onyx.db.sign_in_methods import (
    delete_sso_sign_in_method__no_commit,
    record_sign_in_method__no_commit,
)
from onyx.db.sso_provider import (
    PasswordSignIn,
    admin_has_enabled_provider_link,
    admin_sign_in_survives_provider_off,
    count_sso_provider_links,
    create_sso_provider,
    delete_sso_provider_links__no_commit,
    delete_sso_provider_row__no_commit,
    fetch_password_only_user_emails,
    fetch_sso_provider_stranded_user_emails,
    set_sso_provider_enabled,
    user_sign_in_survives_provider_off,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.security.store import _build_env_defaults
from shared_configs.contextvars import SESSION_TENANT_OVERRIDE_CONTEXTVAR
from tests.external_dependency_unit.conftest import create_test_user, delete_test_user

_OIDC_CONFIG = {
    "client_id": "client-id",
    "client_secret": "client-secret",
    "openid_config_url": "https://idp.example.com/.well-known/openid-configuration",
}


def _delete_provider(db_session: Session, provider_id: int) -> None:
    name = delete_sso_provider_row__no_commit(db_session, provider_id)
    delete_sso_provider_links__no_commit(db_session, name)
    db_session.commit()


def _create_provider(db_session: Session, prefix: str) -> SSOProvider:
    return create_sso_provider(
        db_session,
        name=f"{prefix}-{uuid4().hex[:8]}",
        display_name=prefix,
        provider_type=SSOProviderType.OIDC,
        config=dict(_OIDC_CONFIG),
        allowed_email_domains=[],
    )


def _attach_link(db_session: Session, user: User, oauth_name: str) -> None:
    db_session.add(
        OAuthAccount(
            user_id=user.id,
            oauth_name=oauth_name,
            account_id=f"sub-{uuid4().hex}",
            account_email=user.email,
            access_token="old-access-token",
            refresh_token="",
        )
    )
    # A sign-in through the provider writes both rows.
    provider_id = db_session.scalar(
        select(SSOProvider.id).where(SSOProvider.name == oauth_name)
    )
    record_sign_in_method__no_commit(
        db_session,
        user.id,
        SignInMethodKind.SSO,
        sso_provider_id=provider_id,
        legacy_oauth_name=oauth_name if provider_id is None else None,
        oauth_name=oauth_name,
    )
    db_session.commit()


def _knows_password(db_session: Session, *users: User) -> None:
    for user in users:
        record_sign_in_method__no_commit(db_session, user.id, SignInMethodKind.PASSWORD)
    db_session.commit()


def _link_names(db_session: Session, user: User) -> list[str]:
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(OAuthAccount.__table__.c.oauth_name).where(
                OAuthAccount.__table__.c.user_id == user.id
            )
        )
    )


async def _login(
    oauth_name: str,
    user_email: str,
    account_id: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    renamed_claim_open: bool = False,
    sso_provider_id: int | None = None,
) -> User:
    monkeypatch.setattr(users_module, "MULTI_TENANT", False)
    settings = _build_env_defaults().model_copy(
        update={"allow_renamed_account_claim": renamed_claim_open}
    )
    monkeypatch.setattr(
        users_module, "get_security_settings", lambda **_kwargs: settings
    )
    async with get_async_session_context_manager() as session:
        manager: UserManager = UserManager(
            SQLAlchemyUserDatabase(session, User, OAuthAccount)
        )
        return await manager.oauth_callback(
            oauth_name=oauth_name,
            access_token="new-access-token",
            account_id=account_id,
            account_email=user_email,
            associate_by_email=False,
            is_verified_by_default=True,
            sso_provider_id=sso_provider_id,
        )


def _cleanup(db_session: Session, users: list[User], provider_names: list[str]) -> None:
    db_session.rollback()
    db_session.execute(
        delete(OAuthAccount).where(
            OAuthAccount.__table__.c.user_id.in_([user.id for user in users])
        )
    )
    db_session.execute(delete(SSOProvider).where(SSOProvider.name.in_(provider_names)))
    for user in users:
        delete_test_user(db_session, user)
    db_session.commit()


@pytest.mark.asyncio
@pytest.mark.usefixtures("tenant_context")
async def test_deleting_old_provider_lets_new_provider_claim_the_account(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_provider = _create_provider(db_session, "old-idp")
    new_provider = _create_provider(db_session, "new-idp")
    old_name, new_name = old_provider.name, new_provider.name
    user: User = create_test_user(db_session, "sso_delete_handoff")
    bystander: User = create_test_user(db_session, "sso_delete_bystander")
    _attach_link(db_session, user, old_name)
    _attach_link(db_session, bystander, new_name)
    new_subject = f"sub-{uuid4().hex}"
    try:
        with pytest.raises(exceptions.UserAlreadyExists):
            await _login(new_name, user.email, new_subject, monkeypatch)

        _delete_provider(db_session, old_provider.id)

        assert _link_names(db_session, user) == []
        # Only the deleted provider's links go.
        assert _link_names(db_session, bystander) == [new_name]

        result: User = await _login(new_name, user.email, new_subject, monkeypatch)

        assert result.id == user.id
        assert _link_names(db_session, user) == [new_name]
    finally:
        _cleanup(db_session, [user, bystander], [old_name, new_name])


@pytest.mark.asyncio
@pytest.mark.usefixtures("tenant_context")
async def test_renamed_user_claims_only_through_the_admin_window(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_provider = _create_provider(db_session, "old-idp")
    new_provider = _create_provider(db_session, "new-idp")
    old_name, new_name = old_provider.name, new_provider.name
    user: User = create_test_user(db_session, "sso_delete_renamed")
    user.prior_emails = ["before-rename@example.com"]
    db_session.commit()
    _attach_link(db_session, user, old_name)
    new_subject = f"sub-{uuid4().hex}"
    try:
        counts = count_sso_provider_links(db_session, old_name)
        assert (counts.linked_users, counts.renamed_users) == (1, 1)

        _delete_provider(db_session, old_provider.id)

        with pytest.raises(exceptions.UserAlreadyExists):
            await _login(new_name, user.email, new_subject, monkeypatch)

        result: User = await _login(
            new_name, user.email, new_subject, monkeypatch, renamed_claim_open=True
        )

        assert result.id == user.id
        assert _link_names(db_session, user) == [new_name]
        db_session.expire_all()
        assert db_session.get(User, user.id) is not None
        assert user.prior_emails == ["before-rename@example.com"]
    finally:
        _cleanup(db_session, [user], [old_name, new_name])


@pytest.mark.asyncio
@pytest.mark.usefixtures("tenant_context")
async def test_login_for_a_deleted_provider_writes_no_link(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The callback resolved the provider before the delete finished, so its
    write phase must notice the row is gone instead of linking it again."""
    provider = _create_provider(db_session, "gone-idp")
    name, provider_id = provider.name, provider.id
    user: User = create_test_user(db_session, "sso_delete_inflight")
    try:
        _delete_provider(db_session, provider_id)

        with pytest.raises(OnyxError) as excinfo:
            await _login(
                name,
                user.email,
                f"sub-{uuid4().hex}",
                monkeypatch,
                sso_provider_id=provider_id,
            )

        assert excinfo.value.error_code is OnyxErrorCode.NOT_FOUND
        assert _link_names(db_session, user) == []
    finally:
        _cleanup(db_session, [user], [name])


@pytest.mark.asyncio
@pytest.mark.usefixtures("tenant_context")
async def test_provider_deleted_after_link_commit_cannot_accept_invitation(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _create_provider(db_session, "pending-idp")
    name, provider_id = provider.name, provider.id
    user = create_test_user(db_session, "sso_pending_invite")
    add_link = SQLAlchemyUserDatabase.add_oauth_account

    async def link_then_delete(
        adapter: SQLAlchemyUserDatabase[User, UUID], account: User, data: dict[str, Any]
    ) -> User:
        linked = await add_link(adapter, account, data)
        # The adapter committed the link and released the first provider lock.
        _delete_provider(db_session, provider_id)
        return linked

    monkeypatch.setattr(SQLAlchemyUserDatabase, "add_oauth_account", link_then_delete)
    token = SESSION_TENANT_OVERRIDE_CONTEXTVAR.set("public")
    try:
        with (
            patch(
                "onyx.utils.variable_functionality.global_version.is_ee_version",
                return_value=True,
            ),
            patch("ee.onyx.db.user_tenant_mapping.ensure_tenant_membership") as accept,
            pytest.raises(OnyxError) as excinfo,
        ):
            await _login(
                name,
                user.email,
                f"sub-{uuid4().hex}",
                monkeypatch,
                sso_provider_id=provider_id,
            )

        assert excinfo.value.error_code is OnyxErrorCode.NOT_FOUND
        accept.assert_not_called()
        assert _link_names(db_session, user) == []
    finally:
        SESSION_TENANT_OVERRIDE_CONTEXTVAR.reset(token)
        _cleanup(db_session, [user], [name])


@pytest.mark.usefixtures("tenant_context")
def test_stranded_users_have_no_other_enabled_provider(db_session: Session) -> None:
    provider = _create_provider(db_session, "only-idp")
    other = _create_provider(db_session, "other-idp")
    name, other_name = provider.name, other.name
    only_here: User = create_test_user(db_session, "sso_stranded_only")
    also_there: User = create_test_user(db_session, "sso_stranded_both")
    elsewhere: User = create_test_user(db_session, "sso_stranded_elsewhere")
    _attach_link(db_session, only_here, name)
    _attach_link(db_session, also_there, name)
    _attach_link(db_session, also_there, other_name)
    _attach_link(db_session, elsewhere, other_name)
    try:

        def stranded(password_auth_enabled: bool) -> list[str]:
            return fetch_sso_provider_stranded_user_emails(
                db_session,
                name,
                password_sign_in=PasswordSignIn(enabled=password_auth_enabled),
            )

        assert stranded(True) == [only_here.email]

        # A provider that is off is no way in, so its users count too.
        set_sso_provider_enabled(db_session, other.id, False)
        assert stranded(True) == sorted([only_here.email, also_there.email])

        # A user who knows a password has it as a way in, while password
        # login is on.
        _knows_password(db_session, only_here)
        assert stranded(True) == [also_there.email]
        assert stranded(False) == sorted([only_here.email, also_there.email])
    finally:
        _cleanup(db_session, [only_here, also_there, elsewhere], [name, other_name])


def test_provider_off_must_leave_an_admin_who_can_sign_in(db_session: Session) -> None:
    provider = _create_provider(db_session, "admin-idp")
    other = _create_provider(db_session, "admin-other-idp")
    name, other_name = provider.name, other.name
    sso_admin: User = create_test_user(db_session, "sso_admin_linked", is_admin=True)
    second_admin: User = create_test_user(db_session, "sso_admin_two", is_admin=True)
    _attach_link(db_session, sso_admin, name)
    _knows_password(db_session, second_admin)

    def survives(admins: list[User], password_auth_enabled: bool) -> bool:
        return admin_sign_in_survives_provider_off(
            db_session,
            name,
            [admin.id for admin in admins],
            PasswordSignIn(enabled=password_auth_enabled),
        )

    try:
        # The only admin signs in through the provider.
        assert survives([sso_admin], True) is False
        # Another admin has a password, which counts only with password login on.
        assert survives([sso_admin, second_admin], True) is True
        assert survives([sso_admin, second_admin], False) is False
        # No admin uses the provider, so turning it off changes nothing for them.
        assert survives([second_admin], False) is True

        # A link to another provider is a way in only while that provider is on.
        _attach_link(db_session, sso_admin, other_name)
        assert survives([sso_admin], False) is True
        set_sso_provider_enabled(db_session, other.id, False)
        assert survives([sso_admin], False) is False

        # An admin who registered with a password, then signed in through the
        # provider, keeps the password as a way in.
        _knows_password(db_session, sso_admin)
        assert survives([sso_admin], True) is True
        assert survives([sso_admin], False) is False
    finally:
        _cleanup(db_session, [sso_admin, second_admin], [name, other_name])


def test_password_login_off_strands_the_users_with_no_provider_link(
    db_session: Session,
) -> None:
    provider = _create_provider(db_session, "password-off-idp")
    name = provider.name
    password_user: User = create_test_user(db_session, "password_only")
    linked_user: User = create_test_user(db_session, "password_off_linked")
    inactive_user: User = create_test_user(db_session, "password_off_inactive")
    no_password_user: User = create_test_user(db_session, "password_off_unknown")
    _attach_link(db_session, linked_user, name)
    inactive_user.is_active = False
    db_session.commit()
    _knows_password(db_session, password_user, linked_user, inactive_user)

    try:
        stranded = fetch_password_only_user_emails(db_session)
        assert password_user.email in stranded
        assert linked_user.email not in stranded
        assert inactive_user.email not in stranded
        # An account that a JWT created has no link and no known password.
        assert no_password_user.email not in stranded
    finally:
        _cleanup(
            db_session,
            [password_user, linked_user, inactive_user, no_password_user],
            [name],
        )


def test_password_login_off_needs_an_admin_with_an_enabled_provider(
    db_session: Session,
) -> None:
    provider = _create_provider(db_session, "password-off-admin-idp")
    name = provider.name
    admin: User = create_test_user(db_session, "password_off_admin", is_admin=True)

    try:
        # The admin has only a password.
        assert admin_has_enabled_provider_link(db_session, [admin.id]) is False
        _attach_link(db_session, admin, name)
        assert admin_has_enabled_provider_link(db_session, [admin.id]) is True
        # A link is a way in only while its provider is on.
        set_sso_provider_enabled(db_session, provider.id, False)
        assert admin_has_enabled_provider_link(db_session, [admin.id]) is False
    finally:
        _cleanup(db_session, [admin], [name])


def test_provider_off_must_not_lock_out_the_admin_who_turns_it_off(
    db_session: Session,
) -> None:
    provider = _create_provider(db_session, "self-idp")
    other = _create_provider(db_session, "self-other-idp")
    name, other_name = provider.name, other.name
    admin: User = create_test_user(db_session, "self_lockout_admin", is_admin=True)

    def survives(
        password_auth_enabled: bool = False, email_domains: tuple[str, ...] = ()
    ) -> bool:
        return user_sign_in_survives_provider_off(
            db_session,
            name,
            admin.id,
            password_sign_in=PasswordSignIn(
                enabled=password_auth_enabled, email_domains=email_domains
            ),
        )

    try:
        # The admin does not sign in through the provider.
        assert survives() is True
        _attach_link(db_session, admin, name)
        assert survives() is False
        # A link to another provider is a way in only while that provider is on.
        _attach_link(db_session, admin, other_name)
        assert survives() is True
        set_sso_provider_enabled(db_session, other.id, False)
        assert survives() is False

        # The bug this guards: an admin who registered with a password and
        # then signed in through the provider has two ways in.
        _knows_password(db_session, admin)
        assert survives(password_auth_enabled=True) is True
        assert survives(password_auth_enabled=False) is False
        # A password sign-in checks the email domain list, so a password is
        # not a way in for an admin whose domain is not in it.
        own_domain = admin.email.rpartition("@")[2].lower()
        assert survives(True, email_domains=(own_domain,)) is True
        assert survives(True, email_domains=("other.example",)) is False
    finally:
        _cleanup(db_session, [admin], [name, other_name])


def test_saml_sign_in_counts_as_a_way_in(db_session: Session) -> None:
    """A SAML sign-in writes no oauth_account row. Its sign-in method row is
    what lets a SAML admin turn off password login."""
    provider = _create_provider(db_session, "saml-way-in-idp")
    name = provider.name
    admin: User = create_test_user(db_session, "saml_way_in_admin", is_admin=True)
    try:
        assert admin_has_enabled_provider_link(db_session, [admin.id]) is False
        record_sign_in_method__no_commit(
            db_session, admin.id, SignInMethodKind.SSO, sso_provider_id=provider.id
        )
        db_session.commit()
        assert admin_has_enabled_provider_link(db_session, [admin.id]) is True
        set_sso_provider_enabled(db_session, provider.id, False)
        assert admin_has_enabled_provider_link(db_session, [admin.id]) is False
    finally:
        _cleanup(db_session, [admin], [name])


def test_a_removed_sign_in_method_takes_its_link(db_session: Session) -> None:
    """The method row is the statement that the user signs in through the
    provider. The oauth_account row points at it and goes with it."""
    provider = _create_provider(db_session, "method-owns-link-idp")
    other = _create_provider(db_session, "method-owns-link-other-idp")
    name, other_name = provider.name, other.name
    user: User = create_test_user(db_session, "method_owns_link")
    try:
        _attach_link(db_session, user, name)
        _attach_link(db_session, user, other_name)
        method_id = db_session.scalar(
            select(UserSignInMethod.id).where(
                UserSignInMethod.user_id == user.id,
                UserSignInMethod.sso_provider_id == provider.id,
            )
        )
        assert method_id is not None

        delete_sso_sign_in_method__no_commit(db_session, user.id, method_id, name)
        db_session.commit()

        assert _link_names(db_session, user) == [other_name]

        # A provider delete removes its method rows, and they remove the links.
        _delete_provider(db_session, other.id)
        assert _link_names(db_session, user) == []
    finally:
        _cleanup(db_session, [user], [name, other_name])
