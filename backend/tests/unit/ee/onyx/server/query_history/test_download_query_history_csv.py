from io import BytesIO
from unittest.mock import MagicMock

import pytest

from ee.onyx.server.query_history import api
from tests.common.asgi import sent_body_chunks


def test_the_csv_is_sent_in_one_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    content = b"question,answer\n" * 1000
    store = MagicMock()
    store.read_file.return_value = BytesIO(content)
    monkeypatch.setattr(api, "ensure_query_history_is_enabled", MagicMock())
    monkeypatch.setattr(api, "get_task_with_id", lambda **_: None)
    monkeypatch.setattr(api, "get_default_file_store", lambda: store)
    monkeypatch.setattr(api, "emit_audit_event", MagicMock())

    response = api.download_query_history_csv("request-1", MagicMock(), MagicMock())

    assert sent_body_chunks(response) == [content]
