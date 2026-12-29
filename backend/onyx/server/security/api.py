import json
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.auth.sso_url_guard import UnsafeSSOUrl, validate_idp_url
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.models import User
from onyx.db.sso_provider import (
    fetch_password_only_user_emails,
    is_valid_email_domain,
    sign_in_user_id,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.security.models import (
    OPERATOR_LOCKED_FIELDS,
    PasswordLoginHandoffResponse,
    SecuritySettings,
    SecuritySettingsOverrides,
    validation_error_message,
)
from onyx.server.security.store import (
    apply_patch,
    env_pinned_active_fields,
    get_security_settings,
    load_effective_uncached,
)
from onyx.server.settings.models import Tier
from onyx.server.settings.tier_order import get_current_tier, tier_at_least
from onyx.utils.audit import actor_from_user
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()

admin_router = APIRouter(prefix="/admin/security")

# Single-tenant only, reject in multi-tenant where it would never enforce.
_PASSWORD_LOCKDOWN_FIELDS = frozenset({"password_auth_enabled"})
# The audit stream is Enterprise only, so its settings are too.
_AUDIT_FIELDS = frozenset({"audit_event_categories", "audit_include_query_text"})


def _parse_put_body(raw: bytes) -> tuple[SecuritySettingsOverrides, set[str]]:
    """Parse the PUT body. Returns (parsed model, present_keys).

    ``present_keys`` is the set of keys the caller actually included — needed
    downstream to distinguish absent (keep existing) from explicit-null (clear
    → env fallback), which Pydantic collapses to ``None`` on the model.
    """
    try:
        payload_dict = json.loads(raw) if raw else {}
    except json.JSONDecodeError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, f"Malformed JSON: {e}")

    if not isinstance(payload_dict, dict):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Body must be a JSON object")

    try:
        overrides = SecuritySettingsOverrides.model_validate(payload_dict)
    except ValidationError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, validation_error_message(e))

    payload_dict_typed: dict[str, Any] = payload_dict
    return overrides, set(payload_dict_typed.keys())


@admin_router.get("")
def get_security_settings_endpoint(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> SecuritySettings:
    return get_security_settings()


@admin_router.get("/pinned-fields")
def get_pinned_fields_endpoint(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> list[str]:
    """Fields currently pinned by env vars, so the UI can lock their inputs."""
    return sorted(env_pinned_active_fields())


@admin_router.get("/password-login-handoff")
def get_password_login_handoff_endpoint(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PasswordLoginHandoffResponse:
    """Who signs in with a password, so the admin sees them before password
    login goes off."""
    return PasswordLoginHandoffResponse(
        stranded_user_emails=fetch_password_only_user_emails(db_session)
    )


@admin_router.put("")
async def put_security_settings_endpoint(
    request: Request,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> SecuritySettings:
    raw = await request.body()
    overrides, present_keys = _parse_put_body(raw)

    if "jwt_public_key_url" in present_keys and overrides.jwt_public_key_url:
        try:
            validate_idp_url(overrides.jwt_public_key_url, field="jwt_public_key_url")
        except UnsafeSSOUrl as e:
            raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e))

    # An entry saved before this check stays accepted, so the admin can remove
    # such entries one at a time.
    saved_domains = (
        set(load_effective_uncached().saved_email_domains)
        if overrides.valid_email_domains
        else set()
    )
    malformed_domains = [
        domain
        for domain in overrides.valid_email_domains or []
        if domain not in saved_domains and not is_valid_email_domain(domain)
    ]
    if malformed_domains:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "These are not valid email domains: " + ", ".join(malformed_domains),
        )

    # A clear refusal instead of silently storing an override the env pin
    # would render inert.
    pinned_in_payload = present_keys & env_pinned_active_fields()
    if pinned_in_payload:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "These fields are pinned by environment variables on this deployment: "
            + ", ".join(sorted(pinned_in_payload)),
        )

    lockdown_in_payload = present_keys & _PASSWORD_LOCKDOWN_FIELDS
    if lockdown_in_payload and MULTI_TENANT:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Password login controls apply only to password-based deployments: "
            + ", ".join(sorted(lockdown_in_payload)),
        )

    # Primary boundary for operator-locked fields. The storage layer also
    # strips them; this gives admins a clear 403 instead of a silent no-op.
    if MULTI_TENANT:
        locked_in_payload = present_keys & OPERATOR_LOCKED_FIELDS
        if locked_in_payload:
            raise OnyxError(
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                "These fields are operator-controlled in multi-tenant deployments: "
                + ", ".join(sorted(locked_in_payload)),
            )

    # Turning it off is always allowed. Turning it on is Enterprise only.
    if (
        "allow_connector_group_restrictions" in present_keys
        and overrides.allow_connector_group_restrictions
    ):
        await run_in_threadpool(
            fetch_ee_implementation_or_noop(
                "onyx.utils.tier",
                "require_enterprise_tier_for_connector_group_restrictions",
                noop_return_value=None,
            )
        )

    if present_keys & _AUDIT_FIELDS and not tier_at_least(
        await run_in_threadpool(get_current_tier), Tier.ENTERPRISE
    ):
        raise OnyxError(
            OnyxErrorCode.FEATURE_NOT_AVAILABLE,
            "Audit log settings require the Enterprise plan.",
        )

    actor = actor_from_user(user)
    # Sync DB + Redis IO — offload so the event loop isn't blocked.
    acting_user_id = sign_in_user_id(user)
    return await run_in_threadpool(
        apply_patch,
        overrides,
        present_keys,
        actor,
        acting_user_id,
        # The list governs a password sign-in. An admin who knows no password
        # signs in through SSO, which the list does not cover.
        user.email if acting_user_id is not None and user.password_configured else None,
    )
