import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.kinds.api import graphql_action_specs
from onyx.integrations.openapi_endpoints import (
    detected_sign_in,
    endpoint_lines,
    operation_keys,
)
from onyx.integrations.service import _openapi_document, import_openapi_document
from onyx.server.features.integrations.models import OpenApiConfigInput
from onyx.server.features.integrations.models import OpenApiEndpointsRequest as Req
from onyx.server.security.models import SSRFProtectionLevel
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    operation_parameters,
)

URL = "https://cloud.example.com/api"
SPEC = {
    "openapi": "3.1.0",
    "info": {"title": "Onyx", "version": "1", "description": "**The API.**\n\nMore."},
    "servers": [{"url": URL}],
    "paths": {"/a": {"get": {"operationId": "a", "summary": "A"}, "post": {}}},
}
BIG = b" " * (5 * 1024 * 1024 + 1)
BAD = json.dumps({**SPEC, "servers": ["x"]}).encode()


def _context(status: int, body: bytes, url: str) -> MagicMock:
    context = MagicMock()
    context.__enter__.return_value.url = url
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
        side_effect=lambda url, **_: _context(*answers.get(url, (404, b"")), url)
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


def test_discovery_gives_the_spec_url_after_redirects() -> None:
    """A relative server URL resolves against the spec URL, so the view names
    where the spec is after redirects, not the URL that Onyx tried."""
    moved = "https://cloud.example.com/docs/v2/openapi.json"
    body = json.dumps({**SPEC, "servers": [{"url": "../api"}]}).encode()

    def fetch(url: str, **_: Any) -> MagicMock:
        if url == f"{URL}/openapi.json":
            return _context(200, body, moved)
        return _context(200, b"<html/>", url)

    with (
        patch("onyx.integrations.service.get_security_settings"),
        patch("onyx.integrations.service.outbound_ssrf_params"),
        patch("onyx.integrations.service.ssrf_safe_get", side_effect=fetch),
    ):
        view = import_openapi_document(Req(spec_url=URL))
    assert (view.spec_url, view.base_url) == (moved, "../api")


def test_discovery_reports_a_candidate_that_onyx_cannot_reach() -> None:
    """The URL answers 404, and a candidate does not connect. The error says
    so, not that no spec is there."""

    def fetch(url: str, **_: Any) -> MagicMock:
        if url == f"{URL}/swagger.json":
            raise requests.ConnectionError("refused")
        return _context(404, b"", url)

    with (
        patch("onyx.integrations.service.get_security_settings"),
        patch("onyx.integrations.service.outbound_ssrf_params"),
        patch("onyx.integrations.service.ssrf_safe_get", side_effect=fetch),
        pytest.raises(OnyxError) as error,
    ):
        import_openapi_document(Req(spec_url=URL))
    assert error.value.error_code is OnyxErrorCode.BAD_GATEWAY
    assert error.value.detail == (
        "The spec URL answered with HTTP 404. Onyx could not reach "
        "/api/swagger.json to look for a spec there."
    )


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
    sign_in = detected_sign_in({"components": {"securitySchemes": {"s": scheme}}}, None)
    found = sign_in and (sign_in.header_template or sign_in.scopes)
    assert found == expected


RELATIVE = {"authorizationUrl": "/oauth/authorize", "tokenUrl": "token", "scopes": 42}


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        # Malformed scopes give no scopes, not an error.
        (
            "https://api.example.com/v1/",
            (
                "https://api.example.com/oauth/authorize",
                "https://api.example.com/v1/token",
                [],
            ),
        ),
        # With no absolute server URL, a relative URL gives no sign-in.
        ("/v1/", None),
        (None, None),
    ],
)
def test_relative_oauth_urls_resolve_against_the_server(
    server: str | None, expected: Any
) -> None:
    scheme = {"type": "oauth2", "flows": {"authorizationCode": RELATIVE}}
    sign_in = detected_sign_in(
        {"components": {"securitySchemes": {"s": scheme}}}, server
    )
    found = sign_in and (sign_in.authorization_url, sign_in.token_url, sign_in.scopes)
    assert found == expected


def test_a_fetched_spec_resolves_relative_oauth_urls_from_its_url() -> None:
    spec = {
        **SPEC,
        "servers": [{"url": "/api/v1"}],
        "paths": {"/a": {"get": {"operationId": "a", "summary": "A"}}},
        "components": {
            "securitySchemes": {
                "s": {"type": "oauth2", "flows": {"authorizationCode": RELATIVE}}
            }
        },
    }
    body = json.dumps(spec).encode()
    with (
        patch("onyx.integrations.service.get_security_settings"),
        patch("onyx.integrations.service.outbound_ssrf_params"),
        patch(
            "onyx.integrations.service.ssrf_safe_get",
            side_effect=lambda url, **_: _context(200, body, url),
        ),
    ):
        view = import_openapi_document(Req(spec_url=f"{URL}/openapi.json"))
    sign_in = view.detected_sign_in
    assert sign_in is not None
    assert (sign_in.authorization_url, sign_in.token_url) == (
        "https://cloud.example.com/oauth/authorize",
        "https://cloud.example.com/api/token",
    )
    assert view.operation_keys == ["GET /a"]


def test_several_servers_give_no_relative_oauth_urls() -> None:
    """No server of several is the base of a relative OAuth URL. An absolute
    one still gives a sign-in."""
    relative = {"type": "oauth2", "flows": {"authorizationCode": RELATIVE}}
    absolute = {"type": "oauth2", "flows": {"authorizationCode": CODE}}
    spec = {
        **SPEC,
        "servers": [{"url": "https://api.example.com/v1/"}, {"url": "/v2"}],
        "paths": {"/a": {"get": {"operationId": "a", "summary": "A"}}},
    }
    found = []
    for schemes in ({"r": relative}, {"r": relative, "a": absolute}):
        spec["components"] = {"securitySchemes": schemes}
        body = json.dumps(spec).encode()
        with (
            patch("onyx.integrations.service.get_security_settings"),
            patch("onyx.integrations.service.outbound_ssrf_params"),
            patch(
                "onyx.integrations.service.ssrf_safe_get",
                side_effect=lambda url, body=body, **_: _context(200, body, url),
            ),
        ):
            view = import_openapi_document(Req(spec_url=f"{URL}/openapi.json"))
        sign_in = view.detected_sign_in
        found.append(sign_in and sign_in.token_url)
    assert found == [None, "https://t"]


@pytest.mark.parametrize(
    ("server", "token_url"),
    [
        ("https://api.example.com/v1/", "https://api.example.com/v1/token"),
        ("https://api.example.com/v1", "https://api.example.com/token"),
    ],
)
def test_an_imported_spec_keeps_the_trailing_slash_of_its_server_url(
    server: str, token_url: str
) -> None:
    spec = {
        **SPEC,
        "servers": [{"url": server}],
        "paths": {"/a": {"get": {"operationId": "a", "summary": "A"}}},
        "components": {
            "securitySchemes": {
                "s": {"type": "oauth2", "flows": {"authorizationCode": RELATIVE}}
            }
        },
    }
    view = import_openapi_document(Req(openapi_document=json.dumps(spec)))
    sign_in = view.detected_sign_in
    assert sign_in is not None
    assert (sign_in.authorization_url, sign_in.token_url) == (
        "https://api.example.com/oauth/authorize",
        token_url,
    )
    assert view.base_url == server.rstrip("/")


@pytest.mark.parametrize("keep", [["GET /a"], ["DELETE /a"], []])
def test_create_keeps_only_the_chosen_operations(keep: list[str]) -> None:
    config = OpenApiConfigInput(openapi_document=json.dumps(SPEC), operations=keep)
    try:
        _, spec = _openapi_document(config, None, title="Onyx", description=None)
        assert keep == ["GET /a"] and list(spec["paths"]["/a"]) == ["get"]
    except OnyxError as e:
        assert keep != ["GET /a"] and e.error_code is OnyxErrorCode.VALIDATION_ERROR


def test_the_kept_operations_fit_the_size_limit() -> None:
    """JSON on more than one line dumps again with indents, which can make
    the kept part larger than the 5 MB limit. The stored spec must fit, or
    the next save of the configuration refuses it."""
    names = {f"p{i}": {} for i in range(330_000)}
    schema = {"type": "object", "properties": names}
    answer = {
        "200": {
            "description": "OK",
            "content": {"application/json": {"schema": schema}},
        }
    }
    spec = {
        **SPEC,
        "paths": {
            "/a": {
                "get": {"operationId": "a", "summary": "A", "responses": answer},
                "post": {},
            }
        },
    }
    document = "{\n" + json.dumps(spec, separators=(",", ":"))[1:]
    assert len(document) < 5 * 1024 * 1024
    config = OpenApiConfigInput(openapi_document=document, operations=["GET /a"])
    stored, _ = _openapi_document(config, None, title="Onyx", description=None)
    assert len(stored.encode()) <= 5 * 1024 * 1024
    assert list(json.loads(stored)["paths"]["/a"]) == ["get"]


def test_endpoint_lines_with_kept_operations_check_only_the_final_size() -> None:
    """A new server URL dumps multiline JSON again with indents, which can
    make the document larger than 5 MB before the kept operations compact
    it."""
    names = {f"p{i}": {} for i in range(330_000)}
    schema = {"type": "object", "properties": names}
    answer = {
        "200": {
            "description": "OK",
            "content": {"application/json": {"schema": schema}},
        }
    }
    spec = {
        **SPEC,
        "servers": [{"url": "/api"}],
        "paths": {
            "/a": {
                "get": {"operationId": "a", "summary": "A", "responses": answer},
                "post": {"operationId": "b", "summary": "B"},
            }
        },
    }
    document = "{\n" + json.dumps(spec, separators=(",", ":"))[1:]
    assert len(document) < 5 * 1024 * 1024
    config = OpenApiConfigInput(
        openapi_document=document,
        base_url=URL,
        endpoints=endpoint_lines(json.loads(document)),
        operations=["GET /a"],
    )
    stored, saved = _openapi_document(config, None, title="Onyx", description=None)
    assert len(stored.encode()) <= 5 * 1024 * 1024
    assert list(saved["paths"]["/a"]) == ["get"]
    assert saved["servers"] == [{"url": URL}]


def test_graphql_actions_take_a_description_when_the_field_has_none() -> None:
    sdl = '"""A."""type C{a:ID} type Query{"""B."""b:C c:C d:[ID!]!" "e:[ID]}'
    assert [spec.description for spec in graphql_action_specs(sdl)] == [
        "B.",
        "A.",
        "GraphQL query d. Returns [ID!]!.",
        "GraphQL query e. Returns [ID].",
    ]


def test_a_blank_field_description_does_not_hide_the_type_one() -> None:
    sdl = '"""Object info""" type C { id: ID } type Query { " " c: C }'
    assert [spec.description for spec in graphql_action_specs(sdl)] == ["Object info"]


SHARED_QUERY = {
    "name": "q",
    "in": "query",
    "required": True,
    "schema": {"type": "string"},
}


@pytest.mark.parametrize("by_lines", [False, True])
def test_a_kept_operation_keeps_a_parameter_of_a_removed_one(by_lines: bool) -> None:
    """``GET /a`` uses a parameter of ``POST /b``. Removing ``POST /b`` must
    not remove the parameter from ``GET /a``."""
    spec = {
        **SPEC,
        "paths": {
            "/a": {
                "get": {
                    "operationId": "a",
                    "summary": "A",
                    "parameters": [{"$ref": "#/paths/~1b/post/parameters/0"}],
                }
            },
            "/b": {
                "post": {
                    "operationId": "b",
                    "summary": "B",
                    "parameters": [SHARED_QUERY],
                }
            },
            **{
                f"/c{i}": {"get": {"operationId": f"c{i}", "summary": f"C{i}"}}
                for i in range(29)
            },
        },
    }
    lines = [line for line in endpoint_lines(spec) if not line.startswith("POST")]
    config = OpenApiConfigInput(
        openapi_document=json.dumps(spec),
        base_url=URL if by_lines else None,
        endpoints=lines if by_lines else None,
        operations=None
        if by_lines
        else [k for k in operation_keys(spec) if k != "POST /b"],
    )
    _, saved = _openapi_document(config, None, title="Onyx", description=None)
    assert "/b" not in saved["paths"]
    item = saved["paths"]["/a"]
    assert operation_parameters(saved, item, item["get"]) == [SHARED_QUERY]


def test_an_import_refuses_copies_of_removed_parts_that_grow_too_far() -> None:
    """``GET /a`` answers with a schema of a removed operation. Each removed
    schema uses the next one twice, so copies of them double at each level.
    The import must refuse the spec, not exhaust the memory of the server."""

    def schema_of(i: int) -> str:
        return f"#/paths/~1r{i}/post/requestBody/content/application~1json/schema"

    levels = 16
    removed = {
        f"/r{i}": {
            "post": {
                "requestBody": {
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "x": {"$ref": schema_of(i + 1)},
                                    "y": {"$ref": schema_of(i + 1)},
                                },
                            }
                            if i < levels - 1
                            else {"type": "string"}
                        }
                    }
                }
            }
        }
        for i in range(levels)
    }
    answer = {
        "200": {"content": {"application/json": {"schema": {"$ref": schema_of(0)}}}}
    }
    spec = {
        **SPEC,
        "paths": {
            "/a": {"get": {"operationId": "a", "summary": "A", "responses": answer}},
            **removed,
        },
    }
    with pytest.raises(OnyxError) as error:
        import_openapi_document(Req(openapi_document=json.dumps(spec)))
    assert error.value.error_code is OnyxErrorCode.VALIDATION_ERROR
    assert "expand too far" in error.value.detail
