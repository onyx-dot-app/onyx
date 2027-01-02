import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import requests
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials

from onyx.configs.app_configs import (
    OAUTH_GOOGLE_DRIVE_CLIENT_ID,
    OAUTH_GOOGLE_DRIVE_CLIENT_SECRET,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.google_utils.shared_constants import (
    DB_CREDENTIALS_AUTHENTICATION_METHOD,
    DB_CREDENTIALS_DICT_SERVICE_ACCOUNT_KEY,
    DB_CREDENTIALS_DICT_TOKEN_KEY,
    DB_CREDENTIALS_PRIMARY_ADMIN_KEY,
    GOOGLE_SCOPES,
    GOOGLE_TOKEN_URI,
    GoogleOAuthAuthenticationMethod,
)
from onyx.utils.logger import setup_logger

if TYPE_CHECKING:
    # The token source reads the database; connector modules must not
    # import it at load time.
    from onyx.connectors.personal_index.token_source import IntegrationTokenSource

logger = setup_logger()

# A token of the token source with no expiry is read again after this long.
_TOKEN_SOURCE_DEFAULT_LIFETIME = timedelta(minutes=5)
# How long a token near its expiry is used before it is read again. The
# token source refreshes a token that has less than 2 minutes left, so this
# must be shorter.
_TOKEN_SOURCE_MIN_USE = timedelta(seconds=30)
# At least google-auth's refresh threshold (3 min 45 s in google-auth
# 2.x, in a private module). google-auth refuses a refresh_handler expiry
# inside its threshold; a unit test fails if an upgrade raises it.
GOOGLE_REFRESH_THRESHOLD = timedelta(minutes=5)

_TOKEN_CONNECTION_ERRORS: tuple[type[Exception], ...] = (
    TransportError,
    requests.ConnectionError,
    requests.Timeout,
    ConnectionError,
    TimeoutError,
)


class GoogleUnreachableError(ConnectionError):
    """A token refresh got no answer from Google, or only a server error, so
    the credential's state is unknown. The original error is the cause."""


@contextmanager
def _token_request() -> Iterator[None]:
    try:
        yield
    except _TOKEN_CONNECTION_ERRORS as e:
        raise GoogleUnreachableError(
            f"Onyx cannot reach Google to refresh the token: {e}"
        ) from e
    except RefreshError as e:
        # google-auth marks a 5xx that outlasted its retries as retryable: the
        # token endpoint failed, it did not reject the credential.
        if not e.retryable:
            raise
        raise GoogleUnreachableError(
            f"Google's token endpoint failed to refresh the token: {e}"
        ) from e


def sanitize_oauth_credentials(oauth_creds: OAuthCredentials) -> str:
    """we really don't want to be persisting the client id and secret anywhere but the
    environment.

    Returns a string of serialized json.
    """

    # strip the client id and secret
    oauth_creds_json_str = oauth_creds.to_json()
    oauth_creds_sanitized_json: dict[str, Any] = json.loads(oauth_creds_json_str)
    oauth_creds_sanitized_json.pop("client_id", None)
    oauth_creds_sanitized_json.pop("client_secret", None)
    oauth_creds_sanitized_json_str = json.dumps(oauth_creds_sanitized_json)
    return oauth_creds_sanitized_json_str


def get_google_oauth_creds(
    token_json_str: str, source: DocumentSource
) -> OAuthCredentials | None:
    """creds_json only needs to contain client_id, client_secret and refresh_token to
    refresh the creds.

    expiry and token are optional ... however, if passing in expiry, token
    should also be passed in or else we may not return any creds.
    (probably a sign we should refactor the function)

    Returns None when Google rejects the refresh. Raises
    ``GoogleUnreachableError`` when the refresh gets no answer.
    """
    creds_json = json.loads(token_json_str)
    creds = OAuthCredentials.from_authorized_user_info(
        info=creds_json,
        scopes=GOOGLE_SCOPES[source],
    )
    if creds.valid:
        return creds

    if creds.expired and creds.refresh_token:
        try:
            with _token_request():
                creds.refresh(Request())
            if creds.valid:
                logger.notice("Refreshed Google Drive tokens.")
                return creds
        except GoogleUnreachableError:
            raise
        except Exception:
            logger.exception("Failed to refresh google drive access token")
            return None

    return None


def _google_expiry(expires_at: datetime | None) -> datetime:
    """The expiry that google-auth gets for a token of the token source: naive
    UTC, as google-auth compares it. google-auth refuses a token that expires
    within its refresh threshold, but the token source passes on a token
    that has at least 2 minutes left. Such a token is reported valid for a
    short time past the threshold, so it is used for that time and then read
    again."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if expires_at is None:
        return now + _TOKEN_SOURCE_DEFAULT_LIFETIME
    expiry = expires_at.astimezone(timezone.utc).replace(tzinfo=None)
    return max(expiry, now + GOOGLE_REFRESH_THRESHOLD + _TOKEN_SOURCE_MIN_USE)


def get_integration_token_creds(
    token_source: "IntegrationTokenSource",
) -> OAuthCredentials:
    """OAuth credentials that read the user's access token from a personal
    index token source. They hold no refresh token and no client secret:
    when the token is near its expiry, or Google refuses it with a 401,
    google-auth calls the refresh handler, which reads the token source
    again. The source refreshes under the one lock per connection, so
    indexing, the re-check and plugin calls do not race on a rotating
    refresh token. An OAuth credential always acts as the user who granted
    it: it cannot impersonate another user.

    The handler raises CredentialExpiredError when the connection is gone or
    needs a reconnect."""

    def refresh_handler(
        request: Request,  # noqa: ARG001
        scopes: Sequence[str] | None = None,  # noqa: ARG001
    ) -> tuple[str, datetime]:
        token = token_source.get_access_token()
        return token.access_token, _google_expiry(token.expires_at)

    return OAuthCredentials(token=None, refresh_handler=refresh_handler)


def get_google_creds(
    credentials: dict[str, str],
    source: DocumentSource,
) -> tuple[ServiceAccountCredentials | OAuthCredentials, dict[str, str] | None]:
    """Checks for two different types of credentials.
    (1) A credential which holds a token acquired via a user going through
    the Google OAuth flow.
    (2) A credential which holds a service account key JSON file, which
    can then be used to impersonate any user in the workspace.

    Return a tuple where:
        The first element is the requested credentials
        The second element is a new credentials dict that the caller should write back
        to the db. This happens if token rotation occurs while loading credentials.

    Raises ``GoogleUnreachableError`` when a token refresh gets no answer, and
    ``PermissionError`` when Google rejects the credential.
    """
    oauth_creds = None
    service_creds = None
    new_creds_dict = None
    if DB_CREDENTIALS_DICT_TOKEN_KEY in credentials:
        authentication_method: str = credentials.get(
            DB_CREDENTIALS_AUTHENTICATION_METHOD,
            GoogleOAuthAuthenticationMethod.UPLOADED.value,
        )

        credentials_dict_str = credentials[DB_CREDENTIALS_DICT_TOKEN_KEY]
        credentials_dict = json.loads(credentials_dict_str)

        # only send what get_google_oauth_creds needs
        authorized_user_info = {}

        # oauth_interactive is sanitized and needs credentials from the environment
        if (
            authentication_method
            == GoogleOAuthAuthenticationMethod.OAUTH_INTERACTIVE.value
        ):
            authorized_user_info["client_id"] = OAUTH_GOOGLE_DRIVE_CLIENT_ID
            authorized_user_info["client_secret"] = OAUTH_GOOGLE_DRIVE_CLIENT_SECRET
        else:
            authorized_user_info["client_id"] = credentials_dict["client_id"]
            authorized_user_info["client_secret"] = credentials_dict["client_secret"]

        authorized_user_info["refresh_token"] = credentials_dict["refresh_token"]

        authorized_user_info["token"] = credentials_dict["token"]
        authorized_user_info["expiry"] = credentials_dict["expiry"]

        token_json_str = json.dumps(authorized_user_info)
        oauth_creds = get_google_oauth_creds(
            token_json_str=token_json_str, source=source
        )

        if oauth_creds:
            if oauth_creds.refresh_token != authorized_user_info["refresh_token"]:
                # if oauth_interactive, sanitize the credentials so they don't get stored in the db
                if (
                    authentication_method
                    == GoogleOAuthAuthenticationMethod.OAUTH_INTERACTIVE.value
                ):
                    oauth_creds_json_str = sanitize_oauth_credentials(oauth_creds)
                else:
                    oauth_creds_json_str = oauth_creds.to_json()

                new_creds_dict = {
                    DB_CREDENTIALS_DICT_TOKEN_KEY: oauth_creds_json_str,
                    DB_CREDENTIALS_PRIMARY_ADMIN_KEY: credentials[
                        DB_CREDENTIALS_PRIMARY_ADMIN_KEY
                    ],
                    DB_CREDENTIALS_AUTHENTICATION_METHOD: authentication_method,
                }
    elif DB_CREDENTIALS_DICT_SERVICE_ACCOUNT_KEY in credentials:
        service_account_key_json_str = credentials[
            DB_CREDENTIALS_DICT_SERVICE_ACCOUNT_KEY
        ]
        service_account_key = json.loads(service_account_key_json_str)
        service_account_key["token_uri"] = GOOGLE_TOKEN_URI

        service_creds = ServiceAccountCredentials.from_service_account_info(
            service_account_key, scopes=GOOGLE_SCOPES[source]
        )

        if not service_creds.valid or not service_creds.expired:
            with _token_request():
                service_creds.refresh(Request())

        if not service_creds.valid:
            raise PermissionError(
                f"Unable to access {source} - service account credentials are invalid."
            )

    creds: ServiceAccountCredentials | OAuthCredentials | None = (
        oauth_creds or service_creds
    )
    if creds is None:
        raise PermissionError(
            f"Unable to access {source} - unknown credential structure."
        )

    return creds, new_creds_dict
