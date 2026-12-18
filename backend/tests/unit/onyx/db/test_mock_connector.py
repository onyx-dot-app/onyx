from unittest.mock import patch

import pytest

from onyx.db.seeding import chat_history_seeding
from onyx.db.seeding.mock_connector import CONNECTOR_TITLES, sync_example


def test_sync_parses_local_documents_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_history_seeding, "LOCAL_SEEDING", True)
    with (
        patch("socket.socket.connect", side_effect=AssertionError("Network request")),
        patch("celery.Celery.send_task", side_effect=AssertionError("Worker dispatch")),
        patch(
            "sqlalchemy.orm.Session.execute",
            side_effect=AssertionError("Database query"),
        ),
        patch(
            "onyx.file_processing.extract_file_text.get_unstructured_api_key",
            side_effect=AssertionError("Remote extraction"),
        ),
    ):
        summaries = {sync_example(title) for title in CONNECTOR_TITLES}
        assert len(summaries) == len(CONNECTOR_TITLES)
        assert (
            sync_example("Handbook 2")
            == "Read 2 documents · 20 words · Onboarding, Time off"
        )
        with pytest.raises(ValueError, match="Unknown"):
            sync_example("https://example.invalid")


def test_sync_rejects_nonlocal_access(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_history_seeding, "LOCAL_SEEDING", False)
    with pytest.raises(ValueError, match="local"):
        sync_example("Handbook")
