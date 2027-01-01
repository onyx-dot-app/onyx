from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.web_search import api
from onyx.server.manage.web_search.models import WebContentProviderTestRequest
from onyx.tools.tool_implementations.open_url.firecrawl import FirecrawlClient
from onyx.tools.tool_implementations.web_search.models import WebContentProviderConfig
from shared_configs.enums import WebContentProviderType


def test_content_provider_test_shows_the_provider_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _mock_post(_session: Any, *_args: Any, **_kwargs: Any) -> requests.Response:
        response = requests.Response()
        response.status_code = 402
        response._content = b'{"success":false,"error":"Insufficient credits"}'
        return response

    monkeypatch.setattr(requests.Session, "post", _mock_post)
    monkeypatch.setattr(
        api,
        "build_content_provider_from_config",
        lambda **_kwargs: FirecrawlClient(api_key="fc-key"),
    )
    request = WebContentProviderTestRequest(
        provider_type=WebContentProviderType.FIRECRAWL,
        api_key="fc-key",
        config=WebContentProviderConfig(),
    )

    with pytest.raises(OnyxError) as exc_info:
        api.test_content_provider(request, MagicMock(), MagicMock())

    assert "Firecrawl returned HTTP 402: Insufficient credits" in str(
        exc_info.value.detail
    )
