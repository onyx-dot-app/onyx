from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest

from onyx.db.enums import IntegrationKind
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import oauth
from onyx.integrations.connection_models import IntegrationOAuthAttemptPayload


def _client(authorization_url: str) -> MagicMock:
    client = MagicMock()
    client.authorization_url = authorization_url
    client.token_url = "https://token.example/token"
    client.scopes = ["openid", "email"]
    client.additional_params = {"prompt": "consent"}
    return client


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(url).query)


def test_extra_scopes_join_the_integration_scopes() -> None:
    url = oauth._manual_authorization_url(
        MagicMock(),
        _client("https://login.example/authorize"),
        "client",
        "https://onyx.example/callback",
        "state",
        None,
        extra_scopes=["email", "files.read"],
    )
    query = _query(url)
    assert query["scope"] == ["openid email files.read"]
    assert query["prompt"] == ["consent"]
    assert "include_granted_scopes" not in query


def test_google_keeps_the_scopes_granted_before() -> None:
    url = oauth._manual_authorization_url(
        MagicMock(),
        _client("https://accounts.google.com/o/oauth2/v2/auth"),
        "client",
        "https://onyx.example/callback",
        "state",
        None,
        extra_scopes=["https://www.googleapis.com/auth/drive.readonly"],
    )
    assert _query(url)["include_granted_scopes"] == ["true"]


def test_no_extra_scopes_keep_the_url() -> None:
    url = oauth._manual_authorization_url(
        MagicMock(),
        _client("https://accounts.google.com/o/oauth2/v2/auth"),
        "client",
        "https://onyx.example/callback",
        "state",
        None,
    )
    query = _query(url)
    assert query["scope"] == ["openid email"]
    assert "include_granted_scopes" not in query


def test_completed_sign_in_connects_the_template() -> None:
    payload = IntegrationOAuthAttemptPayload(
        integration_id=3,
        for_organization=False,
        configuration_fingerprint="0" * 64,
        personal_index_connector_id=11,
    )
    integration = MagicMock(id=3, kind=IntegrationKind.API)
    oauth_client = MagicMock()
    oauth_client.provider_mode.discovers = False
    user = MagicMock()
    db_session = MagicMock()
    connect_after_sign_in = MagicMock()
    with (
        patch.object(oauth.INTEGRATION_OAUTH_ATTEMPTS, "consume") as consume,
        patch.object(oauth, "get_integration_by_id", return_value=integration),
        patch.object(oauth, "_check_may_connect", return_value=False),
        patch.object(oauth, "_check_settings_unchanged", return_value=oauth_client),
        patch.object(oauth, "_complete_manual"),
        patch.object(oauth, "set_member_on__no_commit"),
        patch.object(
            oauth,
            "fetch_ee_implementation_or_noop",
            return_value=connect_after_sign_in,
        ) as fetch,
    ):
        consume.return_value.payload = payload
        oauth.complete_integration_oauth("code", "state", user, db_session)
    fetch.assert_called_once_with(
        "onyx.personal_index.connect", "connect_after_sign_in"
    )
    connect_after_sign_in.assert_called_once_with(db_session, user, 11)


def test_attempt_payload_defaults_to_no_template() -> None:
    payload = IntegrationOAuthAttemptPayload(
        integration_id=3, for_organization=False, configuration_fingerprint="0" * 64
    )
    assert payload.personal_index_connector_id is None


def test_an_ordinary_attempt_stores_no_personal_index_keys() -> None:
    """An API pod of the previous release reads the attempt with
    extra="forbid", so a key it does not know fails the sign-in."""
    payload = IntegrationOAuthAttemptPayload(
        integration_id=3, for_organization=False, configuration_fingerprint="0" * 64
    )
    stored = payload.model_dump_json()
    assert "personal_index_connector_id" not in stored
    assert "extra_scopes" not in stored


def test_an_inactive_user_stores_no_token() -> None:
    """A deactivation can land between the sign-in start and its callback.
    The callback locks the user row and refuses an inactive user before it
    stores the token."""
    payload = IntegrationOAuthAttemptPayload(
        integration_id=3,
        for_organization=False,
        configuration_fingerprint="0" * 64,
        personal_index_connector_id=11,
    )
    integration = MagicMock(id=3, kind=IntegrationKind.API)
    oauth_client = MagicMock()
    oauth_client.provider_mode.discovers = False
    with (
        patch.object(oauth.INTEGRATION_OAUTH_ATTEMPTS, "consume") as consume,
        patch.object(oauth, "get_integration_by_id", return_value=integration),
        patch.object(oauth, "_check_may_connect", return_value=False),
        patch.object(oauth, "_check_settings_unchanged", return_value=oauth_client),
        patch.object(oauth, "lock_user_row", return_value=False) as lock_user_row,
        patch.object(oauth, "_complete_manual") as complete_manual,
        patch.object(oauth, "set_member_on__no_commit") as set_member_on,
        patch.object(oauth, "fetch_ee_implementation_or_noop") as fetch,
    ):
        consume.return_value.payload = payload
        with pytest.raises(OnyxError) as error:
            oauth.complete_integration_oauth("code", "state", MagicMock(), MagicMock())

    assert error.value.error_code == OnyxErrorCode.UNAUTHORIZED
    assert lock_user_row.call_args.kwargs == {"share": True}
    complete_manual.assert_not_called()
    set_member_on.assert_not_called()
    fetch.assert_not_called()


def test_the_mcp_token_write_checks_the_user_in_its_own_session() -> None:
    session = MagicMock()
    with (
        patch.object(oauth, "lock_user_row", return_value=False),
        pytest.raises(OnyxError),
    ):
        oauth._require_active_user(session, uuid4())


@pytest.mark.parametrize(
    "answer_scope, stored",
    [
        (None, ["openid", "email", "drive"]),
        ("openid", ["openid"]),
    ],
)
def test_a_token_answer_without_scope_grants_the_requested_scopes(
    answer_scope: str | None, stored: list[str]
) -> None:
    """RFC 6749 section 5.1: an answer that leaves out ``scope`` grants the
    scopes that the sign-in asked for."""
    payload = IntegrationOAuthAttemptPayload(
        integration_id=3,
        for_organization=False,
        configuration_fingerprint="0" * 64,
        personal_index_connector_id=11,
        extra_scopes=["drive"],
    )
    oauth_client = _client("https://a")
    oauth_client.token_endpoint_auth_method = "client_secret_post"
    token_data = {"access_token": "token"}
    if answer_scope is not None:
        token_data["scope"] = answer_scope
    with (
        patch.object(oauth, "_client_id_and_secret", return_value=("id", "secret")),
        patch.object(oauth, "_manual_urls", return_value=("https://a", "https://t")),
        patch.object(oauth, "validate_oauth_endpoint_url"),
        patch.object(oauth, "exchange_oauth_code_for_token", return_value=token_data),
        patch.object(oauth, "_lock_and_check_settings_unchanged"),
        patch.object(oauth, "integration_oauth_redirect_uri", return_value="https://r"),
        patch.object(oauth, "upsert_connection__no_commit") as upsert,
    ):
        oauth._complete_manual(
            MagicMock(id=3), oauth_client, payload, uuid4(), "code", MagicMock()
        )

    assert upsert.call_args.kwargs["granted_scopes"] == stored
