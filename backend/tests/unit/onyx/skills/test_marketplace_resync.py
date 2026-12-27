from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.skills.marketplace import sync


@pytest.mark.parametrize("hours", [1, 24, 168])
def test_due_check_uses_configured_interval_and_skips_active_syncs(
    monkeypatch: pytest.MonkeyPatch, hours: int
) -> None:
    syncing, due, failing = uuid4(), uuid4(), uuid4()
    configured_interval = timedelta(hours=hours)
    monkeypatch.setenv("MARKETPLACE_RESYNC_INTERVAL_HOURS", str(hours))
    monkeypatch.setattr(
        sync, "MARKETPLACE_RESYNC_INTERVAL", sync._load_marketplace_resync_interval()
    )
    monkeypatch.setattr(
        sync, "get_session_with_current_tenant", lambda: nullcontext(MagicMock())
    )
    list_due = MagicMock(return_value=[syncing, due, failing])
    monkeypatch.setattr(sync, "list_marketplaces_due_for_sync", list_due)
    monkeypatch.setattr(sync, "marketplace_syncing", lambda id_: id_ == syncing)
    cache = MagicMock()
    monkeypatch.setattr(sync, "get_cache_backend", lambda: cache)
    sent: list[tuple[Any, ...]] = []

    def send(marketplace_id: Any, tenant_id: str, *, full: bool) -> None:
        if marketplace_id == failing:
            raise RuntimeError("broker down")
        sent.append((marketplace_id, tenant_id, full))

    monkeypatch.setattr(sync, "_send_sync_task", send)

    before = datetime.now(timezone.utc)
    assert sync.enqueue_due_marketplace_syncs("tenant_a") == 1
    after = datetime.now(timezone.utc)
    list_due.assert_called_once()
    cutoff = list_due.call_args.args[0]
    assert before - configured_interval <= cutoff <= after - configured_interval
    # A full sync, so a remote plugin that tracks a branch is read again.
    assert sent == [(due, "tenant_a", True)]


def test_marketplace_resync_interval_defaults_to_24_hours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MARKETPLACE_RESYNC_INTERVAL_HOURS", raising=False)
    assert sync._load_marketplace_resync_interval() == timedelta(hours=24)


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "weekly", "", "1000000000000"])
def test_invalid_interval_disables_scheduled_syncs(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("MARKETPLACE_RESYNC_INTERVAL_HOURS", value)
    interval = sync._load_marketplace_resync_interval()
    assert interval is None
    monkeypatch.setattr(sync, "MARKETPLACE_RESYNC_INTERVAL", interval)
    get_session = MagicMock()
    monkeypatch.setattr(sync, "get_session_with_current_tenant", get_session)

    assert sync.enqueue_due_marketplace_syncs("tenant_a") == 0
    get_session.assert_not_called()
