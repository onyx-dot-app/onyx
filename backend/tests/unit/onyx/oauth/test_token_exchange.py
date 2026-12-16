import base64
import io
import json
from unittest.mock import Mock

import pytest
import requests
import urllib3
from urllib3.response import HTTPResponse

from onyx.auth import oauth_token_manager
from onyx.db.enums import OAuthTokenEndpointAuthMethod
from onyx.oauth.protocol import OAuthFlowParams


def _response(status: int, body: bytes = b"") -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.raw = HTTPResponse(
        body=io.BytesIO(body), status=status, preload_content=False
    )
    return response


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"error": "invalid_grant"},
        {"access_token": ""},
        {"access_token": "token", "expires_in": True},
        {"access_token": "token", "expires_in": "3600"},
        {"access_token": "token", "expires_in": float("inf")},
        {"access_token": "token", "expires_in": -1},
        {"access_token": "token", "expires_in": 10**400},
    ],
)
def test_exchange_rejects_invalid_token_payload(
    monkeypatch: pytest.MonkeyPatch, payload: object
) -> None:
    monkeypatch.setattr(oauth_token_manager, "validate_oauth_endpoint_url", Mock())
    response = _response(200, json.dumps(payload).encode())
    monkeypatch.setattr(
        oauth_token_manager.requests.Session, "post", Mock(return_value=response)
    )
    with pytest.raises(ValueError, match="OAuth token response"):
        oauth_token_manager.exchange_oauth_code_for_token(
            OAuthFlowParams(
                authorization_url="https://provider.example/auth",
                token_url="https://provider.example/token",
                client_id="client",
            ),
            "code",
            "https://onyx.example/callback",
        )


def test_exchange_uses_bounded_network_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oauth_token_manager, "validate_oauth_endpoint_url", Mock())
    response = _response(200, b'{"access_token": "token"}')
    post = Mock(return_value=response)
    monkeypatch.setattr(oauth_token_manager.requests.Session, "post", post)
    oauth_token_manager.exchange_oauth_code_for_token(
        OAuthFlowParams(
            authorization_url="https://provider.example/auth",
            token_url="https://provider.example/token",
            client_id="client",
        ),
        "code",
        "https://onyx.example/callback",
    )
    assert post.call_args.kwargs["timeout"] == 30


@pytest.mark.parametrize(
    ("configured", "basic"),
    [(None, False), (OAuthTokenEndpointAuthMethod.CLIENT_SECRET_BASIC, True)],
    ids=["automatic", "http_basic"],
)
def test_exchange_follows_the_client_authentication_setting(
    monkeypatch: pytest.MonkeyPatch,
    configured: OAuthTokenEndpointAuthMethod | None,
    basic: bool,
) -> None:
    monkeypatch.setattr(oauth_token_manager, "validate_oauth_endpoint_url", Mock())
    post = Mock(return_value=_response(200, b'{"access_token": "token"}'))
    monkeypatch.setattr(oauth_token_manager.requests.Session, "post", post)

    oauth_token_manager.exchange_oauth_code_for_token(
        OAuthFlowParams(
            authorization_url="https://provider.example/auth",
            token_url="https://provider.example/token",
            client_id="client",
            client_secret="secret",
            token_endpoint_auth_method=configured,
        ),
        "code",
        "https://onyx.example/callback",
    )

    data = post.call_args.kwargs["data"]
    headers = post.call_args.kwargs["headers"]
    assert data["client_id"] == "client"
    if basic:
        assert headers["Authorization"] == (
            "Basic " + base64.b64encode(b"client:secret").decode()
        )
        assert "client_secret" not in data
    else:
        assert "Authorization" not in headers
        assert data["client_secret"] == "secret"


def test_exchange_rejects_token_endpoint_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(oauth_token_manager, "validate_oauth_endpoint_url", Mock())
    response = _response(307)
    post = Mock(return_value=response)
    monkeypatch.setattr(oauth_token_manager.requests.Session, "post", post)
    with pytest.raises(ValueError, match="must not redirect"):
        oauth_token_manager.exchange_oauth_code_for_token(
            OAuthFlowParams(
                authorization_url="https://provider.example/auth",
                token_url="https://provider.example/token",
                client_id="client",
            ),
            "code",
            "https://onyx.example/callback",
        )
    assert post.call_args.kwargs["allow_redirects"] is False
    assert post.call_args.kwargs["stream"] is True


def test_exchange_stops_reading_a_token_answer_over_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A member can set the token URL, so Onyx does not read a large answer."""
    monkeypatch.setattr(oauth_token_manager, "validate_oauth_endpoint_url", Mock())
    read = 0

    class _Counted(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            nonlocal read
            data = super().read(size)
            read += len(data)
            return data

        def read1(self, size: int | None = -1) -> bytes:
            nonlocal read
            data = super().read1(size)
            read += len(data)
            return data

    body = _Counted(b"x" * 4 * oauth_token_manager.MAX_TOKEN_RESPONSE_BYTES)
    response = _response(200)
    response.raw = HTTPResponse(body=body, status=200, preload_content=False)
    monkeypatch.setattr(
        oauth_token_manager.requests.Session, "post", Mock(return_value=response)
    )
    with pytest.raises(requests.RequestException):
        oauth_token_manager.exchange_oauth_code_for_token(
            OAuthFlowParams(
                authorization_url="https://provider.example/auth",
                token_url="https://provider.example/token",
                client_id="client",
            ),
            "code",
            "https://onyx.example/callback",
        )
    assert read <= 2 * oauth_token_manager.MAX_TOKEN_RESPONSE_BYTES


def test_exchange_turns_a_dropped_token_answer_into_a_failed_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A token server that closes the connection mid-answer fails the request
    like any other network error, so the sign-in shows its normal message."""
    monkeypatch.setattr(oauth_token_manager, "validate_oauth_endpoint_url", Mock())

    class _Dropped(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:  # noqa: ARG002
            raise urllib3.exceptions.ProtocolError("connection broken")

        read1 = read

    response = _response(200)
    response.raw = HTTPResponse(body=_Dropped(), status=200, preload_content=False)
    monkeypatch.setattr(
        oauth_token_manager.requests.Session, "post", Mock(return_value=response)
    )
    with pytest.raises(requests.RequestException):
        oauth_token_manager.exchange_oauth_code_for_token(
            OAuthFlowParams(
                authorization_url="https://provider.example/auth",
                token_url="https://provider.example/token",
                client_id="client",
            ),
            "code",
            "https://onyx.example/callback",
        )
