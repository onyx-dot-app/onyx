import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.kinds.api import graphql_action_specs
from onyx.integrations.openapi_endpoints import detected_sign_in
from onyx.integrations.service import _openapi_document, import_openapi_document
from onyx.server.features.integrations.models import OpenApiConfigInput
from onyx.server.features.integrations.models import OpenApiEndpointsRequest as Req
from onyx.server.security.models import SSRFProtectionLevel

URL = "https://cloud.example.com/api"
SPEC = {
    "openapi": "3.1.0",
    "info": {"title": "Onyx", "version": "1", "description": "**The API.**\n\nMore."},
    "servers": [{"url": URL}],
    "paths": {"/a": {"get": {"operationId": "a", "summary": "A"}, "post": {}}},
}
BIG = b" " * (5 * 1024 * 1024 + 1)
BAD = json.dumps({**SPEC, "servers": ["x"]}).encode()


def _context(status: int, body: bytes) -> MagicMock:
    context = MagicMock()
    context.__enter__.return_value.status_code = status
    context.__enter__.return_value.headers = {}
    context.__enter__.return_value.raw.read1.side_effect = [body, b""]
    return context


@pytest.mark.parametrize(
    ("at", "body", "result", "fetches"),
    [
        # The first spec under the URL answers; later paths are not fetched.
        ("/swagger.json", json.dumps(SPEC).encode(), "/swagger.json", 3),
        (None, b"", OnyxErrorCode.INVALID_INPUT, 5),
        ("/openapi.json", BIG, OnyxErrorCode.PAYLOAD_TOO_LARGE, 2),
        ("/openapi.json", BAD, OnyxErrorCode.VALIDATION_ERROR, 2),
    ],
)
def test_spec_discovery(at: str | None, body: bytes, result: Any, fetches: int) -> None:
    answers = {
        URL: (200, b"<html/>"),
        f"{URL}{at}": (200, body),
        f"{URL}/v3/api-docs": (200, body),
    }
    fetch = MagicMock(
        side_effect=lambda url, **_: _context(*answers.get(url, (404, b"")))
    )
    with (
        patch("onyx.integrations.service.get_security_settings"),
        patch("onyx.integrations.service.outbound_ssrf_params"),
        patch("onyx.integrations.service.ssrf_safe_get", fetch),
    ):
        try:
            view = import_openapi_document(Req(spec_url=URL))
            found: Any = (view.spec_url, view.title, view.description)
        except OnyxError as e:
            found = e.error_code
    assert found == (f"{URL}{result}", "Onyx", "The API.") or found is result
    assert fetch.call_count == fetches


def test_a_blocked_url_gets_no_discovery() -> None:
    settings = MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED)
    with (
        patch("onyx.integrations.service.get_security_settings", return_value=settings),
        patch("onyx.integrations.service.spec_discovery_urls") as discovery,
        pytest.raises(OnyxError) as error,
    ):
        import_openapi_document(Req(spec_url="http://169.254.169.254/latest"))
    assert error.value.error_code is OnyxErrorCode.BAD_GATEWAY
    discovery.assert_not_called()


CODE = {"authorizationUrl": "https://a", "tokenUrl": "https://t", "scopes": {"r": ""}}


@pytest.mark.parametrize(
    ("scheme", "expected"),
    [
        ({"type": "apiKey", "in": "header", "name": "K"}, {"K": "{api_key}"}),
        ({"type": "http", "scheme": "bearer"}, {"Authorization": "Bearer {api_key}"}),
        ({"type": "oauth2", "flows": {"authorizationCode": CODE}}, ["r"]),
        ({"type": "apiKey", "in": "query", "name": "K"}, None),
        ({"type": "oauth2", "flows": {"clientCredentials": CODE}}, None),
    ],
)
def test_security_schemes_map_to_a_sign_in(scheme: dict, expected: Any) -> None:
    sign_in = detected_sign_in({"components": {"securitySchemes": {"s": scheme}}})
    found = sign_in and (sign_in.header_template or sign_in.scopes)
    assert found == expected


@pytest.mark.parametrize("keep", [["GET /a"], ["DELETE /a"], []])
def test_create_keeps_only_the_chosen_operations(keep: list[str]) -> None:
    config = OpenApiConfigInput(openapi_document=json.dumps(SPEC), operations=keep)
    try:
        _, spec = _openapi_document(config, None, title="Onyx", description=None)
        assert keep == ["GET /a"] and list(spec["paths"]["/a"]) == ["get"]
    except OnyxError as e:
        assert keep != ["GET /a"] and e.error_code is OnyxErrorCode.VALIDATION_ERROR


def test_graphql_actions_take_a_description_when_the_field_has_none() -> None:
    sdl = '"""A."""type C{a:ID} type Query{"""B."""b:C c:C d:[ID!]!}'
    assert [spec.description for spec in graphql_action_specs(sdl)] == [
        "B.",
        "A.",
        "GraphQL query d. Returns [ID!]!.",
    ]
