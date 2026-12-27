from contextlib import contextmanager
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.db.models import User
from onyx.server.query_and_chat import chrome_browser


def test_get_chrome_browser_state_hides_chrome_for_scheduled_run_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = cast(User, SimpleNamespace(id=uuid4(), is_anonymous=False))
    chat_id = uuid4()
    fake_chat = SimpleNamespace(
        deleted=False,
        incognito_record_mode=None,
        use_chrome=True,
    )

    @contextmanager
    def _fake_session():
        yield MagicMock()

    monkeypatch.setattr(chrome_browser, "load_browser_enabled", lambda **_: True)
    monkeypatch.setattr(
        chrome_browser, "get_session_with_current_tenant", _fake_session
    )
    monkeypatch.setattr(chrome_browser, "get_owned_chat_session", lambda *_: fake_chat)
    monkeypatch.setattr(
        chrome_browser,
        "get_run_of_chat_session",
        lambda *_: SimpleNamespace(id=uuid4()),
    )
    monkeypatch.setattr(chrome_browser, "get_current_tenant_id", lambda: "public")
    monkeypatch.setattr(chrome_browser.relay, "connected_installations", lambda *_: [])
    load_grant = MagicMock()
    monkeypatch.setattr(chrome_browser.relay, "load_grant", load_grant)

    state = chrome_browser.get_chrome_browser_state(chat_id, user=user)

    assert state.use_chrome is False
    assert state.grant is None
    load_grant.assert_not_called()
