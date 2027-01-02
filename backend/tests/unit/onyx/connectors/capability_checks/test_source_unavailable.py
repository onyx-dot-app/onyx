"""``is_source_unavailable``: an error that says only that the source gave no
usable answer, against a refusal of the credential or the settings."""

import socket
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests
from aiohttp import ClientConnectionError
from discord.errors import (
    DiscordServerError,
    Forbidden,
    HTTPException,
    LoginFailure,
)
from dropbox.exceptions import AuthError, InternalServerError, RateLimitError

from onyx.connectors.bookstack.connector import BookstackConnector
from onyx.connectors.capability_checks.generic_row import is_source_unavailable
from onyx.connectors.discord.connector import DiscordConnector
from onyx.connectors.dropbox.connector import DropboxConnector
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
    InsufficientPermissionsError,
    RateLimitedValidationError,
    SourceApiError,
    UnexpectedValidationError,
    UnreachableValidationError,
)
from onyx.connectors.hubspot.source_operations import HubSpotConnectionError
from onyx.connectors.interfaces import BaseConnector
from onyx.connectors.outline.connector import OutlineConnector
from onyx.connectors.web.connector import WebConnector
from onyx.utils.url import HostnameResolutionError, SSRFException


def _http_error(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status} error", response=response)


def _raised(call: Callable[[], object]) -> Exception:
    with pytest.raises(Exception) as caught:
        call()
    return caught.value


def _raised_while_handling(error: Exception, handled: Exception) -> Exception:
    """``error`` with ``handled`` as its implicit context, not as its cause."""

    def call() -> None:
        try:
            raise handled
        except Exception:
            raise error

    return _raised(call)


@pytest.mark.parametrize(
    "error",
    [
        requests.ConnectionError("refused"),
        requests.Timeout("slow"),
        socket.gaierror(-3, "Temporary failure in name resolution"),
        ConnectionResetError("reset"),
        # No cause: the resolver gave no address.
        HostnameResolutionError("no address"),
        TimeoutError("slow"),
        HubSpotConnectionError("portal info", timed_out=False, detail="refused"),
        *(_http_error(status) for status in (429, 502, 503, 504)),
        SourceApiError("down", status_code=503),
    ],
)
@pytest.mark.parametrize(
    "wrap",
    [
        lambda error: error,
        lambda error: _raised_while_handling(ConnectorValidationError("bad"), error),
        lambda error: _raised_while_handling(Exception("unexpected"), error),
    ],
)
def test_no_usable_answer(
    wrap: Callable[[Exception], Exception], error: Exception
) -> None:
    assert is_source_unavailable(wrap(error))


@pytest.mark.parametrize(
    "error",
    [
        ConnectorValidationError("No spaces found"),
        CredentialInvalidError(),
        RuntimeError("bad config"),
        *(_http_error(status) for status in (400, 401, 403, 404, 500)),
        SourceApiError("gone", status_code=404),
        # The security settings refuse the address on each run.
        _raised_while_handling(requests.ConnectionError("x"), SSRFException("private")),
    ],
)
def test_a_refusal_or_a_wrong_setting(error: Exception) -> None:
    assert not is_source_unavailable(error)


@pytest.mark.parametrize(
    "refusal",
    [
        CredentialInvalidError(),
        CredentialExpiredError(),
        InsufficientPermissionsError(),
        _http_error(401),
        SourceApiError("no scope", status_code=403),
    ],
)
def test_the_outermost_error_that_tells_decides(refusal: Exception) -> None:
    lost = requests.ConnectionError("refused")
    assert not is_source_unavailable(_raised_while_handling(refusal, lost))


def test_a_lost_connection_while_a_refusal_is_handled() -> None:
    """A 401 starts a token refresh, and the refresh cannot connect."""
    lost = requests.ConnectionError("refused")
    assert is_source_unavailable(_raised_while_handling(lost, _http_error(401)))


def test_a_suppressed_context_does_not_count() -> None:
    def call() -> None:
        try:
            raise requests.ConnectionError("refused")
        except requests.ConnectionError:
            raise ConnectorValidationError("bad setting") from None

    assert not is_source_unavailable(_raised(call))


def test_a_name_that_does_not_resolve() -> None:
    def call() -> None:
        try:
            raise socket.gaierror(-3, "Temporary failure in name resolution")
        except socket.gaierror as e:
            raise HostnameResolutionError("no address") from e

    assert is_source_unavailable(_raised(call))


def _bookstack() -> BaseConnector:
    connector = BookstackConnector()
    connector.load_credentials(
        {
            "bookstack_base_url": "https://books.example.com",
            "bookstack_api_token_id": "id",
            "bookstack_api_token_secret": "secret",
        }
    )
    return connector


def _outline() -> BaseConnector:
    connector = OutlineConnector()
    connector.load_credentials(
        {
            "outline_base_url": "https://outline.example.com",
            "outline_api_token": "token",
        }
    )
    return connector


@pytest.mark.parametrize("make", [_bookstack, _outline])
@pytest.mark.parametrize(
    ("answer", "unavailable"),
    [
        (requests.ConnectionError("refused"), True),
        (requests.Timeout("slow"), True),
        (503, True),
        (401, False),
        (403, False),
        (404, False),
    ],
)
def test_wiki_validation(
    make: Callable[[], BaseConnector], answer: Exception | int, unavailable: bool
) -> None:
    """An HTTP refusal from these clients is not a lost connection."""
    outcome: Exception | requests.Response
    if isinstance(answer, int):
        outcome = requests.Response()
        outcome.status_code = answer
        outcome._content = b"{}"
    else:
        outcome = answer
    connector = make()
    with patch.object(requests.Session, "request", side_effect=[outcome]):
        error = _raised(connector.validate_connector_settings)

    assert is_source_unavailable(error) is unavailable


def test_web_validation_without_dns() -> None:
    connector = WebConnector("https://docs.example.com", web_connector_type="single")
    with patch(
        "onyx.connectors.web.connector.protected_url_check",
        side_effect=ConnectionError("DNS resolution failed"),
    ):
        error = _raised(connector.validate_connector_settings)

    assert isinstance(error, ConnectorValidationError)
    assert is_source_unavailable(error)


def _discord_http_error(error_class: type[HTTPException], status: int) -> HTTPException:
    return error_class(MagicMock(status=status, reason="x"), "x")


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (ClientConnectionError("refused"), UnreachableValidationError),
        # discord.py raises the base class for a 429 that lasts.
        (_discord_http_error(HTTPException, 429), RateLimitedValidationError),
        (_discord_http_error(DiscordServerError, 503), UnexpectedValidationError),
        (_discord_http_error(Forbidden, 403), Forbidden),
        (LoginFailure("Improper token"), CredentialInvalidError),
    ],
)
def test_discord_validation(answer: Exception, expected: type[Exception]) -> None:
    connector = DiscordConnector()
    connector.load_credentials({"discord_bot_token": "token"})
    with patch("onyx.connectors.discord.connector.Client") as client:
        client.return_value.login = AsyncMock(side_effect=answer)
        client.return_value.close = AsyncMock()
        error = _raised(connector.validate_connector_settings)

    assert type(error) is expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (InternalServerError("id", 503, "down"), UnexpectedValidationError),
        (RateLimitError("id"), UnexpectedValidationError),
        (AuthError("id", "invalid_access_token"), CredentialInvalidError),
    ],
)
def test_dropbox_validation(answer: Exception, expected: type[Exception]) -> None:
    connector = DropboxConnector()
    connector.dropbox_client = MagicMock()
    connector.dropbox_client.files_list_folder.side_effect = answer

    assert type(_raised(connector.validate_connector_settings)) is expected
