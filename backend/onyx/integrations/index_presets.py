"""The OAuth settings of a source's index-only integration (kind ``index``).
An admin enters only the client ID and secret from the vendor's console;
the preset gives the URLs, the parameters and the token endpoint
authentication. Entered values win, e.g. for a test server."""

from pydantic import BaseModel, ConfigDict

from onyx.configs.constants import DocumentSource
from onyx.db.enums import IntegrationOAuthProviderMode, OAuthTokenEndpointAuthMethod
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import CatalogSetup, CatalogSetupStep
from onyx.server.features.integrations.models import IndexPresetView, OAuthClientInput


class IndexOAuthPreset(BaseModel):
    model_config = ConfigDict(frozen=True)

    source: DocumentSource
    name: str
    authorization_url: str
    token_url: str
    additional_params: dict[str, str] = {}
    token_endpoint_auth_method: OAuthTokenEndpointAuthMethod
    scopes: tuple[str, ...] = ()
    setup: CatalogSetup


# Notion public-integration OAuth: no scopes (the integration's capabilities
# are set in Notion), owner=user, HTTP Basic at the token endpoint. A refresh
# also rotates the refresh token.
NOTION_INDEX_PRESET = IndexOAuthPreset(
    source=DocumentSource.NOTION,
    name="Notion",
    authorization_url="https://api.notion.com/v1/oauth/authorize",
    token_url="https://api.notion.com/v1/oauth/token",
    additional_params={"owner": "user"},
    token_endpoint_auth_method=OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC,
    setup=CatalogSetup(
        console_url="https://app.notion.com/developers/connections",
        steps=(
            CatalogSetupStep(
                text="In Notion's developer portal, select New connection. Select "
                "OAuth as the authentication method.",
                url="https://app.notion.com/developers/connections",
            ),
            CatalogSetupStep(
                text="Under Capabilities, turn on Read content. Turn off each "
                "capability that inserts or updates content.",
            ),
            CatalogSetupStep(
                text="Under OAuth domain and URIs, add this redirect URI.",
                shows="redirect_uri",
            ),
            CatalogSetupStep(
                text="Copy the OAuth client ID and the OAuth client secret into Onyx.",
            ),
        ),
    ),
)

INDEX_PRESETS: dict[DocumentSource, IndexOAuthPreset] = {
    NOTION_INDEX_PRESET.source: NOTION_INDEX_PRESET,
}


def index_preset(source: DocumentSource) -> IndexOAuthPreset:
    preset = INDEX_PRESETS.get(source)
    if preset is None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Onyx has no index-only sign-in settings for {source.value}. Enter "
            "the OAuth client settings and leave out the source.",
        )
    return preset


def index_preset_of(authorization_url: str | None) -> IndexOAuthPreset | None:
    """The preset whose authorization URL the stored client uses."""
    return next(
        (
            preset
            for preset in INDEX_PRESETS.values()
            if preset.authorization_url == authorization_url
        ),
        None,
    )


def with_index_preset(
    preset: IndexOAuthPreset, oauth_client: OAuthClientInput | None
) -> OAuthClientInput:
    """The client with the preset's settings where the admin entered none."""
    if oauth_client is None:
        oauth_client = OAuthClientInput(
            provider_mode=IntegrationOAuthProviderMode.MANUAL
        )
    return oauth_client.model_copy(
        update={
            "authorization_url": oauth_client.authorization_url
            or preset.authorization_url,
            "token_url": oauth_client.token_url or preset.token_url,
            "additional_params": (
                oauth_client.additional_params
                if oauth_client.additional_params is not None
                else dict(preset.additional_params)
            ),
            "token_endpoint_auth_method": oauth_client.token_endpoint_auth_method
            or preset.token_endpoint_auth_method,
            "scopes": (
                oauth_client.scopes
                if oauth_client.scopes is not None
                else list(preset.scopes)
            ),
        }
    )


def index_preset_views(redirect_uri: str) -> list[IndexPresetView]:
    return [
        IndexPresetView(
            source=preset.source,
            name=preset.name,
            authorization_url=preset.authorization_url,
            token_url=preset.token_url,
            redirect_uri=redirect_uri,
            console_url=preset.setup.console_url,
            setup_steps=list(preset.setup.steps),
        )
        for preset in INDEX_PRESETS.values()
    ]
