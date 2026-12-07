from __future__ import annotations

from typing import Any, Dict

import pytest
import requests


class _FakeTime:
    """A controllable time module replacement.

    - monotonic(): returns an internal counter (seconds)
    - sleep(x): advances the internal counter by x seconds
    """

    def __init__(self) -> None:
        self._t = 0.0

    def monotonic(self) -> float:
        return self._t

    def sleep(self, seconds: float) -> None:
        self._t += float(seconds)


class _FakeResponse:
    def __init__(self, json_payload: Dict[str, Any], status_code: int = 200) -> None:
        self._json = json_payload
        self.status_code = status_code
        self.headers: Dict[str, str] = {}

    def json(self) -> Dict[str, Any]:
        return self._json

    def raise_for_status(self) -> None:
        return None


def test_zendesk_client_per_minute_rate_limiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import onyx.connectors.cross_connector_utils.rate_limit_wrapper as rlw
    import onyx.connectors.zendesk.source_operations as zendesk_mod
    from onyx.configs.constants import DocumentSource
    from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
    from onyx.connectors.zendesk.source_operations import ZendeskSourceOperations
    from tests.unit.onyx.connectors.zendesk.utils import CREDENTIALS

    fake_time = _FakeTime()

    monkeypatch.setattr(rlw, "time", fake_time, raising=True)
    monkeypatch.setattr(zendesk_mod, "time", fake_time, raising=True)

    calls: list[str] = []

    def _fake_get(
        _self: requests.Session,
        url: str,
        auth: Any,  # noqa: ARG001
        params: Dict[str, Any],  # noqa: ARG001
        **kwargs: Any,  # noqa: ARG001
    ) -> _FakeResponse:
        calls.append(url)
        return _FakeResponse({"articles": [], "meta": {"has_more": False}})

    monkeypatch.setattr(requests.Session, "get", _fake_get)

    ops = ZendeskSourceOperations(
        credentials_provider=OnyxStaticCredentialsProvider(
            None, DocumentSource.ZENDESK.value, CREDENTIALS
        ),
        connector_specific_config={"calls_per_minute": 2},
    )

    ops.get_article_page(page_size=1)
    ops.get_article_page(page_size=1)

    ops.get_article_page(page_size=1)

    assert fake_time.monotonic() >= 60
    assert len(calls) == 3
