from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.skills.marketplace import sync


def test_the_daily_check_queues_each_due_marketplace_that_is_not_syncing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    syncing, due, failing = uuid4(), uuid4(), uuid4()
    monkeypatch.setattr(
        sync, "get_session_with_current_tenant", lambda: nullcontext(MagicMock())
    )
    monkeypatch.setattr(
        sync,
        "list_marketplaces_due_for_sync",
        lambda synced_before, db_session: [syncing, due, failing],  # noqa: ARG005
    )
    monkeypatch.setattr(sync, "marketplace_syncing", lambda id_: id_ == syncing)
    cache = MagicMock()
    monkeypatch.setattr(sync, "get_cache_backend", lambda: cache)
    sent: list[tuple[Any, ...]] = []

    def send(marketplace_id: Any, tenant_id: str, *, full: bool) -> None:
        if marketplace_id == failing:
            raise RuntimeError("broker down")
        sent.append((marketplace_id, tenant_id, full))

    monkeypatch.setattr(sync, "_send_sync_task", send)

    assert sync.enqueue_due_marketplace_syncs("tenant_a") == 1
    # A full sync, so a remote plugin that tracks a branch is read again.
    assert sent == [(due, "tenant_a", True)]
