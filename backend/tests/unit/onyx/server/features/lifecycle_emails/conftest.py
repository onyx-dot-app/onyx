import pytest

from tests.unit.fakes import FakeKvStore, fake_sent_records


@pytest.fixture
def kv(monkeypatch: pytest.MonkeyPatch) -> FakeKvStore:
    """Sent records in memory, with no lock."""
    return fake_sent_records(monkeypatch)
