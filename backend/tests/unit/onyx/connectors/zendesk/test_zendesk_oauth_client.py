import json
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import CredentialExpiredError
from onyx.connectors.zendesk.source_operations import ZendeskSourceOperations

OAUTH_CREDENTIALS: dict[str, Any] = {
    "authentication_method": "oauth_client",
    "zendesk_subdomain": "https://acme.zendesk.com",
    "zendesk_client_id": "onyx_indexer",
    "zendesk_client_secret": "client_secret",
}
TOKEN_URL = "https://acme.zendesk.com/oauth/tokens"
ME_URL = "https://acme.zendesk.com/api/v2/users/me"

Handler = Callable[[requests.PreparedRequest], tuple[int, Any]]


class FakeZendesk:
    """Answers the requests a real session prepares, auth applied, without
    a network. Each handler returns (status, JSON body)."""

    def __init__(
        self,
        token: Handler,
        api: Handler,
        token_headers: dict[str, str] | None = None,
    ) -> None:
        self._token = token
        self._api = api
        self._token_headers = token_headers or {}
        self.token_requests: list[dict[str, list[str]]] = []
        self.api_authorizations: list[str | None] = []

    def send(self, request: requests.PreparedRequest) -> requests.Response:
        url = request.url or ""
        if url == TOKEN_URL:
            body = request.body
            text = body.decode() if isinstance(body, bytes) else str(body)
            self.token_requests.append(parse_qs(text))
            status, payload = self._token(request)
        else:
            self.api_authorizations.append(request.headers.get("Authorization"))
            status, payload = self._api(request)
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(payload).encode()
        if url == TOKEN_URL:
            response.headers.update(self._token_headers)
        response.request = request
        response.url = url
        return response


def _issue_tokens(expires_in: int = 1800) -> Handler:
    count = 0

    def token(_request: requests.PreparedRequest) -> tuple[int, Any]:
        nonlocal count
        count += 1
        return 200, {
            "access_token": f"token-{count}",
            "token_type": "bearer",
            "scope": "read",
            "expires_in": expires_in,
        }

    return token


def _me(_request: requests.PreparedRequest) -> tuple[int, Any]:
    return 200, {"user": {"id": 7, "role": "admin"}}


def _gateway(credentials: dict[str, Any]) -> ZendeskSourceOperations:
    return ZendeskSourceOperations(
        credentials_provider=OnyxStaticCredentialsProvider(
            None, DocumentSource.ZENDESK.value, credentials
        )
    )


def _run(
    fake: FakeZendesk, action: Callable[[], Any], sleep: MagicMock | None = None
) -> Any:
    with (
        patch.object(
            requests.Session,
            "send",
            lambda _session, request, **_kwargs: fake.send(request),
        ),
        patch("time.sleep", sleep or MagicMock()),
    ):
        return action()


def test_requests_carry_a_client_credentials_bearer_token() -> None:
    fake = FakeZendesk(token=_issue_tokens(), api=_me)
    gateway = _gateway(OAUTH_CREDENTIALS)

    _run(fake, gateway.get_me)
    _run(fake, gateway.get_me)

    assert fake.token_requests == [
        {
            "grant_type": ["client_credentials"],
            "client_id": ["onyx_indexer"],
            "client_secret": ["client_secret"],
            "scope": ["read"],
        }
    ]
    assert fake.api_authorizations == ["Bearer token-1", "Bearer token-1"]


def test_an_expiring_token_is_replaced_before_use() -> None:
    fake = FakeZendesk(token=_issue_tokens(expires_in=30), api=_me)
    gateway = _gateway(OAUTH_CREDENTIALS)

    _run(fake, gateway.get_me)
    _run(fake, gateway.get_me)

    assert fake.api_authorizations == ["Bearer token-1", "Bearer token-2"]


def test_a_refused_token_is_replaced_once() -> None:
    def api(request: requests.PreparedRequest) -> tuple[int, Any]:
        if request.headers.get("Authorization") == "Bearer token-1":
            return 401, {"error": "invalid_token"}
        return _me(request)

    fake = FakeZendesk(token=_issue_tokens(), api=api)

    assert _run(fake, _gateway(OAUTH_CREDENTIALS).get_me).id == 7
    assert fake.api_authorizations == ["Bearer token-1", "Bearer token-2"]


def test_a_401_with_a_new_token_is_a_credential_error() -> None:
    fake = FakeZendesk(
        token=_issue_tokens(), api=lambda _request: (401, {"error": "invalid_token"})
    )

    with pytest.raises(CredentialExpiredError):
        _run(fake, _gateway(OAUTH_CREDENTIALS).get_me)
    assert len(fake.api_authorizations) == 2


def test_a_refused_client_is_a_credential_error_and_not_retried() -> None:
    fake = FakeZendesk(
        token=lambda _request: (
            401,
            {
                "error": "invalid_client",
                "error_description": "Client authentication failed.",
            },
        ),
        api=_me,
    )

    with pytest.raises(CredentialExpiredError, match="Client authentication failed"):
        _run(fake, _gateway(OAUTH_CREDENTIALS).get_me)
    assert len(fake.token_requests) == 1
    assert fake.api_authorizations == []


def test_a_token_endpoint_outage_is_retried() -> None:
    answers: list[tuple[int, Any]] = [
        (503, {}),
        (200, {"access_token": "token-1", "expires_in": 1800}),
    ]
    fake = FakeZendesk(token=lambda _request: answers.pop(0), api=_me)

    assert _run(fake, _gateway(OAUTH_CREDENTIALS).get_me).id == 7
    assert len(fake.token_requests) == 2


def test_a_rate_limited_token_request_waits_as_zendesk_asks() -> None:
    answers: list[tuple[int, Any]] = [
        (429, {}),
        (200, {"access_token": "token-1", "expires_in": 1800}),
    ]
    fake = FakeZendesk(
        token=lambda _request: answers.pop(0),
        api=_me,
        token_headers={"Retry-After": "7"},
    )
    sleep = MagicMock()

    assert _run(fake, _gateway(OAUTH_CREDENTIALS).get_me, sleep).id == 7
    assert len(fake.token_requests) == 2
    sleep.assert_any_call(7)


def test_a_credential_without_a_method_uses_the_fields_it_holds() -> None:
    credentials = {
        key: value
        for key, value in OAUTH_CREDENTIALS.items()
        if key != "authentication_method"
    }
    fake = FakeZendesk(token=_issue_tokens(), api=_me)

    _run(fake, _gateway(credentials).get_me)

    assert fake.api_authorizations == ["Bearer token-1"]


def test_the_api_token_method_still_signs_in_with_basic_auth() -> None:
    credentials = {
        "authentication_method": "api_token",
        "zendesk_subdomain": "acme",
        "zendesk_email": "agent@acme.com",
        "zendesk_token": "api_token",
    }
    fake = FakeZendesk(token=_issue_tokens(), api=_me)

    _run(fake, _gateway(credentials).get_me)

    assert fake.token_requests == []
    authorization = fake.api_authorizations[0]
    assert authorization is not None and authorization.startswith("Basic ")
