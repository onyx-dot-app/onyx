"""The first SSO provider arms password lockdown, and the first admin sign-in
through SSO turns password login off, unless an admin set password login first.
"""

import asyncio
from collections.abc import Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.auth.users import (
    apply_default_password_lockdown_on_sso_login,
    current_user,
)
from onyx.configs.constants import KV_DEFAULT_PASSWORD_LOCKDOWN_PENDING_KEY
from onyx.db.engine.sql_engine import get_session, get_session_with_current_tenant
from onyx.db.enums import AccountType, Permission, SSOProviderType
from onyx.db.models import SecuritySettings as SecuritySettingsRow
from onyx.db.models import SSOProvider, User
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.server.manage.sso.api import admin_router
from onyx.server.security import store as security_store
from onyx.server.security.models import SecuritySettingsOverrides
from onyx.server.security.store import (
    apply_patch,
    invalidate_security_cache,
    load_effective_uncached,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE


def _reset_security_settings() -> None:
    with get_session_with_current_tenant() as session:
        session.execute(delete(SecuritySettingsRow))
        session.commit()
    kv_store = get_kv_store()
    for kv_key in [
        *security_store.KV_BACKED_OVERRIDE_KEYS.values(),
        KV_DEFAULT_PASSWORD_LOCKDOWN_PENDING_KEY,
    ]:
        try:
            kv_store.delete(kv_key)
        except KvKeyNotFoundError:
            pass
    invalidate_security_cache(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)


def _is_armed() -> bool:
    try:
        return (
            get_kv_store().load(
                KV_DEFAULT_PASSWORD_LOCKDOWN_PENDING_KEY, refresh_cache=True
            )
            is True
        )
    except KvKeyNotFoundError:
        return False


def _user(permissions: list[str]) -> User:
    return User(
        email=f"lockdown-{uuid4().hex[:8]}@example.com",
        account_type=AccountType.STANDARD,
        effective_permissions=permissions,
        is_group_manager=False,
    )


def _sso_login(user: User) -> None:
    asyncio.run(apply_default_password_lockdown_on_sso_login(user))


@pytest.fixture()
def provider_names(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001 — requested for side-effect (tenant contextvar)
) -> Generator[list[str], None, None]:
    _reset_security_settings()
    names: list[str] = []
    yield names
    _reset_security_settings()
    db_session.rollback()
    if names:
        db_session.execute(delete(SSOProvider).where(SSOProvider.name.in_(names)))
    db_session.commit()


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(admin_router)
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(
        effective_permissions=[Permission.FULL_ADMIN_PANEL_ACCESS.value]
    )

    def override_get_session() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_session] = override_get_session
    with (
        patch("onyx.server.manage.sso.api.validate_idp_url", return_value=None),
        TestClient(app, raise_server_exceptions=False) as test_client,
    ):
        yield test_client
    app.dependency_overrides.clear()


def _provider_body(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "display_name": "Lockdown IdP",
        "provider_type": SSOProviderType.OIDC.value,
        "config": {
            "client_id": "client-id",
            "client_secret": "client-secret",
            "openid_config_url": "https://idp.example.com/.well-known/openid-configuration",
        },
        "allowed_email_domains": ["example.com"],
    }


def _create_provider(client: TestClient, provider_names: list[str]) -> None:
    name = f"lockdown-{uuid4().hex[:8]}"
    provider_names.append(name)
    response = client.post("/admin/sso/provider", json=_provider_body(name))
    assert response.status_code == 200, response.text


def _create_first_provider(client: TestClient, provider_names: list[str]) -> None:
    # A shared dev database can already hold providers, so the create sees none.
    with patch("onyx.server.manage.sso.api.fetch_sso_providers", return_value=[]):
        _create_provider(client, provider_names)


def test_first_admin_sso_login_turns_password_login_off(
    client: TestClient, provider_names: list[str]
) -> None:
    _create_first_provider(client, provider_names)
    assert _is_armed()
    assert load_effective_uncached().password_auth_enabled

    _sso_login(_user([]))
    assert load_effective_uncached().password_auth_enabled
    assert _is_armed()

    _sso_login(_user([Permission.FULL_ADMIN_PANEL_ACCESS.value]))
    assert not load_effective_uncached().password_auth_enabled
    assert not _is_armed()


def test_admin_choice_before_first_sso_login_wins(
    client: TestClient, provider_names: list[str]
) -> None:
    _create_first_provider(client, provider_names)
    apply_patch(
        SecuritySettingsOverrides(password_auth_enabled=True),
        {"password_auth_enabled"},
    )

    _sso_login(_user([Permission.FULL_ADMIN_PANEL_ACCESS.value]))
    assert load_effective_uncached().password_auth_enabled
    assert not _is_armed()


def test_later_provider_does_not_arm(
    client: TestClient, provider_names: list[str]
) -> None:
    # A second enabled provider needs an Enterprise license, which CI does not have.
    with patch(
        "onyx.server.manage.sso.api._require_enterprise_tier_for_additional_enabled_provider"
    ):
        _create_provider(client, provider_names)
        _reset_security_settings()

        _create_provider(client, provider_names)
    assert not _is_armed()

    _sso_login(_user([Permission.FULL_ADMIN_PANEL_ACCESS.value]))
    assert load_effective_uncached().password_auth_enabled


def test_failed_first_create_disarms(
    client: TestClient,
    provider_names: list[str],  # noqa: ARG001 — requested for the settings reset
) -> None:
    with patch("onyx.server.manage.sso.api.fetch_sso_providers", return_value=[]):
        response = client.post(
            "/admin/sso/provider", json=_provider_body("Not A Valid Name")
        )
    assert response.status_code == 400, response.text
    assert not _is_armed()


def test_failed_create_keeps_flag_of_concurrent_first_create(
    client: TestClient,
    provider_names: list[str],  # noqa: ARG001 — requested for the settings reset
) -> None:
    all_provider_reads: list[bool] = []

    def fetch(_db_session: Session, enabled_only: bool) -> list[Any]:
        if enabled_only:
            return []
        all_provider_reads.append(True)
        # The second read sees a provider that a concurrent request committed.
        return [] if len(all_provider_reads) == 1 else [SimpleNamespace()]

    with patch("onyx.server.manage.sso.api.fetch_sso_providers", side_effect=fetch):
        response = client.post(
            "/admin/sso/provider", json=_provider_body("Not A Valid Name")
        )
    assert response.status_code == 400, response.text
    assert len(all_provider_reads) == 2
    assert _is_armed()
