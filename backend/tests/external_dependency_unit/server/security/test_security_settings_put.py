"""PUT /admin/security tests.

Invokes the handler directly with a Request shim — exercises merge and
lock-serialization semantics against the real DB + Redis lock without HTTP
framing.
"""

import asyncio
import json
import threading
from collections.abc import Generator
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from fastapi import Request
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.auth.schemas import UserCreate
from onyx.auth.users import UserManager
from onyx.configs.constants import (
    KV_ALLOW_RENAMED_ACCOUNT_CLAIM_KEY,
    KV_ALLOW_SAME_PROVIDER_SUBJECT_RELINK_KEY,
    KV_PASSWORD_AUTH_ENABLED_KEY,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import SecuritySettings as SecuritySettingsRow
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.server.security import api as security_api
from onyx.server.security import store as security_store
from onyx.server.security.api import (
    get_pinned_fields_endpoint,
    put_security_settings_endpoint,
)
from onyx.server.security.models import SecuritySettings, SecuritySettingsOverrides
from onyx.server.security.store import (
    _build_env_defaults,
    _install_cache_for_test,
    invalidate_security_cache,
)
from onyx.server.settings.models import Tier
from onyx.utils.audit import DEFAULT_AUDIT_EVENT_CATEGORIES, AuditEventCategory
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


class _FakeRequest:
    """Stand-in for fastapi.Request — the handler only awaits ``.body()``."""

    def __init__(self, body_bytes: bytes) -> None:
        self._body = body_bytes

    async def body(self) -> bytes:
        return self._body


# The `_: User` Depends param is unread; direct invocation bypasses Depends.
_PLACEHOLDER_USER: User = cast(User, None)


def _put(body: dict[str, Any] | bytes) -> Any:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    request = cast(Request, _FakeRequest(raw))
    return asyncio.run(put_security_settings_endpoint(request, user=_PLACEHOLDER_USER))


def _load_row_as_dict() -> dict[str, Any] | None:
    """Singleton row as a dict of only explicitly-set overrides, or None."""
    with get_session_with_current_tenant() as session:
        row = session.execute(select(SecuritySettingsRow)).scalar_one_or_none()
    if row is None:
        return None
    overrides = SecuritySettingsOverrides.model_validate(row, from_attributes=True)
    return overrides.model_dump(exclude_none=True)


def _delete_security_settings_row() -> None:
    with get_session_with_current_tenant() as session:
        session.execute(delete(SecuritySettingsRow))
        session.commit()


def _load_kv(kv_key: str) -> Any:
    """Raw KV value of a KV-backed override, or "missing" when the key is absent."""
    try:
        return get_kv_store().load(kv_key, refresh_cache=True)
    except KvKeyNotFoundError:
        return "missing"


def _delete_kv(kv_key: str) -> None:
    try:
        get_kv_store().delete(kv_key)
    except KvKeyNotFoundError:
        pass


def _delete_kv_backed_overrides() -> None:
    kv_key: str
    for kv_key in security_store.KV_BACKED_OVERRIDE_KEYS.values():
        _delete_kv(kv_key)


@pytest.fixture(autouse=True)
def _clean_db_and_cache(
    db_session: Session,  # noqa: ARG001 — requested for side-effect (SQL engine init)
    tenant_context: None,  # noqa: ARG001 — requested for side-effect (tenant contextvar)
) -> Generator[None, None, None]:
    _delete_security_settings_row()
    invalidate_security_cache(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    import time as _time

    _install_cache_for_test(ttl=10.0, timer=_time.monotonic)
    _delete_kv_backed_overrides()
    yield
    _delete_security_settings_row()
    _delete_kv_backed_overrides()
    invalidate_security_cache(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)


def test_put_writes_only_explicit_fields() -> None:
    """Absent fields must not appear as non-null columns in the row."""
    _put({"user_directory_admin_only": True})

    assert _load_row_as_dict() == {"user_directory_admin_only": True}


def test_put_explicit_null_clears_previously_set_field() -> None:
    """Explicit null clears the column to NULL (loader falls back to env)."""
    _put({"user_directory_admin_only": True})
    assert _load_row_as_dict() == {"user_directory_admin_only": True}

    _put({"user_directory_admin_only": None})
    # Row exists but every column is NULL → empty dict after exclude_none.
    assert _load_row_as_dict() == {}


def test_put_cross_field_validation_against_effective_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A payload that's individually valid but violates the merged invariant
    (min > max) must be rejected with INVALID_INPUT."""
    from onyx.configs import app_configs

    # Force env max=8 so payload min=10 violates after merge.
    monkeypatch.setattr(app_configs, "PASSWORD_MAX_LENGTH", 8, raising=False)

    with pytest.raises(OnyxError) as exc_info:
        _put({"password_min_length": 10})
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT

    assert _load_row_as_dict() is None


def test_put_accepts_password_min_length_zero() -> None:
    """``password_min_length=0`` is valid; the merge must not coerce it
    away via a truthy fallback."""
    result = _put({"password_min_length": 0})
    assert result.password_min_length == 0

    assert _load_row_as_dict() == {"password_min_length": 0}


def test_put_extra_field_rejected_as_invalid_input() -> None:
    with pytest.raises(OnyxError) as exc_info:
        _put({"this_field_does_not_exist": True})
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_put_malformed_json_rejected_as_invalid_input() -> None:
    with pytest.raises(OnyxError) as exc_info:
        _put(b"{not valid json")
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_put_non_object_body_rejected_as_invalid_input() -> None:
    with pytest.raises(OnyxError) as exc_info:
        _put(b"[1, 2, 3]")
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_put_single_tenant_allows_operator_locked_fields() -> None:
    """In single-tenant deployments, no fields are operator-locked."""
    result = _put({"password_min_length": 12, "mask_credential_prefix": False})
    assert result.password_min_length == 12
    assert result.mask_credential_prefix is False


def test_put_rejects_max_length_below_floor() -> None:
    """``password_max_length`` is floored at PASSWORD_MAX_LENGTH_FLOOR."""
    with pytest.raises(OnyxError) as exc_info:
        _put({"password_max_length": 3})
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert _load_row_as_dict() is None


def test_put_multi_tenant_rejects_operator_locked_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An operator-locked key in payload returns INSUFFICIENT_PERMISSIONS."""
    monkeypatch.setattr(security_api, "MULTI_TENANT", True)
    monkeypatch.setattr(security_store, "MULTI_TENANT", True)

    with pytest.raises(OnyxError) as exc_info:
        _put({"password_min_length": 12})
    assert exc_info.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS

    assert _load_row_as_dict() is None


def test_put_multi_tenant_accepts_tenant_editable_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Payload with only tenant-editable keys succeeds in multi-tenant mode."""
    monkeypatch.setattr(security_api, "MULTI_TENANT", True)
    monkeypatch.setattr(security_store, "MULTI_TENANT", True)

    result = _put({"user_directory_admin_only": True})
    assert result.user_directory_admin_only is True

    assert _load_row_as_dict() == {"user_directory_admin_only": True}


def test_put_multi_tenant_rejects_llm_env_injection_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """llm_custom_config_env_injection cannot be changed on multi-tenant."""
    monkeypatch.setattr(security_api, "MULTI_TENANT", True)
    monkeypatch.setattr(security_store, "MULTI_TENANT", True)

    with pytest.raises(OnyxError) as exc_info:
        _put({"llm_custom_config_env_injection": True})
    assert exc_info.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    assert "llm_custom_config_env_injection" in str(exc_info.value)

    assert _load_row_as_dict() is None


def test_put_single_tenant_changes_llm_env_injection() -> None:
    """On single-tenant the setting is editable: off, then back to on."""
    result = _put({"llm_custom_config_env_injection": False})
    assert result.llm_custom_config_env_injection is False
    assert _load_row_as_dict() == {"llm_custom_config_env_injection": False}

    result = _put({"llm_custom_config_env_injection": True})
    assert result.llm_custom_config_env_injection is True


def _put_in_thread(body: dict[str, Any], errors: list[BaseException]) -> None:
    # Threads don't inherit contextvars; re-establish before the PUT.
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)
    try:
        _put(body)
    except BaseException as e:  # noqa: BLE001
        errors.append(e)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


def test_concurrent_puts_disjoint_fields_both_land() -> None:
    """Two concurrent writers updating different keys must both persist."""
    errors: list[BaseException] = []
    t1 = threading.Thread(
        target=_put_in_thread,
        args=({"user_directory_admin_only": True}, errors),
    )
    t2 = threading.Thread(
        target=_put_in_thread,
        args=({"track_external_idp_expiry": True}, errors),
    )
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert errors == []
    assert _load_row_as_dict() == {
        "user_directory_admin_only": True,
        "track_external_idp_expiry": True,
    }


def test_concurrent_puts_under_invariant_pressure_never_corrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two writers racing on fields whose combination could break the
    min<=max invariant: the lock serializes them and the post-merge
    validator rejects the loser. Persisted state is never invalid.
    """
    from onyx.configs import app_configs

    # Pin env so natural defaults don't accidentally satisfy a bad ordering.
    monkeypatch.setattr(app_configs, "PASSWORD_MIN_LENGTH", 8, raising=False)
    monkeypatch.setattr(app_configs, "PASSWORD_MAX_LENGTH", 64, raising=False)

    errors: list[BaseException] = []
    t_min = threading.Thread(
        target=_put_in_thread,
        args=({"password_min_length": 20}, errors),
    )
    t_max = threading.Thread(
        target=_put_in_thread,
        args=({"password_max_length": 10}, errors),
    )
    t_min.start()
    t_max.start()
    t_min.join()
    t_max.join()

    # Exactly one writer wins; the other sees the merged state and is rejected.
    rejections = [
        e
        for e in errors
        if isinstance(e, OnyxError) and e.error_code is OnyxErrorCode.INVALID_INPUT
    ]
    assert len(rejections) == 1
    assert len(errors) == 1

    stored = _load_row_as_dict() or {}
    env = _build_env_defaults()
    effective_min = stored.get("password_min_length", env.password_min_length)
    effective_max = stored.get("password_max_length", env.password_max_length)
    assert effective_min <= effective_max


def test_apply_patch_strips_operator_locked_in_multi_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Belt-and-braces: the write itself strips operator-locked fields in
    multi-tenant, even if a future caller bypasses the API-layer rejection.
    """
    monkeypatch.setattr(security_store, "MULTI_TENANT", True)

    security_store.apply_patch(
        SecuritySettingsOverrides(
            user_directory_admin_only=True,
            password_min_length=12,
            mask_credential_prefix=False,
        ),
        present_keys={
            "user_directory_admin_only",
            "password_min_length",
            "mask_credential_prefix",
        },
    )

    assert _load_row_as_dict() == {"user_directory_admin_only": True}


# -----------------------------------------------------------------------------
# Password auth kill switch: KV-backed (never a row column) and unable to
# strand the instance. The guard keys on the global enabled-provider count, so
# the count source is patched rather than relying on the shared DB's rows.
# -----------------------------------------------------------------------------


def _patch_enabled_providers(
    monkeypatch: pytest.MonkeyPatch, providers: list[object]
) -> None:
    monkeypatch.setattr(
        security_store,
        "fetch_sso_providers",
        lambda *_a, **_kw: providers,
    )


def _patch_admin_sso_link(monkeypatch: pytest.MonkeyPatch, linked: bool) -> None:
    monkeypatch.setattr(
        security_store,
        "admin_has_enabled_provider_link",
        lambda *_a, **_kw: linked,
    )


def test_put_rejects_disabling_auth_with_no_enabled_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lockout guard: with no SSO fallback, turning off password auth would
    lock everyone out, so the save is refused and nothing persists."""
    _patch_enabled_providers(monkeypatch, [])

    with pytest.raises(OnyxError) as exc_info:
        _put({"password_auth_enabled": False})
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert _load_row_as_dict() is None
    assert _load_kv(KV_PASSWORD_AUTH_ENABLED_KEY) == "missing"


def test_put_allows_disabling_auth_with_enabled_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The override persists in the KV store, never as a row column."""
    _patch_enabled_providers(monkeypatch, [object()])
    _patch_admin_sso_link(monkeypatch, True)

    result = _put({"password_auth_enabled": False})
    assert result.password_auth_enabled is False
    assert _load_kv(KV_PASSWORD_AUTH_ENABLED_KEY) is False
    assert _load_row_as_dict() == {}


def test_put_rejects_disabling_auth_when_no_admin_signs_in_through_sso(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider is on, but no admin has a link to one: with password login
    off no admin can sign in to turn it on again, so the save is refused."""
    _patch_enabled_providers(monkeypatch, [object()])
    _patch_admin_sso_link(monkeypatch, False)

    with pytest.raises(OnyxError) as exc_info:
        _put({"password_auth_enabled": False})
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert _load_kv(KV_PASSWORD_AUTH_ENABLED_KEY) == "missing"


def test_put_explicit_null_clears_kill_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clearing the override restores the env default (enabled)."""
    _patch_enabled_providers(monkeypatch, [object()])
    _patch_admin_sso_link(monkeypatch, True)
    _put({"password_auth_enabled": False})

    result = _put({"password_auth_enabled": None})
    assert result.password_auth_enabled is True
    assert _load_kv(KV_PASSWORD_AUTH_ENABLED_KEY) is None


def test_put_relink_window_persists_in_kv_not_row() -> None:
    """The relink window has no row column, so it lands in KV and clears back
    to the env default (off) on explicit null."""
    opened: SecuritySettings = _put({"allow_same_provider_subject_relink": True})
    assert opened.allow_same_provider_subject_relink is True
    assert _load_kv(KV_ALLOW_SAME_PROVIDER_SUBJECT_RELINK_KEY) is True
    assert _load_row_as_dict() == {}

    cleared: SecuritySettings = _put({"allow_same_provider_subject_relink": None})
    assert cleared.allow_same_provider_subject_relink is False
    assert _load_kv(KV_ALLOW_SAME_PROVIDER_SUBJECT_RELINK_KEY) is None


def test_put_renamed_claim_window_persists_in_kv_not_row() -> None:
    opened: SecuritySettings = _put({"allow_renamed_account_claim": True})
    assert opened.allow_renamed_account_claim is True
    assert _load_kv(KV_ALLOW_RENAMED_ACCOUNT_CLAIM_KEY) is True
    assert _load_row_as_dict() == {}

    cleared: SecuritySettings = _put({"allow_renamed_account_claim": None})
    assert cleared.allow_renamed_account_claim is False
    assert _load_kv(KV_ALLOW_RENAMED_ACCOUNT_CLAIM_KEY) is None


def test_put_multi_tenant_accepts_relink_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tenant-editable, so a tenant admin can open the window in multi-tenant."""
    monkeypatch.setattr(security_api, "MULTI_TENANT", True)
    monkeypatch.setattr(security_store, "MULTI_TENANT", True)

    result: SecuritySettings = _put({"allow_same_provider_subject_relink": True})
    assert result.allow_same_provider_subject_relink is True
    assert _load_kv(KV_ALLOW_SAME_PROVIDER_SUBJECT_RELINK_KEY) is True


def test_put_rejects_kill_switch_in_multi_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kill switch only applies to single-tenant deployments. In
    multi-tenant it would silently never enforce, so the write is refused."""
    monkeypatch.setattr(security_api, "MULTI_TENANT", True)

    with pytest.raises(OnyxError) as exc_info:
        _put({"password_auth_enabled": False})
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert _load_row_as_dict() is None
    assert _load_kv(KV_PASSWORD_AUTH_ENABLED_KEY) == "missing"


def test_put_rejects_env_pinned_field_while_env_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A set env var pins the field: the PUT refuses instead of storing an
    override the merge would render inert."""
    monkeypatch.setattr(security_store._cfg, "JWT_EXPECTED_AUDIENCE", "env-aud")

    with pytest.raises(OnyxError) as exc_info:
        _put({"jwt_expected_audience": "db-aud"})
    assert exc_info.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS


def test_put_accepts_env_pinned_field_while_env_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(security_store._cfg, "JWT_EXPECTED_AUDIENCE", None)
    monkeypatch.setattr(security_store._cfg, "JWT_EXPECTED_ISSUER", None)
    monkeypatch.setattr(security_store._cfg, "JWT_PUBLIC_KEY_URL", None)

    effective = _put({"jwt_expected_audience": "db-aud"})
    assert effective.jwt_expected_audience == "db-aud"
    row = _load_row_as_dict()
    assert row is not None
    assert row["jwt_expected_audience"] == "db-aud"


def test_put_rejects_jwt_key_url_failing_ssrf_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default SSRF level blocks loopback, so an admin cannot aim the
    server's key fetch at itself."""
    monkeypatch.setattr(security_store._cfg, "JWT_PUBLIC_KEY_URL", None)

    with pytest.raises(OnyxError) as exc_info:
        _put({"jwt_public_key_url": "https://127.0.0.1/keys"})
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT


def test_pinned_fields_endpoint_reflects_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(security_store._cfg, "JWT_EXPECTED_AUDIENCE", "env-aud")
    monkeypatch.setattr(security_store._cfg, "JWT_EXPECTED_ISSUER", None)
    monkeypatch.setattr(security_store._cfg, "JWT_PUBLIC_KEY_URL", None)
    assert get_pinned_fields_endpoint(_PLACEHOLDER_USER) == ["jwt_expected_audience"]


# -----------------------------------------------------------------------------
# Audit settings (Enterprise only)
# -----------------------------------------------------------------------------


def test_put_audit_settings_round_trip_on_enterprise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(security_api, "get_current_tier", lambda: Tier.ENTERPRISE)

    effective = _put(
        {
            "audit_event_categories": ["authentication", "chat", "chat"],
            "audit_include_query_text": True,
        }
    )

    assert effective.audit_event_categories == (
        AuditEventCategory.AUTHENTICATION,
        AuditEventCategory.CHAT,
    )
    assert effective.audit_include_query_text is True
    assert _load_row_as_dict() == {
        "audit_event_categories": [
            AuditEventCategory.AUTHENTICATION,
            AuditEventCategory.CHAT,
        ],
        "audit_include_query_text": True,
    }


def test_audit_settings_default_to_the_categories_written_before() -> None:
    effective = security_store.get_security_settings()

    assert effective.audit_event_categories == DEFAULT_AUDIT_EVENT_CATEGORIES
    assert effective.audit_include_query_text is False


def test_put_rejects_audit_settings_below_enterprise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(security_api, "get_current_tier", lambda: Tier.COMMUNITY)

    with pytest.raises(OnyxError) as exc_info:
        _put({"audit_include_query_text": True})

    assert exc_info.value.error_code == OnyxErrorCode.FEATURE_NOT_AVAILABLE
    assert _load_row_as_dict() is None


# -----------------------------------------------------------------------------
# PASSWORD_AUTH_ENABLED deploy-time pin
# -----------------------------------------------------------------------------


def test_password_auth_pin_wins_over_stored_override_and_refuses_signup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An admin-stored "on" cannot reopen password signup that the deployment
    pinned off, and the DB-failure fallback keeps the pin too."""
    _put({"password_auth_enabled": True})
    monkeypatch.setattr(security_store._cfg, "PASSWORD_AUTH_ENABLED", False)
    invalidate_security_cache(POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE)

    assert security_store.get_security_settings().password_auth_enabled is False
    assert _build_env_defaults().password_auth_enabled is False
    user_create = UserCreate(
        email="pinned-signup@example.com", password="Pinned-Pass-1!"
    )
    with pytest.raises(OnyxError) as exc_info:
        asyncio.run(UserManager(MagicMock()).create(user_create, safe=True))
    assert exc_info.value.error_code is OnyxErrorCode.REGISTRATION_DISABLED


def test_put_rejects_password_auth_change_while_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(security_store._cfg, "PASSWORD_AUTH_ENABLED", False)

    with pytest.raises(OnyxError) as exc_info:
        _put({"password_auth_enabled": True})
    assert exc_info.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS
    assert _load_kv(KV_PASSWORD_AUTH_ENABLED_KEY) == "missing"
    assert "password_auth_enabled" in get_pinned_fields_endpoint(_PLACEHOLDER_USER)


def test_password_auth_pinned_off_keeps_other_saves_working(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lockout guard is for admin edits; a pin is the operator's call."""
    monkeypatch.setattr(security_store._cfg, "PASSWORD_AUTH_ENABLED", False)
    _patch_enabled_providers(monkeypatch, [])

    result = _put({"user_directory_admin_only": True})
    assert result.user_directory_admin_only is True
    assert result.password_auth_enabled is False


def test_email_domain_list_survives_the_restriction_going_off() -> None:
    """The switch and the list are two settings: off keeps the saved list and
    takes it out of force, and on puts it in force again."""
    result: SecuritySettings = _put({"valid_email_domains": ["onyx.app"]})
    # With no switch value, a list with a domain means on.
    assert result.email_domains_restricted is True
    assert result.valid_email_domains == ("onyx.app",)

    result = _put({"email_domains_restricted": False})
    assert result.email_domains_restricted is False
    assert result.valid_email_domains == ()
    assert result.saved_email_domains == ("onyx.app",)

    result = _put({"email_domains_restricted": True})
    assert result.valid_email_domains == ("onyx.app",)


def test_put_rejects_a_malformed_email_domain() -> None:
    with pytest.raises(OnyxError) as exc_info:
        _put({"valid_email_domains": ["onyx.app", "not a domain"]})
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert _load_row_as_dict() is None


def test_a_new_email_domain_list_turns_the_restriction_on() -> None:
    """A list saved while the switch is off must not stay out of force with
    no sign: the save turns the switch on, unless it sets the switch too."""
    _put({"valid_email_domains": ["onyx.app"]})
    _put({"email_domains_restricted": False})

    result: SecuritySettings = _put({"valid_email_domains": ["example.com"]})
    assert result.email_domains_restricted is True
    assert result.valid_email_domains == ("example.com",)

    result = _put(
        {"valid_email_domains": ["onyx.app"], "email_domains_restricted": False}
    )
    assert result.email_domains_restricted is False
    assert result.valid_email_domains == ()
    assert result.saved_email_domains == ("onyx.app",)


def test_an_email_domain_list_must_keep_the_admin_who_saves_it() -> None:
    """Password sign-in checks the list, so a list without the domain of an
    acting admin who signs in with a password locks that admin out. A list that does not change is
    not checked again."""

    def save(body: dict[str, Any], email: str | None) -> SecuritySettings:
        overrides = SecuritySettingsOverrides.model_validate(body)
        return security_store.apply_patch(overrides, set(body), acting_user_email=email)

    with pytest.raises(OnyxError) as exc_info:
        save({"valid_email_domains": ["example.com"]}, "admin@onyx.app")
    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert _load_row_as_dict() is None

    save({"valid_email_domains": ["onyx.app"]}, "Admin@Onyx.App")
    save({"email_domains_restricted": False}, "admin@onyx.app")
    # Out of force, so the list can change freely.
    save(
        {"valid_email_domains": ["example.com"], "email_domains_restricted": False},
        "admin@onyx.app",
    )
    with pytest.raises(OnyxError):
        save({"email_domains_restricted": True}, "admin@onyx.app")
    # A caller that does not sign in on the web, such as an API key.
    save({"email_domains_restricted": True}, None)
    # Another setting saves while the list in force stays the same.
    save({"password_min_length": 10}, "admin@onyx.app")
