"""The ``index`` integration kind: an integration that only signs users in,
with a manual OAuth client, for a personal index template."""

from unittest.mock import MagicMock, patch

import pytest

from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    IntegrationKind,
    IntegrationOAuthProviderMode,
)
from onyx.db.integration import insert_integration__no_commit
from onyx.db.models import Integration
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import craft, oauth, service
from onyx.server.features.integrations.models import (
    IndexOnlyConfig,
    IntegrationShape,
    OAuthClientInput,
)


def _manual_client() -> OAuthClientInput:
    return OAuthClientInput(
        provider_mode=IntegrationOAuthProviderMode.MANUAL,
        authorization_url="https://api.notion.com/v1/oauth/authorize",
        token_url="https://api.notion.com/v1/oauth/token",
        client_id="client",
        client_secret="secret",
    )


def _index_integration() -> Integration:
    return Integration(
        id=7,
        kind=IntegrationKind.INDEX,
        name="Notion index",
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
    )


def test_index_integration_has_the_index_only_shape() -> None:
    integration = _index_integration()

    assert service._shapes([integration]) == {7: IntegrationShape.INDEX_ONLY}
    assert (
        service._config_view(integration, IntegrationShape.INDEX_ONLY, MagicMock())
        == IndexOnlyConfig()
    )


def test_index_only_sign_in_takes_a_manual_client_per_user() -> None:
    service._validate_sign_in(
        shape=IntegrationShape.INDEX_ONLY,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.OAUTH2,
        header_template=None,
        oauth_client=_manual_client(),
        stored_client=None,
    )


@pytest.mark.parametrize(
    ("auth_mode", "auth_method", "provider_mode"),
    [
        (
            IntegrationAuthMode.SHARED,
            IntegrationAuthMethod.OAUTH2,
            IntegrationOAuthProviderMode.MANUAL,
        ),
        (
            IntegrationAuthMode.INDIVIDUAL,
            IntegrationAuthMethod.API_KEY,
            IntegrationOAuthProviderMode.MANUAL,
        ),
        (
            IntegrationAuthMode.INDIVIDUAL,
            IntegrationAuthMethod.OAUTH2,
            IntegrationOAuthProviderMode.DISCOVERY,
        ),
    ],
)
def test_index_only_sign_in_refuses_other_settings(
    auth_mode: IntegrationAuthMode,
    auth_method: IntegrationAuthMethod,
    provider_mode: IntegrationOAuthProviderMode,
) -> None:
    client = _manual_client().model_copy(update={"provider_mode": provider_mode})
    with pytest.raises(OnyxError):
        service._validate_sign_in(
            shape=IntegrationShape.INDEX_ONLY,
            auth_mode=auth_mode,
            auth_method=auth_method,
            header_template=None,
            oauth_client=client,
            stored_client=None,
        )


def test_index_integration_has_no_tool_or_api_app() -> None:
    with pytest.raises(ValueError):
        insert_integration__no_commit(
            name="x",
            description=None,
            owner_user_id=None,
            installation_policy=MagicMock(),
            auth_mode=IntegrationAuthMode.INDIVIDUAL,
            auth_method=IntegrationAuthMethod.OAUTH2,
            credential_fields=None,
            header_template=None,
            tool_id=3,
            index_only=True,
            db_session=MagicMock(),
        )


def test_index_integration_signs_in_through_the_manual_path() -> None:
    integration = _index_integration()

    assert oauth.integration_oauth_redirect_uri(integration) == (
        oauth._MANUAL_REDIRECT_URI
    )
    assert not craft._has_chat_tools(integration)


def test_index_integration_actions_refresh_is_refused() -> None:
    with (
        patch.object(service, "sync_integration_actions__no_commit") as sync,
        pytest.raises(OnyxError),
    ):
        service._discover_and_sync(_index_integration(), None, MagicMock())
    sync.assert_not_called()
