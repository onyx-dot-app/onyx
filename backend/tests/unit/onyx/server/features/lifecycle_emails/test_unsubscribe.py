"""Unsubscribe links: signed, so they name exactly one person, and served by a
public endpoint whose GET only shows a page and whose POST opts out."""

from collections.abc import Callable, Iterator
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.server.auth_check import check_router_auth
from onyx.server.features.lifecycle_emails import api, unsubscribe
from onyx.server.features.lifecycle_emails.sent_record import load_sent_record
from onyx.server.features.lifecycle_emails.unsubscribe import (
    make_token,
    read_token,
    unsubscribe_url,
)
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
    assert url.startswith("https://app.example.com/api/email/unsubscribe/")
    assert read_token(url.rsplit("/", 1)[1]) == ("tenant_a", USER_ID)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    cache = FakeCache()
    monkeypatch.setattr(unsubscribe, "get_shared_cache_backend", lambda: cache)
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(api.router)
    yield TestClient(app)


def _path() -> str:
    return f"/email/unsubscribe/{make_token('public', USER_ID)}"


@pytest.mark.usefixtures("kv")
def test_get_shows_a_button_and_changes_nothing(client: TestClient) -> None:
    response = client.get(_path())

    assert response.status_code == 200
    assert '<form method="post">' in response.text
    assert load_sent_record(USER_ID).opted_out_at is None


@pytest.mark.usefixtures("kv")
def test_a_one_click_post_opts_out_with_plain_text(client: TestClient) -> None:
    response = client.post(
        _path(), data={"List-Unsubscribe": "One-Click"}, follow_redirects=False
    )

    assert response.status_code == 200
    assert response.text == "unsubscribed"
    assert load_sent_record(USER_ID).opted_out_at is not None


@pytest.mark.usefixtures("kv")
def test_the_button_post_opts_out_with_a_page(client: TestClient) -> None:
    response = client.post(_path(), headers={"Accept": "text/html"})

    assert "You&#39;re unsubscribed" in response.text
    assert load_sent_record(USER_ID).opted_out_at is not None


@pytest.mark.usefixtures("kv")
def test_a_forged_token_is_not_found(client: TestClient) -> None:
    path = f"/email/unsubscribe/{_forged()}"

    assert client.get(path).status_code == 404
    assert client.post(path).status_code == 404
    assert load_sent_record(USER_ID).opted_out_at is None


def test_one_address_is_limited_to_60_an_hour(client: TestClient) -> None:
    path = f"/email/unsubscribe/{_forged()}"
    for _ in range(60):
        assert client.get(path).status_code == 404

    assert client.get(path).status_code == 429


def test_the_routes_are_declared_public() -> None:
    app = FastAPI()
    app.include_router(api.router)

    check_router_auth(app)
