"""The permission sync helper of the integration tests must start a sync that
reads the source after the call, also when an earlier sync still runs."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import httpx2
import pytest

from onyx.db.enums import AccessType
from tests.integration.common_utils.managers import cc_pair as cc_pair_module
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.test_models import DATestCCPair, DATestUser

_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
_SYNC_SECONDS = 5.0


class _Server:
    """One sync of a kind runs at a time. A doc sync stamps its start time when
    it ends, as the API does."""

    def __init__(self) -> None:
        self.clock = 0.0
        self.running: dict[str, float] = {}
        self.stamps: dict[str, datetime] = {}
        # The source changes at this time. A doc sync reads it when it ends, and
        # stamps the doc only when its access changed.
        self.source_changed_at: float | None = None
        self.doc_modified_at: datetime | None = None

    def sleep(self, seconds: float) -> None:
        self.clock += seconds

    def now(self) -> datetime:
        return _START + timedelta(seconds=self.clock)

    def _settle(self, kind: str) -> None:
        started = self.running.get(kind)
        if started is not None and self.clock - started >= _SYNC_SECONDS:
            del self.running[kind]
            self.stamps[kind] = _START + timedelta(seconds=started)
            ended = started + _SYNC_SECONDS
            if (
                kind == "sync-permissions"
                and self.source_changed_at is not None
                and self.source_changed_at <= ended
                and self.doc_modified_at is None
            ):
                self.doc_modified_at = _START + timedelta(seconds=ended)

    def post(self, url: str, **_: Any) -> httpx2.Response:
        kind = url.rsplit("/", 1)[-1]
        self._settle(kind)
        if kind in self.running:
            return self._response("POST", url, 409, {"detail": "in progress"})
        self.running[kind] = self.clock
        return self._response("POST", url, 200, {})

    def get(self, url: str, **_: Any) -> httpx2.Response:
        kind = url.rsplit("/", 1)[-1]
        self._settle(kind)
        if kind == "get-docs-sync-status":
            stamped = self.doc_modified_at and self.doc_modified_at.isoformat()
            doc = {"doc_id": "doc", "last_synced": stamped, "last_modified": stamped}
            return self._response("GET", url, 200, [doc])
        stamp = self.stamps.get(kind)
        return self._response("GET", url, 200, stamp.isoformat() if stamp else None)

    @staticmethod
    def _response(method: str, url: str, status: int, body: Any) -> httpx2.Response:
        return httpx2.Response(
            status, content=json.dumps(body), request=httpx2.Request(method, url)
        )


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _Server:
    server = _Server()
    monkeypatch.setattr(cc_pair_module, "client", server)
    monkeypatch.setattr(cc_pair_module, "DocumentIndexClient", MagicMock())
    monkeypatch.setattr(
        cc_pair_module,
        "time",
        SimpleNamespace(monotonic=lambda: server.clock, sleep=server.sleep),
    )
    return server


def _cc_pair() -> DATestCCPair:
    return DATestCCPair(
        id=1,
        name="pair",
        connector_id=1,
        credential_id=1,
        access_type=AccessType.SYNC,
        groups=[],
    )


def test_a_sync_starts_after_one_that_was_already_running(server: _Server) -> None:
    user = DATestUser.model_construct(headers={})
    server.post("http://api/sync-permissions")
    server.sleep(1)
    changed_at = server.now()

    CCPairManager.sync(_cc_pair(), user)
    CCPairManager.wait_for_sync(
        _cc_pair(),
        after=changed_at,
        user_performing_action=user,
        should_wait_for_group_sync=False,
        should_wait_for_index_sync=False,
    )

    assert server.stamps["sync-permissions"] > changed_at


def test_a_running_sync_can_apply_the_change_first(server: _Server) -> None:
    """The order of the Slack test: a sync that still runs applies the removal
    while the call that removes the member has not returned. The next sync
    changes nothing, so only a baseline from before the change accepts the doc."""
    user = DATestUser.model_construct(headers={})
    server.post("http://api/sync-permissions")
    server.sleep(1)
    before = server.now()
    server.source_changed_at = server.clock
    server.sleep(_SYNC_SECONDS)

    CCPairManager.sync(_cc_pair(), user)
    CCPairManager.wait_for_sync(
        _cc_pair(),
        after=before,
        user_performing_action=user,
        number_of_updated_docs=1,
        should_wait_for_group_sync=False,
        doc_ids=["doc"],
    )


def test_a_sync_that_never_becomes_free_names_the_reason(server: _Server) -> None:
    server.running["sync-permissions"] = float("inf")

    with pytest.raises(TimeoutError, match="in progress"):
        CCPairManager.sync(
            _cc_pair(), DATestUser.model_construct(headers={}), timeout=3
        )
