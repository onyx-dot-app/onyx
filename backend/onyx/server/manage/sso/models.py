from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from onyx.db.enums import SSOProviderType
from onyx.db.models import SSOProvider
from onyx.db.sso_provider import mask_secret_config_values, sso_login_callback_uri


class SSOProviderCreateRequest(BaseModel):
    name: str
    display_name: str
    provider_type: SSOProviderType
    config: dict[str, Any]
    allowed_email_domains: list[str]


class SSOProviderUpdateRequest(BaseModel):
    display_name: str | None = None
    allowed_email_domains: list[str] | None = None
    config: dict[str, Any] | None = None


class SSOProviderEnabledRequest(BaseModel):
    enabled: bool


class SSOLoginDomainStatus(BaseModel):
    domain: str
    verified: bool
    # Whether the provider holding this domain is saved. Verification needs a
    # saved claim, so the record shows first and verifying unlocks on save.
    claimed: bool = False
    record_host: str | None = None
    record_value: str | None = None


class SSOLoginDomainsResponse(BaseModel):
    domains: list[SSOLoginDomainStatus]


class SSODomainVerifyRequest(BaseModel):
    domain: str


class SSODomainRecordsRequest(BaseModel):
    domains: list[str]


class SSOSignInLocksResponse(BaseModel):
    """The switches that the backend refuses to turn off, because the admin
    who asks, or every admin, could not sign in afterwards. The admin UI
    disables them before a click."""

    # Enabled providers whose turn-off locks out the admin who asks.
    self_lockout_provider_ids: list[int]
    # True when turning password login off locks out the admin who asks.
    self_lockout_password_login: bool
    # Enabled providers whose turn-off leaves no admin who can sign in.
    admin_lockout_provider_ids: list[int]
    # True when turning password login off leaves no admin who can sign in.
    admin_lockout_password_login: bool


class SSOProviderHandoffResponse(BaseModel):
    linked_users: int
    renamed_users: int
    # Users who cannot sign in when the provider is off or gone: it is their
    # only enabled provider.
    stranded_user_emails: list[str]


class SSOProviderRedirectUriTemplatesResponse(BaseModel):
    # The redirect URI of a new provider of each type, with `name_placeholder`
    # where the provider's name goes. The client fills it in as the admin types.
    name_placeholder: str
    templates: dict[SSOProviderType, str]


class SSOProviderResponse(BaseModel):
    id: int
    name: str
    display_name: str
    provider_type: SSOProviderType
    enabled: bool
    allowed_email_domains: list[str]
    config: dict[str, Any]
    redirect_uri: str

    @classmethod
    def from_model(cls, provider: SSOProvider, web_domain: str) -> SSOProviderResponse:
        # Only secrets are masked, so the URI computed below matches what the
        # flow sends.
        config = (
            mask_secret_config_values(
                provider.provider_type, provider.config.get_value(apply_mask=False)
            )
            if provider.config
            else {}
        )
        redirect_uri = sso_login_callback_uri(provider, config, web_domain)

        return cls(
            id=provider.id,
            name=provider.name,
            display_name=provider.display_name,
            provider_type=provider.provider_type,
            enabled=provider.enabled,
            allowed_email_domains=provider.allowed_email_domains,
            config=config,
            redirect_uri=redirect_uri,
        )
