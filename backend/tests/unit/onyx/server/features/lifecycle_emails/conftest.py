import pytest

from onyx.server.features.lifecycle_emails import sent_record
from tests.unit.fakes import FakeKvStore, no_lock


@pytest.fixture
def kv(monkeypatch: pytest.MonkeyPatch) -> FakeKvStore:
    """Sent records in memory, with no lock."""
    fake = FakeKvStore()
    monkeypatch.setattr(sent_record, "get_kv_store", lambda: fake)
    monkeypatch.setattr(sent_record, "cache_shared_lock", no_lock)
    monkeypatch.setattr(sent_record, "get_current_tenant_id", lambda: "tenant")
    return fake
