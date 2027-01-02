"""Unsubscribe links: signed, so they name exactly one person, and served by a
public endpoint whose GET only shows a page and whose POST opts out."""

import logging
from collections.abc import Callable, Iterator
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.server.auth_check import check_router_auth
from onyx.server.features.lifecycle_emails import api, unsubscribe
from onyx.server.features.lifecycle_emails.sent_record import load_opt_out
from onyx.server.features.lifecycle_emails.unsubscribe import (
    UNSUBSCRIBE_PATH,
    make_token,
    read_token,
    unsubscribe_url,
)
from onyx.utils.logger import UvicornQueryStringRedactionFilter
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR
from tests.unit.fakes import FakeCache

USER_ID = uuid4()


@pytest.fixture(autouse=True)
def secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unsubscribe, "USER_AUTH_SECRET", "test-secret-" + "x" * 32)


def _forged() -> str:
    """A token signed with another secret."""
    original = unsubscribe.USER_AUTH_SECRET
    unsubscribe.USER_AUTH_SECRET = "other-secret-" + "y" * 32
    try:
        return make_token("public", USER_ID)
    finally:
        unsubscribe.USER_AUTH_SECRET = original


@pytest.mark.parametrize(
    "change",
    [
        lambda token: token[:-2] + ("AA" if token[-2:] != "AA" else "BB"),
        lambda token: token.rsplit(".", 1)[0],
        lambda _token: _forged(),
    ],
    ids=["signature", "no-signature", "other-secret"],
)
def test_a_changed_or_forged_token_is_refused(change: Callable[[str], str]) -> None:
    assert read_token(change(make_token("public", USER_ID))) is None


def test_without_a_secret_there_is_no_link_and_no_token_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = make_token("public", USER_ID)
    monkeypatch.setattr(unsubscribe, "USER_AUTH_SECRET", "")

    assert unsubscribe_url(USER_ID) is None
    assert read_token(token) is None


def test_the_link_names_the_workspace_and_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(unsubscribe, "WEB_DOMAIN", "https://app.example.com")
    tenant = CURRENT_TENANT_ID_CONTEXTVAR.set("tenant_a")
    try:
        url = unsubscribe_url(USER_ID)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(tenant)

    assert url is not None
    parts = urlsplit(url)
    assert url.startswith("https://app.example.com/api/email/unsubscribe?")
    [token] = parse_qs(parts.query)["token"]
    assert read_token(token) == ("tenant_a", USER_ID)


def test_the_access_log_leaves_out_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unsubscribe, "WEB_DOMAIN", "https://app.example.com")
    url = unsubscribe_url(USER_ID)
    assert url is not None
    parts = urlsplit(url)
    [token] = parse_qs(parts.query)["token"]
    # The API server sees the path without the web server's /api prefix.
    target = f"{parts.path.removeprefix('/api')}?{parts.query}"
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("203.0.113.9:5000", "POST", target, "1.1", 200),
        None,
    )

    UvicornQueryStringRedactionFilter().filter(record)

    assert token not in record.getMessage()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    cache = FakeCache()
    monkeypatch.setattr(unsubscribe, "get_shared_cache_backend", lambda: cache)
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(api.router)
    yield TestClient(app)


def _path(token: str | None = None) -> str:
    return f"{UNSUBSCRIBE_PATH}?token={token or make_token('public', USER_ID)}"


@pytest.mark.usefixtures("kv")
def test_get_shows_a_button_and_changes_nothing(client: TestClient) -> None:
    response = client.get(_path())

    assert response.status_code == 200
    assert '<form method="post">' in response.text
    assert load_opt_out(USER_ID) is None


@pytest.mark.usefixtures("kv")
def test_a_one_click_post_opts_out_with_plain_text(client: TestClient) -> None:
    response = client.post(
        _path(), data={"List-Unsubscribe": "One-Click"}, follow_redirects=False
    )

    assert response.status_code == 200
    assert response.text == "unsubscribed"
    assert load_opt_out(USER_ID) is not None


@pytest.mark.usefixtures("kv")
def test_the_button_post_opts_out_with_a_page(client: TestClient) -> None:
    response = client.post(_path(), headers={"Accept": "text/html"})

    assert "You&#39;re unsubscribed" in response.text
    assert load_opt_out(USER_ID) is not None


@pytest.mark.usefixtures("kv")
def test_a_forged_token_is_not_found(client: TestClient) -> None:
    path = _path(_forged())

    assert client.get(path).status_code == 404
    assert client.post(path).status_code == 404
    assert load_opt_out(USER_ID) is None


def test_one_address_is_limited_to_60_an_hour(client: TestClient) -> None:
    path = _path(_forged())
    for _ in range(60):
        assert client.get(path).status_code == 404

    assert client.get(path).status_code == 429


def test_the_routes_are_declared_public() -> None:
    app = FastAPI()
    app.include_router(api.router)

    check_router_auth(app)
