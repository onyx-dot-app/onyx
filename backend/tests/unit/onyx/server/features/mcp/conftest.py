from typing import Any

import pytest

from onyx.server.features.mcp import client


@pytest.fixture(autouse=True)
def known_legacy_servers(monkeypatch: pytest.MonkeyPatch) -> set[Any]:
    """The client keeps the legacy servers it met for the whole process.
    Each test starts with none, so a server URL that tests share does not
    change the requests that a later test expects."""
    known: set[Any] = set()
    monkeypatch.setattr(client, "_LEGACY_SERVERS", known, raising=False)
    monkeypatch.setattr(client, "_DISCOVERED_SERVERS", {}, raising=False)
    return known
