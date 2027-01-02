from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.auth.sso_url_guard import UnsafeSSOUrl, validate_idp_url
from onyx.configs.app_configs import WEB_DOMAIN
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission, SSOProviderType
from onyx.db.models import SSOProvider, User
from onyx.db.sso_provider import (
    PasswordSignIn,
    admin_has_enabled_provider_link,
    admin_sign_in_survives_provider_off,
    count_sso_provider_links,
    create_sso_provider,
    delete_sso_provider_links__no_commit,
    delete_sso_provider_row__no_commit,
    enabled_provider_domains,
    fetch_sso_provider_by_id,
    fetch_sso_provider_stranded_user_emails,
    fetch_sso_providers,
    is_valid_email_domain,
    new_sso_login_callback_uri,
    normalize_email_domains,
    set_sso_provider_enabled,
    sign_in_user_id,
    sso_provider_type_supported,
    supported_sso_provider_types,
    update_sso_provider,
    user_sign_in_survives_provider_off,
)
from onyx.db.users import get_active_admin_user_ids
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.get_state import invalidate_sso_provider_options_cache
from onyx.server.manage.sso.models import (
    SSODomainRecordsRequest,
    SSODomainVerifyRequest,
    SSOLoginDomainsResponse,
    SSOLoginDomainStatus,
    SSOProviderCreateRequest,
    SSOProviderEnabledRequest,
    SSOProviderHandoffResponse,
    SSOProviderRedirectUriTemplatesResponse,
    SSOProviderResponse,
    SSOProviderUpdateRequest,
    SSOSignInLocksResponse,
)
from onyx.server.oidc_multi import sign_in_test_authorize_response
from onyx.server.playground import PlaygroundRestrictedFeature, restrict_in_playground
from onyx.server.security.store import (
    arm_default_password_lockdown,
    disarm_default_password_lockdown,
    load_effective_uncached,
    security_settings_write_lock,
)
from onyx.utils.encryption import reject_masked_credentials, restore_masked_credentials
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.configs import MULTI_TENANT
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# Not a valid provider name, so it cannot collide with one.
_REDIRECT_URI_NAME_PLACEHOLDER = "{name}"


def _reject_unsupported_provider_type(provider_type: SSOProviderType) -> None:
    if not sso_provider_type_supported(provider_type):
        raise OnyxError(
            OnyxErrorCode.SINGLE_TENANT_ONLY,
            f"{provider_type.value} providers are not available on this deployment.",
        )


def _validate_cloud_email_domains(allowed_email_domains: list[str] | None) -> None:
    """On cloud the domain list is both the seat boundary and a routing key, so
    it must be non-empty and every entry a valid hostname. A malformed domain
    would otherwise persist and fail only later, at DNS verification. Judged
    after normalization, which drops blanks. Single-tenant leaves the list
    optional and unrouted, so it skips both checks."""
    if not MULTI_TENANT or allowed_email_domains is None:
        return
    normalized = normalize_email_domains(allowed_email_domains)
    if not normalized:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "List the email domains this provider may sign in. Leaving it empty "
            "would let any address its identity provider asserts join the workspace.",
        )
    invalid = [domain for domain in normalized if not is_valid_email_domain(domain)]
    if invalid:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"These are not valid email domains: {', '.join(invalid)}.",
        )


def _sync_login_domain_routing(db_session: Session) -> None:
    """Project every enabled provider's domains into the shared catalog, which
    is the only place the login page can read before a workspace is known.
    Recomputed from the rows rather than diffed, so a disable or a domain
    removal stops routing without its own bookkeeping."""
    # The provider commit is the source of truth, so this whole projection is
    # best-effort: any failure reprojecting the catalog must not fail a saved
    # provider, and the next save re-syncs.
    try:
        claimed = enabled_provider_domains(db_session)
        fetch_ee_implementation_or_noop(
            "onyx.db.tenant_sso_domain", "claim_email_domains", None
        )(get_current_tenant_id(), sorted(claimed))
    except Exception:
        logger.exception("Failed to project SSO login-domain routing")


def _reject_unfetchable_idp_url(config: dict[str, Any]) -> None:
    """Fails the write rather than the first login, so an admin who typo'd a
    host hears about it here."""
    discovery_url = config.get("openid_config_url")
    if not isinstance(discovery_url, str) or not discovery_url:
        return
    try:
        validate_idp_url(discovery_url, field="openid_config_url")
    except UnsafeSSOUrl as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e


admin_router = APIRouter(
    prefix="/admin/sso",
    dependencies=[Depends(restrict_in_playground(PlaygroundRestrictedFeature.SSO))],
)


def _require_enterprise_tier_for_additional_enabled_provider(
    db_session: Session, exclude_provider_id: int | None = None
) -> None:
    """Enabling providers beyond the first requires Enterprise. One
    enabled provider works at every tier, so single-provider setup stays
    free."""
    enabled = fetch_sso_providers(db_session, enabled_only=True)
    if any(provider.id != exclude_provider_id for provider in enabled):
        fetch_ee_implementation_or_noop(
            "onyx.utils.tier",
            "require_enterprise_tier_for_multi_sso",
            noop_return_value=None,
        )()


def _fetch_sso_provider_or_raise(db_session: Session, provider_id: int) -> SSOProvider:
    provider = fetch_sso_provider_by_id(db_session, provider_id)
    if provider is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND,
            f"SSO provider {provider_id} does not exist",
        )
    return provider


def current_password_sign_in() -> PasswordSignIn:
    """The current rules of a password sign-in. The email domain list is
    operator-locked on multi-tenant, where a password sign-in does not read it."""
    settings = load_effective_uncached()
    return PasswordSignIn(
        enabled=settings.password_auth_enabled,
        email_domains=() if MULTI_TENANT else settings.valid_email_domains,
    )


def _reject_disabling_last_sign_in(db_session: Session, provider_id: int) -> None:
    """Refuse to take the last enabled provider out of sign-in while password
    login is off. Hold security_settings_write_lock so a concurrent password
    login toggle or provider removal cannot slip past the check."""
    if load_effective_uncached().password_auth_enabled:
        return
    if any(
        other.id != provider_id
        for other in fetch_sso_providers(db_session, enabled_only=True)
    ):
        return
    raise OnyxError(
        OnyxErrorCode.INVALID_INPUT,
        "Re-enable password login before disabling the last SSO provider, "
        "otherwise no one can sign in.",
    )


def _reject_stranding_every_admin(db_session: Session, provider: SSOProvider) -> None:
    """Refuse a turn-off that leaves no admin who can sign in, because then no
    one can turn the provider on again. Hold security_settings_write_lock."""
    if not provider.enabled:
        return
    if admin_sign_in_survives_provider_off(
        db_session,
        provider.name,
        get_active_admin_user_ids(db_session),
        current_password_sign_in(),
    ):
        return
    raise OnyxError(
        OnyxErrorCode.INVALID_INPUT,
        "Turning this SSO provider off leaves no admin who can sign in. "
        "Give an admin another way to sign in first.",
    )


def _reject_stranding_yourself(
    db_session: Session, provider: SSOProvider, user: User
) -> None:
    """Refuse a turn-off that locks out the admin who makes it."""
    user_id = sign_in_user_id(user)
    if (
        not provider.enabled
        or user_id is None
        or user_sign_in_survives_provider_off(
            db_session,
            provider.name,
            user_id,
            password_sign_in=current_password_sign_in(),
        )
    ):
        return
    raise OnyxError(
        OnyxErrorCode.INVALID_INPUT,
        "You sign in through this SSO provider and have no other way to sign "
        "in. Turning it off locks you out.",
    )


@admin_router.get("/provider-type")
def list_supported_sso_provider_types(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> list[SSOProviderType]:
    """Provider types this deployment can serve, so the admin UI never offers a
    type the create endpoint would reject."""
    return supported_sso_provider_types()


@admin_router.get("/provider-redirect-uri-template")
def list_sso_provider_redirect_uri_templates(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> SSOProviderRedirectUriTemplatesResponse:
    """The redirect URI a new provider of each type gets, with a placeholder for
    its name, so the admin UI can show it before the provider exists."""
    return SSOProviderRedirectUriTemplatesResponse(
        name_placeholder=_REDIRECT_URI_NAME_PLACEHOLDER,
        templates={
            provider_type: new_sso_login_callback_uri(
                provider_type, _REDIRECT_URI_NAME_PLACEHOLDER, WEB_DOMAIN
            )
            for provider_type in supported_sso_provider_types()
        },
    )


@admin_router.get("/provider")
def list_sso_providers(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[SSOProviderResponse]:
    return [
        SSOProviderResponse.from_model(provider, WEB_DOMAIN)
        for provider in fetch_sso_providers(db_session, enabled_only=False)
    ]


def _create_sso_provider_or_raise(
    db_session: Session, request: SSOProviderCreateRequest
) -> SSOProvider:
    try:
        reject_masked_credentials(request.config)
        return create_sso_provider(
            db_session=db_session,
            name=request.name,
            display_name=request.display_name,
            provider_type=request.provider_type,
            config=request.config,
            allowed_email_domains=request.allowed_email_domains,
        )
    except IntegrityError as e:
        db_session.rollback()
        raise OnyxError(
            OnyxErrorCode.DUPLICATE_RESOURCE,
            f"SSO provider with name {request.name} already exists",
        ) from e
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e


@admin_router.post("/provider")
def create_sso_provider_endpoint(
    request: SSOProviderCreateRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SSOProviderResponse:
    _reject_unsupported_provider_type(request.provider_type)
    _reject_unfetchable_idp_url(request.config)
    _validate_cloud_email_domains(request.allowed_email_domains)
    # New providers are created enabled, so an existing enabled provider
    # makes this a multi-SSO create.
    _require_enterprise_tier_for_additional_enabled_provider(db_session)
    # Arm before the create commits, so a failed arm leaves no provider behind.
    armed = not fetch_sso_providers(db_session, enabled_only=False)
    if armed:
        arm_default_password_lockdown()

    try:
        provider = _create_sso_provider_or_raise(db_session, request)
    except Exception:
        if armed:
            db_session.rollback()
            # A concurrent first create may have committed and needs the flag.
            if not fetch_sso_providers(db_session, enabled_only=False):
                disarm_default_password_lockdown()
        raise

    _sync_login_domain_routing(db_session)
    invalidate_sso_provider_options_cache()
    return SSOProviderResponse.from_model(provider, WEB_DOMAIN)


@admin_router.patch("/provider/{provider_id}")
def update_sso_provider_endpoint(
    provider_id: int,
    request: SSOProviderUpdateRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SSOProviderResponse:
    provider = _fetch_sso_provider_or_raise(db_session, provider_id)
    _validate_cloud_email_domains(request.allowed_email_domains)

    try:
        merged_config: dict[str, Any] | None = None
        if request.config is not None:
            stored_config = (
                provider.config.get_value(apply_mask=False) if provider.config else {}
            )
            # Overlay only the keys the caller sent so a partial payload can't
            # drop stored config. Masked placeholders restore the stored value
            # in place.
            merged_config = {
                **stored_config,
                **restore_masked_credentials(request.config, stored_config),
            }
            reject_masked_credentials(merged_config)
            _reject_unfetchable_idp_url(merged_config)
        updated_provider = update_sso_provider(
            db_session=db_session,
            provider_id=provider_id,
            display_name=request.display_name,
            config=merged_config,
            allowed_email_domains=request.allowed_email_domains,
        )
    except ValueError as e:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, str(e)) from e

    _sync_login_domain_routing(db_session)
    invalidate_sso_provider_options_cache()
    return SSOProviderResponse.from_model(updated_provider, WEB_DOMAIN)


@admin_router.post("/provider/{provider_id}/enabled")
def set_sso_provider_enabled_endpoint(
    provider_id: int,
    request: SSOProviderEnabledRequest,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SSOProviderResponse:
    provider_to_toggle = _fetch_sso_provider_or_raise(db_session, provider_id)
    if request.enabled:
        _reject_unsupported_provider_type(provider_to_toggle.provider_type)
        # Catches a row stored before the bound existed, which the write paths
        # never revisit.
        _validate_cloud_email_domains(provider_to_toggle.allowed_email_domains)
        _require_enterprise_tier_for_additional_enabled_provider(
            db_session, exclude_provider_id=provider_id
        )
        provider = set_sso_provider_enabled(
            db_session=db_session,
            provider_id=provider_id,
            enabled=True,
        )
    else:
        with security_settings_write_lock():
            _reject_disabling_last_sign_in(db_session, provider_id)
            _reject_stranding_yourself(db_session, provider_to_toggle, user)
            _reject_stranding_every_admin(db_session, provider_to_toggle)
            provider = set_sso_provider_enabled(
                db_session=db_session,
                provider_id=provider_id,
                enabled=False,
            )

    _sync_login_domain_routing(db_session)
    invalidate_sso_provider_options_cache()
    return SSOProviderResponse.from_model(provider, WEB_DOMAIN)


@admin_router.get("/provider/{provider_id}/sign-in-test")
async def start_sso_provider_sign_in_test(
    provider_id: int,
    request: Request,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> Response:
    """Start a test of a provider's sign-in. The admin's browser opens the
    returned URL. The callback reports what the provider returned, and it does
    not create a user, a link or a session."""
    provider = _fetch_sso_provider_or_raise(db_session, provider_id)
    if provider.provider_type is SSOProviderType.SAML:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "A sign-in test is available for Google and OIDC providers only.",
        )
    if not provider.enabled:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Turn the SSO provider on before testing its sign-in.",
        )
    # Gives the connection back before the call to the provider.
    db_session.close()
    return await sign_in_test_authorize_response(provider, request)


@admin_router.get("/sign-in-locks")
def sso_sign_in_locks_endpoint(
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SSOSignInLocksResponse:
    """The turn-offs that _reject_stranding_yourself,
    _reject_stranding_every_admin and the security settings save refuse, so
    the admin UI can disable those switches."""
    admin_user_ids = get_active_admin_user_ids(db_session)
    password_sign_in = current_password_sign_in()
    password_auth_enabled = password_sign_in.enabled
    enabled_providers = fetch_sso_providers(db_session, enabled_only=True)
    user_id = sign_in_user_id(user)
    return SSOSignInLocksResponse(
        self_lockout_provider_ids=[
            provider.id
            for provider in enabled_providers
            if user_id is not None
            and not user_sign_in_survives_provider_off(
                db_session,
                provider.name,
                user_id,
                password_sign_in=password_sign_in,
            )
        ],
        self_lockout_password_login=password_auth_enabled
        and user_id is not None
        and not admin_has_enabled_provider_link(db_session, [user_id]),
        admin_lockout_provider_ids=[
            provider.id
            for provider in enabled_providers
            if not admin_sign_in_survives_provider_off(
                db_session, provider.name, admin_user_ids, password_sign_in
            )
        ],
        admin_lockout_password_login=password_auth_enabled
        and not admin_has_enabled_provider_link(db_session, admin_user_ids),
    )


@admin_router.get("/provider/{provider_id}/handoff")
def sso_provider_handoff_endpoint(
    provider_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SSOProviderHandoffResponse:
    """Who a delete would unlink, so the admin can open the renamed-account
    claim window before those users sign in through another provider, and who
    cannot sign in while the provider is off or gone."""
    provider = _fetch_sso_provider_or_raise(db_session, provider_id)
    counts = count_sso_provider_links(db_session, provider.name)
    return SSOProviderHandoffResponse(
        linked_users=counts.linked_users,
        renamed_users=counts.renamed_users,
        stranded_user_emails=fetch_sso_provider_stranded_user_emails(
            db_session,
            provider.name,
            password_sign_in=current_password_sign_in(),
        ),
    )


@admin_router.delete("/provider/{provider_id}")
def delete_sso_provider_endpoint(
    provider_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    with security_settings_write_lock():
        # Read inside the lock: a concurrent enable must not bypass the guard.
        provider = _fetch_sso_provider_or_raise(db_session, provider_id)
        # An admin turns a provider off first. That step can be undone, and it
        # shows who loses the provider before the links go.
        if provider.enabled:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "Turn the SSO provider off before deleting it.",
            )
        # The row goes first so in-flight logins finish before the cleanup, and
        # nothing commits until the catalog is clean, so a failure keeps the
        # provider for a retry.
        name = delete_sso_provider_row__no_commit(db_session, provider_id)
        fetch_ee_implementation_or_noop(
            "onyx.db.user_tenant_mapping", "forget_oauth_identities", None
        )(get_current_tenant_id(), name)
        delete_sso_provider_links__no_commit(db_session, name)
        db_session.commit()

    _sync_login_domain_routing(db_session)
    invalidate_sso_provider_options_cache()


def _list_login_domains(tenant_id: str) -> list[Any]:
    return fetch_ee_implementation_or_noop(
        "onyx.db.tenant_sso_domain", "list_login_domains", lambda _tenant_id: []
    )(tenant_id)


def _build_statuses(
    tenant_id: str, domains: list[str], verified: set[str], claimed: set[str]
) -> SSOLoginDomainsResponse:
    """Pair each domain with its status. A verified domain routes and needs no
    record. A pending one carries the TXT record to publish."""
    verification_record = fetch_ee_implementation_or_noop(
        "onyx.auth.sso_domain_verification",
        "verification_record",
        lambda _tenant_id, _domain: (None, None),
    )

    def _status(domain: str) -> SSOLoginDomainStatus:
        if domain in verified:
            return SSOLoginDomainStatus(domain=domain, verified=True, claimed=True)
        host, value = verification_record(tenant_id, domain)
        return SSOLoginDomainStatus(
            domain=domain,
            verified=False,
            claimed=domain in claimed,
            record_host=host,
            record_value=value,
        )

    return SSOLoginDomainsResponse(domains=[_status(domain) for domain in domains])


def _login_domains_response(tenant_id: str) -> SSOLoginDomainsResponse:
    records = _list_login_domains(tenant_id)
    domains = [record.domain for record in records]
    verified = {record.domain for record in records if record.verified}
    return _build_statuses(tenant_id, domains, verified, set(domains))


def _domain_statuses(tenant_id: str, domains: list[str]) -> SSOLoginDomainsResponse:
    """Statuses for a specific set of domains, claimed or not, so verification can
    be shown before the provider is saved. Domains are normalized so a mixed-case
    entry matches the lowercased catalog."""
    normalized = [domain.strip().lower() for domain in domains]
    records = _list_login_domains(tenant_id)
    verified = {record.domain for record in records if record.verified}
    return _build_statuses(
        tenant_id, normalized, verified, {record.domain for record in records}
    )


@admin_router.post("/domain/records")
def sso_domain_records_endpoint(
    payload: SSODomainRecordsRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> SSOLoginDomainsResponse:
    """The TXT record and status for the domains an admin is configuring, so
    verification can be shown before the provider is saved."""
    if not MULTI_TENANT:
        return SSOLoginDomainsResponse(domains=[])
    return _domain_statuses(get_current_tenant_id(), payload.domains)


@admin_router.post("/domain/verify-dns")
async def verify_sso_domain_via_dns_endpoint(
    payload: SSODomainVerifyRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
) -> SSOLoginDomainsResponse:
    if not MULTI_TENANT:
        raise OnyxError(OnyxErrorCode.SINGLE_TENANT_ONLY)

    tenant_id = get_current_tenant_id()
    # DNS resolution blocks, so keep it off the event loop.
    found = await run_in_threadpool(
        fetch_ee_implementation_or_noop(
            "onyx.auth.sso_domain_verification",
            "verify_domain_via_dns",
            lambda _tenant_id, _domain: False,
        ),
        tenant_id,
        payload.domain,
    )
    if not found:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "We couldn't find the TXT record yet. DNS can take up to an hour to "
            "update, then check again.",
        )
    invalidate_sso_provider_options_cache()
    return _login_domains_response(tenant_id)
