import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import pywikibot
import requests
from requests.adapters import HTTPAdapter

from onyx.connectors.mediawiki import wiki

_SITE_INFO: dict[str, Any] = {
    "general": {
        "case": "first-letter",
        "generator": "MediaWiki 1.43.0",
        "legaltitlechars": " %!\"$&'()*,\\-.\\/0-9:;=?@A-Z\\\\^_`a-z~\\x80-\\xFF+",
        "imagelimits": {},
        "magiclinks": {},
        "thumblimits": {},
    },
    "namespaces": {
        str(number): {"id": number, "name": name, "canonical": name}
        for number, name in ((0, ""), (6, "File"), (14, "Category"))
    },
    "namespacealiases": [],
}


def _answer(
    _adapter: HTTPAdapter,
    request: requests.PreparedRequest,
    **_kwargs: Any,
) -> requests.Response:
    query = parse_qs(urlsplit(request.url or "").query)
    meta = query.get("meta", [""])[0].split("|")
    result: dict[str, Any] = {}
    if "siteinfo" in meta:
        result |= _SITE_INFO
    if "userinfo" in meta:
        result["userinfo"] = {"id": 0, "name": "192.0.2.1", "anon": True, "rights": []}
    if not result:
        raise AssertionError(f"Unexpected MediaWiki request: {request.url}")
    response = requests.Response()
    response.status_code = 200
    response.url = request.url or ""
    response.request = request
    response.headers["Content-Type"] = "application/json"
    response._content = json.dumps({"batchcomplete": True, "query": result}).encode()
    return response


@pytest.fixture
def offline_wiki(monkeypatch: pytest.MonkeyPatch) -> None:
    """A wiki that answers pywikibot's site queries in the process. Any other
    request fails. `test_ssrf_guard_saas_host_connectors.py` tests the guards
    that this replaces."""
    monkeypatch.setattr(HTTPAdapter, "send", _answer)
    monkeypatch.setattr(wiki, "validate_connector_url", lambda _url: None)
    monkeypatch.setattr(wiki, "connector_http_session", lambda session: session)
    # pywikibot keeps site objects for the whole process.
    monkeypatch.setattr(pywikibot, "_sites", {})
