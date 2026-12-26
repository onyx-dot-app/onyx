"""Unit tests for the proxy's request attribution: the cached match targets
and the pick between integrations that match."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from mitmproxy import http
from sqlalchemy.orm import Session

from onyx.db.enums import ApiAppType, IntegrationKind
from onyx.db.models import ApiApp, Integration
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import RequestMatch
from onyx.sandbox_proxy.matching import ProxiedRequest
from onyx.sandbox_proxy.request_evaluator import _matches, _pick, _request_payload
from onyx.sandbox_proxy.resolvers.mcp_matching import (
    IntegrationMatchTarget,
    may_match,
    parse_target,
)
from onyx.sandbox_proxy.usable_integrations import (
    load_match_targets,
    openapi_match_target,
)


def _mcp_target(integration_id: int, url: str) -> IntegrationMatchTarget:
    return IntegrationMatchTarget(
        integration_id=integration_id,
        kind=IntegrationKind.MCP,
        endpoint=parse_target(integration_id, url),
    )


def test_a_target_may_match_only_its_host() -> None:
    mcp = _mcp_target(1, "https://mcp.example.com/linear/mcp")
    app = openapi_match_target(
        2, json.dumps({"servers": [{"url": "https://api.example.com/v1"}]})
    )
    assert app is not None
    broken = IntegrationMatchTarget(
        integration_id=3, kind=IntegrationKind.API, load_error="bad spec"
    )
    other_path = http.Request.make("POST", "https://mcp.example.com/other")
    app_request = http.Request.make("GET", "https://api.example.com/v1/x")
    unrelated = http.Request.make("GET", "https://pypi.org/simple")

    assert may_match(mcp, other_path)
    assert not may_match(mcp, app_request)
    assert may_match(app, app_request)
    assert not may_match(app, other_path)
    assert all(
        may_match(broken, request) for request in (other_path, app_request, unrelated)
    )


def test_a_target_that_did_not_load_blocks_the_request() -> None:
    broken = IntegrationMatchTarget(
        integration_id=1, kind=IntegrationKind.API, load_error="bad spec"
    )
    handler = MagicMock()
    with (
        patch(
            "onyx.sandbox_proxy.request_evaluator.get_kind_handler",
            return_value=handler,
        ),
        pytest.raises(OnyxError),
    ):
        _matches(
            [(Integration(id=1, kind=IntegrationKind.API), broken)],
            ProxiedRequest(method="GET", path="/x"),
            MagicMock(),
        )
    handler.match_request.assert_not_called()


def test_a_failed_integration_match_blocks_the_request() -> None:
    """A broader integration must not claim a request that a more specific
    one failed to match, so the error reaches the gate, which blocks."""
    broken = Integration(id=1, kind=IntegrationKind.MCP)
    broad = Integration(id=2, kind=IntegrationKind.MCP)

    def match(
        integration: Integration,
        _target: IntegrationMatchTarget,
        _request: ProxiedRequest,
        _db: Session,
    ) -> RequestMatch:
        if integration is broken:
            raise ValueError("bad stored settings")
        return RequestMatch(actions=[], path_prefix_length=1)

    handler = MagicMock()
    handler.match_request.side_effect = match
    request = ProxiedRequest(method="POST", path="/mcp/x")
    with (
        patch(
            "onyx.sandbox_proxy.request_evaluator.get_kind_handler",
            return_value=handler,
        ),
        pytest.raises(ValueError),
    ):
        _matches(
            [
                (broken, _mcp_target(1, "https://mcp.example.com/mcp/x")),
                (broad, _mcp_target(2, "https://mcp.example.com/mcp")),
            ],
            request,
            MagicMock(),
        )


def _match(
    integration_id: int, kind: IntegrationKind, prefix_length: int
) -> tuple[Integration, IntegrationMatchTarget, RequestMatch]:
    return (
        Integration(id=integration_id, kind=kind),
        IntegrationMatchTarget(integration_id=integration_id, kind=kind),
        RequestMatch(actions=[], path_prefix_length=prefix_length),
    )


def test_pick_gives_no_owner_on_an_mcp_prefix_tie() -> None:
    """Two MCP servers at the same endpoint: picking one would gate as, and
    inject the credential of, an arbitrary server."""
    assert (
        _pick(
            [
                _match(1, IntegrationKind.MCP, 4),
                _match(2, IntegrationKind.MCP, 4),
                _match(3, IntegrationKind.MCP, 1),
            ]
        )
        is None
    )


def test_pick_takes_the_longest_mcp_prefix_and_an_api_over_mcp() -> None:
    longest = _pick(
        [_match(1, IntegrationKind.MCP, 4), _match(2, IntegrationKind.MCP, 8)]
    )
    assert longest is not None and longest[0].id == 2
    api = _pick(
        [
            _match(1, IntegrationKind.MCP, 8),
            _match(5, IntegrationKind.API, 0),
            _match(3, IntegrationKind.API, 0),
        ]
    )
    assert api is not None and api[0].id == 3


def test_an_openapi_spec_that_does_not_parse_gives_a_load_error() -> None:
    two_servers = json.dumps(
        {"servers": [{"url": "https://a.example.com"}, {"url": "https://b"}]}
    )
    for document in (None, two_servers, "[1, 2]", "servers: [unclosed"):
        target = openapi_match_target(1, document)
        assert target is not None and target.load_error is not None
    parsed = openapi_match_target(1, "servers:\n  - url: https://a.example.com/v1\n")
    assert parsed is not None and parsed.endpoint is not None
    assert parsed.endpoint.path_prefix == "/v1"


def test_a_malformed_url_gives_a_load_error_and_keeps_the_valid_targets() -> None:
    module = "onyx.sandbox_proxy.usable_integrations"
    with (
        patch(
            f"{module}.list_mcp_server_urls",
            return_value=[(1, "https://x:invalid/mcp"), (2, "https://ok.example/mcp")],
        ),
        patch(
            f"{module}.list_api_apps",
            return_value=[
                (
                    integration_id,
                    ApiApp(
                        api_type=ApiAppType.REST,
                        base_url=url,
                        openapi_document=json.dumps({"servers": [{"url": url}]}),
                    ),
                )
                for integration_id, url in (
                    (3, "https://y:invalid/v1"),
                    (4, "https://api.example/v1"),
                )
            ],
        ),
    ):
        targets = {t.integration_id: t for t in load_match_targets(MagicMock())}

    assert set(targets) == {1, 2, 3, 4}
    assert targets[1].kind is IntegrationKind.MCP
    assert targets[1].load_error is not None
    assert targets[3].kind is IntegrationKind.API
    assert targets[3].load_error is not None
    for valid in (targets[2], targets[4]):
        assert valid.load_error is None and valid.endpoint is not None


def test_a_form_body_keeps_its_empty_fields() -> None:
    request = http.Request.make(
        "POST",
        "https://api.example.com/contacts/1",
        b"name=Ada&title=&tag=a&tag=b",
        {"content-type": "application/x-www-form-urlencoded"},
    )
    assert _request_payload(request) == {"name": "Ada", "title": "", "tag": ["a", "b"]}


def test_a_json_patch_body_is_decoded() -> None:
    request = http.Request.make(
        "PATCH",
        "https://api.example.com/contacts/1",
        b'{"title": "CTO"}',
        {"content-type": "application/merge-patch+json; charset=utf-8"},
    )
    assert _request_payload(request) == {"title": "CTO"}
