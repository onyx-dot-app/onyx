"""A site that "Approve once" allowed in the sandbox browser stops being
allowed when its time ends, on both cache backends."""

import time
from collections.abc import Iterator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from pydantic import JsonValue

from onyx.cache.interface import CacheBackend
from onyx.server.features.sandbox.harness_base import HarnessSandbox
from onyx.server.features.sandbox.models import HarnessSandboxRef
from onyx.tools.tool_implementations.sandbox import browser_sites
from onyx.tools.tool_implementations.sandbox.browser_tools import SandboxBrowser
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn

_TOOLS = "onyx.tools.tool_implementations.sandbox.browser_tools"


@pytest.fixture(autouse=True)
def _use_cache(cache: CacheBackend) -> Iterator[None]:
    with (
        patch(f"{_TOOLS}.get_cache_backend", return_value=cache),
        patch.object(browser_sites, "session_origins", side_effect=lambda *_: set()),
        patch.object(browser_sites, "ONCE_SECONDS", 1),
    ):
        yield


def _browser() -> SandboxBrowser:
    ref = HarnessSandboxRef(tenant_id="public", sandbox_id=uuid4(), session_id=uuid4())
    sandbox = MagicMock(spec=HarnessSandbox)
    sandbox.browser_call.return_value = {"checksSites": True}
    sandbox.browser_running.return_value = False
    turn = MagicMock(spec=SandboxTurn)
    turn.tenant_id = "public"
    turn.chat_session_id = ref.session_id
    turn.start_call.return_value = ref
    turn.sandbox = sandbox
    return SandboxBrowser(turn, response_id=1)


def test_a_site_approved_once_expires() -> None:
    browser = _browser()
    params: dict[str, JsonValue] = {"url": "https://mail.example/"}
    # The user approves the call's card once.
    assert browser.site_approval("open", params, call_id="call") is not None
    browser.call("open", params, timeout_seconds=5, call_id="call")
    assert browser.site_approval("open", params, call_id="call") is None

    time.sleep(1.5)  # test-flakes: allow the backend TTL must pass in real time
    assert browser.site_approval("open", params, call_id="call") is not None
