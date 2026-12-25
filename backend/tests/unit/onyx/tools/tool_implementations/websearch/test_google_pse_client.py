from __future__ import annotations

from typing import Any

import pytest
import requests

import onyx.tools.tool_implementations.web_search.clients.google_pse_client as google_pse_module
from onyx.tools.tool_implementations.web_search.clients.google_pse_client import (
    GooglePSEClient,
)
from onyx.tools.tool_implementations.web_search.provider_errors import (
    WebProviderError,
    is_retryable_provider_error,
)


def test_error_body_with_success_status_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []

    def _mock_get(*_args: Any, **_kwargs: Any) -> requests.Response:
        calls.append(1)
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"error": {"code": 403, "message": "Daily limit"}}'
        return response

    monkeypatch.setattr(google_pse_module.requests, "get", _mock_get)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)

    with pytest.raises(WebProviderError) as exc_info:
        GooglePSEClient(api_key="test-key", search_engine_id="engine").search("onyx")

    assert str(exc_info.value) == "Google PSE API error (403): Daily limit"
    assert is_retryable_provider_error(exc_info.value) is False
    assert len(calls) == 1
