import json
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import ColumnElement, Subquery, delete, exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from onyx.configs.app_configs import SAML_CONF_DIR, VALID_EMAIL_DOMAINS
from onyx.configs.constants import (
    ANONYMOUS_USER_EMAIL,
    KV_LEGACY_SAML_IMPORTED_KEY,
    NO_AUTH_PLACEHOLDER_USER_EMAIL,
)
from onyx.db.api_key_email import api_key_email_clause, is_api_key_email_address
from onyx.db.enums import AccountType, SignInMethodKind, SSOProviderType
from onyx.db.models import OAuthAccount, SSOProvider, User, UserSignInMethod
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KeyValueStore, KvKeyNotFoundError
from onyx.utils.encryption import mask_string
from onyx.utils.logger import setup_logger
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()

# The name becomes the login URL path segment and the oauth_name stored on
# linked login accounts, so it must be a stable, URL-safe slug.
_PROVIDER_NAME_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")


class _ProviderConfig(BaseModel):
    # Reject unknown keys so a config built for a different provider type (or a
    # typo) fails loudly on write instead of being stored and mis-read later.
    model_config = ConfigDict(extra="forbid")


class _OAuth2ProviderConfig(_ProviderConfig):
    client_id: str
    client_secret: str = Field(json_schema_extra={"secret": True})
    # Rows migrated from single-provider env config keep the redirect URI the
    # customer's IdP client already allowlists.
    legacy_callback: bool = False
    pkce_enabled: bool = False
    # OAuth scopes requested at login. Empty falls back to the env override,
    # then the built-in defaults.
    scopes: list[str] = []


class GoogleProviderConfig(_OAuth2ProviderConfig):
    pass


class OIDCProviderConfig(_OAuth2ProviderConfig):
    openid_config_url: str
    # Strict opt-in: reject sign-ins when userinfo omits the optional
    # email_verified claim (some IdPs, e.g. Microsoft Entra ID, omit it).
    # Any present value other than true is rejected regardless.
    require_verified_email: bool = False


class SAMLProviderConfig(_ProviderConfig):
    """Config for a SAML provider: the IdP metadata a SAML login validates
    against, plus optional SP signing material."""

    idp_entity_id: str
    idp_sso_url: str
    idp_x509_cert: str
    sp_entity_id: str
    # SP signing material, only needed when the deployment signs AuthnRequests
    # or decrypts assertions. Held in the encrypted config blob.
    sp_x509_cert: str | None = None
    sp_private_key: str | None = Field(default=None, json_schema_extra={"secret": True})
    email_attribute: str | None = None


_CONFIG_MODEL_BY_TYPE: dict[SSOProviderType, type[_ProviderConfig]] = {
    SSOProviderType.GOOGLE_OAUTH: GoogleProviderConfig,
    SSOProviderType.OIDC: OIDCProviderConfig,
    SSOProviderType.SAML: SAMLProviderConfig,
}


# SAML picks its provider by scanning rows for the assertion's issuer, which
# cannot name a workspace without a catalog issuer index.
_CLOUD_SUPPORTED_PROVIDER_TYPES = frozenset(
    {SSOProviderType.GOOGLE_OAUTH, SSOProviderType.OIDC}
)


def sso_provider_type_supported(provider_type: SSOProviderType) -> bool:
    return not MULTI_TENANT or provider_type in _CLOUD_SUPPORTED_PROVIDER_TYPES


def supported_sso_provider_types() -> list[SSOProviderType]:
    return [
        provider_type
        for provider_type in SSOProviderType
        if sso_provider_type_supported(provider_type)
    ]


def secret_config_keys(provider_type: SSOProviderType) -> frozenset[str]:
    """Config fields marked secret on the provider type's config model."""
    model = _CONFIG_MODEL_BY_TYPE[provider_type]
    return frozenset(
        name
        for name, field in model.model_fields.items()
        if isinstance(field.json_schema_extra, dict)
        and field.json_schema_extra.get("secret")
    )


def mask_secret_config_values(
    provider_type: SSOProviderType, config: dict[str, Any]
) -> dict[str, Any]:
    """Admin-response view of a config: secret fields masked, everything else
    readable. Non-secret values (client IDs, IdP URLs) are public identifiers
    an admin must be able to read back to verify a provider's setup."""
    secret_keys = secret_config_keys(provider_type)
    return {
        key: (
            mask_string(value)
            if key in secret_keys and isinstance(value, str) and value
            else value
        )
        for key, value in config.items()
    }


def validate_sso_config(
    provider_type: SSOProviderType, config: dict[str, Any]
) -> dict[str, Any]:
    """Validate a raw config against its provider type and return the normalized
    dict for storage. Raises ValueError on a missing or unknown field so callers
    see one exception type regardless of the provider."""
    try:
        return _CONFIG_MODEL_BY_TYPE[provider_type].model_validate(config).model_dump()
    except ValidationError as e:
        raise ValueError(f"invalid {provider_type.value} provider config: {e}") from e


def new_sso_login_callback_uri(
    provider_type: SSOProviderType, name: str, web_domain: str
) -> str:
    """The redirect URI of a provider made now with this type and name. The admin
    UI shows it before the row exists, so the operator can allowlist it first."""
    if provider_type is SSOProviderType.SAML:
        return f"{web_domain}/auth/saml/callback"
    # The IdP redirects the browser, so route through /api to reach FastAPI.
    return f"{web_domain}/api/auth/oidc/{name}/callback"


def sso_login_callback_uri(
    provider: SSOProvider, config: dict[str, Any], web_domain: str
) -> str:
    """The redirect URI this row's login flow sends, which is also the URL an
    operator must allowlist at the IdP. Rows migrated from single-provider env
    config keep the legacy URI their IdP client already allowlists."""
    if provider.provider_type is not SSOProviderType.SAML and config.get(
        "legacy_callback"
    ):
        if provider.provider_type is SSOProviderType.GOOGLE_OAUTH:
            return f"{web_domain}/auth/oauth/callback"
        return f"{web_domain}/auth/oidc/callback"
    return new_sso_login_callback_uri(provider.provider_type, provider.name, web_domain)


# Keep in sync with the router prefixes in oidc_multi.py and saml_multi.py.
_AUTHORIZE_ROUTER_BY_TYPE: dict[SSOProviderType, str] = {
    SSOProviderType.GOOGLE_OAUTH: "oidc",
    SSOProviderType.OIDC: "oidc",
    SSOProviderType.SAML: "saml",
}


def sso_authorize_path(provider: SSOProvider) -> str:
    """Login-page href that starts this provider's flow."""
    router = _AUTHORIZE_ROUTER_BY_TYPE[provider.provider_type]
    return f"/api/auth/{router}/{provider.name}/authorize"


def sso_supports_native_app(provider: SSOProvider) -> bool:
    """Its authorize URL takes the native-app SSO parameters, so a desktop or
    mobile app can sign in through the system browser. The OIDC router does;
    the SAML router does not yet."""
    return _AUTHORIZE_ROUTER_BY_TYPE[provider.provider_type] == "oidc"


def validate_sso_provider_name(name: str) -> None:
    if not _PROVIDER_NAME_PATTERN.fullmatch(name):
        raise ValueError(
            "Provider name must be a lowercase slug (a-z, 0-9, inner hyphens)"
        )


def is_valid_email_domain(domain: str) -> bool:
    """A domain is a routing key and the boundary for which addresses may sign
    in, so it must be a syntactically valid mail domain before it is stored."""
    try:
        validate_email(f"x@{domain}", check_deliverability=False)
    except EmailNotValidError:
        return False
    return True


def normalize_email_domains(domains: list[str]) -> list[str]:
    return sorted({domain.strip().lower() for domain in domains if domain.strip()})


def fetch_sso_providers(
    db_session: Session, enabled_only: bool = False
) -> list[SSOProvider]:
    stmt = select(SSOProvider).order_by(SSOProvider.id)
    if enabled_only:
        stmt = stmt.where(SSOProvider.enabled.is_(True))
    return list(db_session.scalars(stmt).all())


def enabled_provider_domains(db_session: Session) -> set[str]:
    """Every email domain across the workspace's enabled SSO providers."""
    return {
        domain
        for provider in fetch_sso_providers(db_session, enabled_only=True)
        for domain in provider.allowed_email_domains
    }


def fetch_sso_provider_by_name(
    db_session: Session, name: str, enabled_only: bool = False
) -> SSOProvider | None:
    """The login route must pass enabled_only=True so a disabled provider can
    never resolve into an authorization flow. The admin API leaves it False to
    read a disabled row for re-enabling."""
    stmt = select(SSOProvider).where(SSOProvider.name == name)
    if enabled_only:
        stmt = stmt.where(SSOProvider.enabled.is_(True))
    return db_session.scalars(stmt).first()


async def fetch_sso_provider_by_name_async(
    db_session: AsyncSession, name: str
) -> SSOProvider | None:
    """Async twin of fetch_sso_provider_by_name. Reads disabled rows too:
    disabling a provider stops new logins, not existing sessions."""
    stmt = select(SSOProvider).where(SSOProvider.name == name)
    return (await db_session.scalars(stmt)).first()


def fetch_sso_provider_by_id(
    db_session: Session, provider_id: int
) -> SSOProvider | None:
    return db_session.get(SSOProvider, provider_id)


def create_sso_provider(
    db_session: Session,
    name: str,
    display_name: str,
    provider_type: SSOProviderType,
    config: dict[str, Any],
    allowed_email_domains: list[str],
) -> SSOProvider:
    validate_sso_provider_name(name)
    provider = SSOProvider(
        name=name,
        display_name=display_name,
        provider_type=provider_type,
        config=validate_sso_config(provider_type, config),
        allowed_email_domains=normalize_email_domains(allowed_email_domains),
    )
    db_session.add(provider)
    db_session.commit()
    return provider


def update_sso_provider(
    db_session: Session,
    provider_id: int,
    display_name: str | None = None,
    config: dict[str, Any] | None = None,
    allowed_email_domains: list[str] | None = None,
) -> SSOProvider:
    """Partial update. Name and provider_type are immutable: linked login
    accounts and the login URL reference the name, and the type fixes the config
    shape. A None field is left unchanged, so the config (and its secrets) is
    only rewritten when a new one is supplied."""
    provider = db_session.get(SSOProvider, provider_id)
    if provider is None:
        raise ValueError(f"SSO provider {provider_id} does not exist")

    if display_name is not None:
        provider.display_name = display_name
    if config is not None:
        provider.config = validate_sso_config(  # ty: ignore[invalid-assignment]
            provider.provider_type, config
        )
    if allowed_email_domains is not None:
        provider.allowed_email_domains = normalize_email_domains(allowed_email_domains)

    db_session.commit()
    return provider


def set_sso_provider_enabled(
    db_session: Session, provider_id: int, enabled: bool
) -> SSOProvider:
    """Disabling keeps the provider's linked login accounts, so a re-enable
    signs the same users back in."""
    provider = db_session.get(SSOProvider, provider_id)
    if provider is None:
        raise ValueError(f"SSO provider {provider_id} does not exist")
    provider.enabled = enabled
    db_session.commit()
    return provider


class SSOProviderLinkCounts(BaseModel):
    linked_users: int
    # Users whose address came from a rename. They need the renamed-account
    # claim window to sign in through another provider.
    renamed_users: int


def count_sso_provider_links(db_session: Session, name: str) -> SSOProviderLinkCounts:
    links = OAuthAccount.__table__.c
    stmt = (
        select(
            func.count(func.distinct(links.user_id)),
            func.count(func.distinct(links.user_id)).filter(
                func.cardinality(User.prior_emails) > 0
            ),
        )
        .select_from(OAuthAccount)
        .join(User)
        .where(links.oauth_name == name)
    )
    linked, renamed = db_session.execute(stmt).one()
    return SSOProviderLinkCounts(linked_users=linked, renamed_users=renamed)


def email_domain_is_allowed(email: str, allowed_domains: Sequence[str]) -> bool:
    """True when ``allowed_domains`` is empty or holds the domain of ``email``."""
    if not allowed_domains:
        return True
    _, _, domain = email.rpartition("@")
    return domain.strip().lower() in allowed_domains


def _sso_links() -> Subquery:
    """(user_id, provider_name) for each provider that a user signed in
    through: the SSO rows of UserSignInMethod with a provider row."""
    methods = UserSignInMethod.__table__.c
    providers = SSOProvider.__table__.c
    return (
        select(methods.user_id, providers.name.label("provider_name"))
        .join_from(
            UserSignInMethod, SSOProvider, methods.sso_provider_id == providers.id
        )
        .subquery("sso_link")
    )


def _knows_password(user_id: ColumnElement[UUID]) -> ColumnElement[bool]:
    """True for a user with a PASSWORD row: the user knows the password."""
    methods = UserSignInMethod.__table__.c
    return (
        exists()
        .where(methods.user_id == user_id, methods.kind == SignInMethodKind.PASSWORD)
        .label("knows_password")
    )


class PasswordSignIn(BaseModel):
    """What decides if a password is a way in for a user: password login is
    on, the user knows the password (a PASSWORD row of UserSignInMethod), and the
    email passes the domain list that a password sign-in checks. An empty
    list restricts nothing."""

    model_config = ConfigDict(frozen=True)

    enabled: bool
    email_domains: tuple[str, ...] = ()

    def is_a_way_in(self, email: str, knows_password: bool) -> bool:
        return (
            self.enabled
            and knows_password
            and email_domain_is_allowed(email, self.email_domains)
        )


def fetch_sso_provider_stranded_user_emails(
    db_session: Session, name: str, *, password_sign_in: PasswordSignIn
) -> list[str]:
    """Emails, in order, of the active users who cannot sign in when this
    provider is off or gone: they sign in through it and through no other
    enabled provider, and a password is not a way in for them (see
    PasswordSignIn). The providers of a user are the SSO rows of
    UserSignInMethod, which also hold SAML sign-ins."""
    links = _sso_links().c
    other_enabled_names = select(SSOProvider.name).where(
        SSOProvider.enabled.is_(True), SSOProvider.name != name
    )
    other_link_user_ids = select(links.user_id).where(
        links.provider_name.in_(other_enabled_names)
    )
    user_columns = User.__table__.c
    stmt = (
        select(user_columns.email, _knows_password(user_columns.id))
        .where(
            user_columns.is_active.is_(True),
            user_columns.id.in_(
                select(links.user_id).where(links.provider_name == name)
            ),
            user_columns.id.not_in(other_link_user_ids),
        )
        .distinct()
        .order_by(user_columns.email)
    )
    return [
        email
        for email, knows_password in db_session.execute(stmt)
        if not password_sign_in.is_a_way_in(email, knows_password)
    ]


def admin_sign_in_survives_provider_off(
    db_session: Session,
    name: str,
    admin_user_ids: list[UUID],
    password_sign_in: PasswordSignIn,
) -> bool:
    """False when turning this provider off takes the admins' way in: an admin
    signs in through it, and no admin has a link to another enabled provider
    or a password that is a way in (see PasswordSignIn)."""
    links = _sso_links().c
    provider_names_by_admin: dict[UUID, set[str]] = {
        admin_id: set() for admin_id in admin_user_ids
    }
    for user_id, provider_name in db_session.execute(
        select(links.user_id, links.provider_name).where(
            links.user_id.in_(admin_user_ids), links.provider_name.is_not(None)
        )
    ):
        provider_names_by_admin[user_id].add(provider_name)
    if not any(name in names for names in provider_names_by_admin.values()):
        return True

    other_enabled_names = {
        provider.name
        for provider in fetch_sso_providers(db_session, enabled_only=True)
        if provider.name != name
    }
    user_columns = User.__table__.c
    admins_with_password = {
        admin_id
        for admin_id, email, knows_password in db_session.execute(
            select(
                user_columns.id, user_columns.email, _knows_password(user_columns.id)
            ).where(user_columns.id.in_(admin_user_ids))
        )
        if password_sign_in.is_a_way_in(email, knows_password)
    }
    return any(
        bool(names & other_enabled_names) or admin_id in admins_with_password
        for admin_id, names in provider_names_by_admin.items()
    )


def sign_in_user_id(user: User | None) -> UUID | None:
    """The id of a user who signs in on the web, so a change to a sign-in
    method can lock that user out. None for a caller that does not: an API key
    authenticates with its key."""
    if (
        user is None
        or not user.account_type.is_web_login()
        or is_api_key_email_address(user.email)
    ):
        return None
    return user.id


def user_sign_in_survives_provider_off(
    db_session: Session, name: str, user_id: UUID, *, password_sign_in: PasswordSignIn
) -> bool:
    """False when turning this provider off locks this user out: the user
    signs in through it, has no link to another enabled provider, and a
    password is not a way in (see PasswordSignIn)."""
    user_columns = User.__table__.c
    row = db_session.execute(
        select(user_columns.email, _knows_password(user_columns.id)).where(
            user_columns.id == user_id
        )
    ).first()
    if row is not None and password_sign_in.is_a_way_in(row.email, row.knows_password):
        return True
    links = _sso_links().c
    provider_names = set(
        db_session.scalars(
            select(links.provider_name).where(
                links.user_id == user_id, links.provider_name.is_not(None)
            )
        ).all()
    )
    if name not in provider_names:
        return True
    other_enabled_names = {
        provider.name
        for provider in fetch_sso_providers(db_session, enabled_only=True)
        if provider.name != name
    }
    return bool(provider_names & other_enabled_names)


def user_keeps_a_way_in_without(
    db_session: Session,
    user_id: UUID,
    method_id: int,
    *,
    password_sign_in: PasswordSignIn,
) -> bool:
    """True when the user can still sign in after this sign-in method is
    taken away: with a password that is a way in (see PasswordSignIn), or
    through an enabled provider. An emailed link and a JWT do not count: the
    workspace can turn them off."""
    methods = UserSignInMethod.__table__.c
    kept = db_session.execute(
        select(methods.kind, methods.sso_provider_id).where(
            methods.user_id == user_id, methods.id != method_id
        )
    ).all()
    email = db_session.scalar(
        select(User.__table__.c.email).where(User.__table__.c.id == user_id)
    )
    if email is None:
        return False
    if any(
        kind == SignInMethodKind.PASSWORD for kind, _ in kept
    ) and password_sign_in.is_a_way_in(email, knows_password=True):
        return True
    enabled_ids = {
        provider.id for provider in fetch_sso_providers(db_session, enabled_only=True)
    }
    return any(provider_id in enabled_ids for _, provider_id in kept)


def fetch_password_only_user_emails(db_session: Session) -> list[str]:
    """Emails, in order, of the active users whose only way in is a password:
    they know it and have signed in through no provider. With
    password login off, each can sign in only through SSO with the same email,
    which works when the identity provider knows that email."""
    links = _sso_links().c
    user_columns = User.__table__.c
    stmt = (
        select(user_columns.email)
        .where(
            user_columns.is_active.is_(True),
            user_columns.account_type == AccountType.STANDARD,
            _knows_password(user_columns.id),
            user_columns.id.not_in(
                select(links.user_id).where(links.provider_name.is_not(None))
            ),
            ~api_key_email_clause(user_columns.email),
            user_columns.email != ANONYMOUS_USER_EMAIL,
            user_columns.email != NO_AUTH_PLACEHOLDER_USER_EMAIL,
        )
        .order_by(user_columns.email)
    )
    return list(db_session.scalars(stmt).all())


def admin_has_enabled_provider_link(
    db_session: Session, admin_user_ids: list[UUID]
) -> bool:
    """True when an admin can sign in with password login off: the admin has
    signed in through an enabled provider (an SSO row of UserSignInMethod)."""
    links = _sso_links().c
    enabled_names = select(SSOProvider.name).where(SSOProvider.enabled.is_(True))
    stmt = (
        select(links.user_id)
        .where(
            links.user_id.in_(admin_user_ids), links.provider_name.in_(enabled_names)
        )
        .limit(1)
    )
    return db_session.execute(stmt).first() is not None


async def lock_sso_provider_for_share(
    db_session: AsyncSession, provider_id: int
) -> bool:
    """Share-lock the row until the session's transaction ends. A delete waits
    behind it, and a row that is already gone returns False."""
    stmt = (
        select(SSOProvider.id)
        .where(SSOProvider.id == provider_id)
        .with_for_update(read=True)
    )
    return (await db_session.execute(stmt)).scalar_one_or_none() is not None


def delete_sso_provider_row__no_commit(db_session: Session, provider_id: int) -> str:
    """First half of a hard delete. Flushing the row delete waits for logins
    holding its share lock, so everything they wrote is visible to the cleanup
    that follows. Returns the name the links and catalog copies carry."""
    provider = db_session.get(SSOProvider, provider_id)
    if provider is None:
        raise ValueError(f"SSO provider {provider_id} does not exist")
    name = provider.name
    db_session.delete(provider)
    db_session.flush()
    return name


def delete_sso_provider_links__no_commit(db_session: Session, name: str) -> None:
    """Second half: drop the login links. A row left unlinked and never renamed
    is claimable by email, so its users sign in through a remaining provider
    into the same account.

    The provider row takes its sign-in method rows with it, and each method
    row takes its oauth_account rows (foreign keys). This removes the links
    that those keys do not reach: a link with no method, which an API pod of
    the release before that column wrote during an upgrade, and a link with
    this name that the login from environment credentials made."""
    db_session.execute(
        delete(OAuthAccount).where(OAuthAccount.__table__.c.oauth_name == name)
    )


def _legacy_saml_imported(kv_store: KeyValueStore) -> bool:
    try:
        return kv_store.load(KV_LEGACY_SAML_IMPORTED_KEY) is True
    except KvKeyNotFoundError:
        return False


def seed_saml_provider_from_conf_dir(db_session: Session) -> None:
    """Import a legacy single-config SAML_CONF_DIR/settings.json into a provider
    row on api_server startup (the api_server has the mount; the migration job
    does not). Runs once per deployment, so an admin who deletes the imported
    row keeps it deleted. Safe under concurrent pods."""
    if MULTI_TENANT:
        logger.debug("Skipping legacy SAML seed because multi-tenant mode is enabled")
        return

    # This env read exists only to migrate legacy AUTH_TYPE=saml deployments
    # to a provider row.
    if (os.environ.get("AUTH_TYPE") or "").lower() != "saml":
        logger.debug("Skipping legacy SAML seed because auth type is not saml")
        return

    kv_store = get_kv_store()
    if _legacy_saml_imported(kv_store):
        logger.debug("Skipping legacy SAML seed because it already ran")
        return

    for provider in fetch_sso_providers(db_session):
        if provider.provider_type is SSOProviderType.SAML:
            logger.debug(
                "Skipping legacy SAML seed because a SAML provider already exists"
            )
            kv_store.store(KV_LEGACY_SAML_IMPORTED_KEY, True)
            return

    settings_path = Path(SAML_CONF_DIR) / "settings.json"
    try:
        raw_settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except OSError as e:
        logger.debug(
            "Skipping legacy SAML seed because %s could not be read: %s",
            settings_path,
            e,
        )
        return
    except ValueError as e:
        logger.info(
            "Skipping legacy SAML seed because %s is invalid JSON: %s",
            settings_path,
            e,
        )
        return

    settings = raw_settings if isinstance(raw_settings, dict) else {}

    def get_nested_value(settings_dict: dict[str, Any], *keys: str) -> Any:
        value: Any = settings_dict
        for key in keys:
            if not isinstance(value, dict):
                return None
            value = value.get(key)
        return value

    idp_entity_id = get_nested_value(settings, "idp", "entityId")
    idp_sso_url = get_nested_value(settings, "idp", "singleSignOnService", "url")
    idp_x509_cert = get_nested_value(settings, "idp", "x509cert")
    sp_entity_id = get_nested_value(settings, "sp", "entityId")
    sp_x509_cert = get_nested_value(settings, "sp", "x509cert")

    sp_private_key: str | None = None
    sp_private_key_path = Path(SAML_CONF_DIR) / "certs" / "sp.key"
    try:
        sp_private_key = sp_private_key_path.read_text(encoding="utf-8")
    except OSError:
        sp_private_key = None

    required_values = (
        idp_entity_id,
        idp_sso_url,
        idp_x509_cert,
        sp_entity_id,
    )
    if not all(isinstance(value, str) and value for value in required_values):
        logger.info(
            "Skipping legacy SAML seed because %s is missing required IdP settings",
            settings_path,
        )
        return

    config: dict[str, Any] = {
        "idp_entity_id": idp_entity_id,
        "idp_sso_url": idp_sso_url,
        "idp_x509_cert": idp_x509_cert,
        "sp_entity_id": sp_entity_id,
    }
    if isinstance(sp_x509_cert, str) and sp_x509_cert:
        config["sp_x509_cert"] = sp_x509_cert
    if sp_private_key:
        config["sp_private_key"] = sp_private_key

    try:
        create_sso_provider(
            db_session,
            name="saml",
            display_name="SAML SSO",
            provider_type=SSOProviderType.SAML,
            config=config,
            allowed_email_domains=[domain.lower() for domain in VALID_EMAIL_DOMAINS],
        )
    except IntegrityError:
        db_session.rollback()
        logger.debug("Skipping legacy SAML seed because another pod created the row")
    kv_store.store(KV_LEGACY_SAML_IMPORTED_KEY, True)
