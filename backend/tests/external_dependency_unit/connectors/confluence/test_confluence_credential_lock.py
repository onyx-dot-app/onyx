"""The lock of a credential covers its token renewal, not the Confluence calls.
Each ``_OnyxConfluence`` here stands for the client of another worker process."""

import threading
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from atlassian import Confluence
from sqlalchemy.orm import Session

from onyx.cache.factory import get_cache_backend
from onyx.configs.constants import DocumentSource
from onyx.connectors.confluence import source_operations
from onyx.connectors.confluence.source_operations import _OnyxConfluence
from onyx.connectors.credentials_provider import (
    OnyxDBCredentialsProvider,
    build_db_credentials_provider,
)
from onyx.db.credentials import backend_update_credential_json
from onyx.db.models import ConnectorCredentialPair
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.indexing_helpers import (
    cleanup_cc_pair,
    make_cc_pair,
)

pytestmark = pytest.mark.usefixtures("tenant_context")

_WAIT_SECONDS = 5
_LIFETIME_SECONDS = 3600


@pytest.fixture
def credential_id(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Generator[int, None, None]:
    # A caller that waits for the lock must fail the test, not hang it.
    monkeypatch.setattr(OnyxDBCredentialsProvider, "LOCK_WAIT_SECONDS", 1)
    cc_pair = make_cc_pair(db_session, source=DocumentSource.CONFLUENCE)
    credential_id = cc_pair.credential_id
    yield credential_id
    cache = get_cache_backend()
    cache.delete(_client(credential_id).credential_key)
    cache.delete(f"da_lock:credential_{credential_id}")
    cleanup_cc_pair(db_session, cc_pair)


def _store(
    db_session: Session, credential_id: int, credential_json: dict[str, Any]
) -> None:
    cc_pair = (
        db_session.query(ConnectorCredentialPair)
        .filter_by(credential_id=credential_id)
        .one()
    )
    backend_update_credential_json(
        cc_pair.credential, DocumentSource.CONFLUENCE, credential_json, db_session
    )


def _store_api_token(db_session: Session, credential_id: int) -> None:
    _store(
        db_session,
        credential_id,
        {"confluence_username": "user", "confluence_access_token": "token"},
    )


def _oauth_credential(access_token: str, *, age_seconds: int) -> dict[str, Any]:
    created_at = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    return {
        "confluence_access_token": access_token,
        "confluence_refresh_token": f"refresh-{access_token}",
        "created_at": created_at.isoformat(),
        "expires_in": _LIFETIME_SECONDS,
        "cloud_id": "cloud",
    }


@pytest.fixture
def renewal(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Atlassian's token endpoint."""

    def renew(*_: str) -> dict[str, Any]:
        return _oauth_credential("renewed", age_seconds=0)

    endpoint = MagicMock(side_effect=renew)
    monkeypatch.setattr(source_operations, "confluence_refresh_tokens", endpoint)
    monkeypatch.setattr(source_operations, "OAUTH_CONFLUENCE_CLOUD_CLIENT_ID", "id")
    monkeypatch.setattr(
        source_operations, "OAUTH_CONFLUENCE_CLOUD_CLIENT_SECRET", "secret"
    )
    return endpoint


def _client(credential_id: int) -> _OnyxConfluence:
    return _OnyxConfluence(
        is_cloud=True,
        url="https://acme.atlassian.net/wiki",
        credentials_provider=build_db_credentials_provider(
            DocumentSource.CONFLUENCE, credential_id
        ),
    )


def _connected_client(credential_id: int) -> _OnyxConfluence:
    client = _client(credential_id)
    client._initialize_connection()
    return client


def _sent_token(confluence: Confluence) -> str:
    request = confluence.session.prepare_request(
        requests.Request("GET", confluence.url)
    )
    return request.headers["Authorization"].removeprefix("Bearer ")


@pytest.mark.parametrize("oauth", [False, True])
def test_two_clients_call_at_the_same_time(
    db_session: Session, credential_id: int, renewal: MagicMock, oauth: bool
) -> None:
    if oauth:
        _store(db_session, credential_id, _oauth_credential("first", age_seconds=0))
    else:
        _store_api_token(db_session, credential_id)
    clients = [_connected_client(credential_id) for _ in range(2)]
    # Each call ends only when the other one runs too.
    both_in_flight = threading.Barrier(2, timeout=_WAIT_SECONDS)

    run_functions_tuples_in_parallel(
        [
            (client._call_with_retries, (lambda _: both_in_flight.wait(),))
            for client in clients
        ]
    )

    renewal.assert_not_called()


@pytest.mark.parametrize("oauth", [False, True])
def test_lock_of_a_killed_run_does_not_stop_the_next_run(
    db_session: Session, credential_id: int, renewal: MagicMock, oauth: bool
) -> None:
    if oauth:
        _store(db_session, credential_id, _oauth_credential("first", age_seconds=0))
    else:
        _store_api_token(db_session, credential_id)
    # A killed process never releases its lock.
    build_db_credentials_provider(DocumentSource.CONFLUENCE, credential_id).__enter__()

    client = _connected_client(credential_id)

    assert client._call_with_retries(lambda _: "answer") == "answer"
    renewal.assert_not_called()


def test_killed_renewal_frees_the_lock_while_the_spent_token_still_works(
    credential_id: int,
) -> None:
    provider = OnyxDBCredentialsProvider(
        get_current_tenant_id(), DocumentSource.CONFLUENCE, credential_id
    )
    with provider:
        remaining = get_cache_backend().ttl(provider.lock_key)

    # Atlassian accepts a spent refresh token for 10 minutes.
    assert 0 < remaining < 600


def test_client_uses_the_token_that_another_client_renewed(
    db_session: Session, credential_id: int, renewal: MagicMock
) -> None:
    _store(db_session, credential_id, _oauth_credential("first", age_seconds=0))
    waiting, renewing = (_connected_client(credential_id) for _ in range(2))
    assert waiting._call_with_retries(_sent_token) == "first"

    _store(
        db_session,
        credential_id,
        _oauth_credential("first", age_seconds=_LIFETIME_SECONDS - 60),
    )

    assert renewing._call_with_retries(_sent_token) == "renewed"
    assert waiting._call_with_retries(_sent_token) == "renewed"
    renewal.assert_called_once()


def test_clients_that_renew_at_the_same_time_spend_the_refresh_token_once(
    db_session: Session,
    credential_id: int,
    renewal: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(OnyxDBCredentialsProvider, "LOCK_WAIT_SECONDS", _WAIT_SECONDS)
    _store(db_session, credential_id, _oauth_credential("first", age_seconds=0))
    clients = [_connected_client(credential_id) for _ in range(4)]
    _store(
        db_session,
        credential_id,
        _oauth_credential("first", age_seconds=_LIFETIME_SECONDS - 60),
    )

    # Every client finds the renewal due before the first one takes the lock.
    all_due = threading.Barrier(len(clients), timeout=_WAIT_SECONDS)
    take_lock = OnyxDBCredentialsProvider.__enter__

    def take_lock_together(
        provider: OnyxDBCredentialsProvider,
    ) -> OnyxDBCredentialsProvider:
        all_due.wait()
        return take_lock(provider)

    monkeypatch.setattr(OnyxDBCredentialsProvider, "__enter__", take_lock_together)

    tokens = run_functions_tuples_in_parallel(
        [(client._call_with_retries, (_sent_token,)) for client in clients]
    )

    assert tokens == ["renewed"] * 4
    renewal.assert_called_once()
