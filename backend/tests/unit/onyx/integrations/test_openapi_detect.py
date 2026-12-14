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
from onyx.server.features.integrations.models import (
    OpenApiConfigInput,
    OpenApiConfigView,
)
from onyx.server.features.integrations.models import OpenApiEndpointsRequest as Req
from onyx.server.security.models import SSRFProtectionLevel
from onyx.tools.tool_implementations.api_app.graphql_tool import (
    GraphQLTool,
    graphql_root_fields,
    parse_graphql_schema,
)
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    operation_parameters,
)
from onyx.utils.url import SSRFException
from tests.unit.fakes import NO_CREDENTIALS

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


def _serving(body: bytes) -> Any:
    return lambda url, **_: _context(200, body, url)


def _import_url(fetch: Any, url: str = URL) -> OpenApiConfigView:
    with (
        patch("onyx.integrations.service.get_security_settings"),
        patch("onyx.integrations.service.outbound_ssrf_params"),
        patch("onyx.integrations.service.ssrf_safe_get", side_effect=fetch),
    ):
        return import_openapi_document(Req(spec_url=url))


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
    try:
        view = _import_url(fetch)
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

    view = _import_url(fetch)
    assert (view.spec_url, view.base_url) == (moved, "../api")


@pytest.mark.parametrize(
    "failure",
    [requests.ConnectionError("refused"), SSRFException("blocked redirect")],
)
def test_a_guess_that_onyx_cannot_fetch_leaves_the_url_not_a_spec(
    failure: Exception,
) -> None:
    """The URL answers 405, as a GraphQL endpoint does to GET, and a guessed
    spec path fails. The URL is still not a spec (400), so the client goes on
    to the GraphQL check; a 502 would make it skip that check."""

    def fetch(url: str, **_: Any) -> MagicMock:
        if url == f"{URL}/swagger.json":
            raise failure
        return _context(405 if url == URL else 404, b"", url)

    with pytest.raises(OnyxError) as error:
        _import_url(fetch)
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert error.value.detail == "The spec URL answered with HTTP 405."


@pytest.mark.parametrize("status", [404, 405])
def test_a_url_that_is_not_a_spec_gives_its_answer_status(status: int) -> None:
    """The client tells a mistyped URL (404) from an API base URL that only
    has no spec, so the error names the status of the URL itself."""
    fetch = MagicMock(
        side_effect=lambda url, **_: _context(status if url == URL else 404, b"", url)
    )
    with pytest.raises(OnyxError) as error:
        _import_url(fetch)
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert error.value.extra == {"answer_status": status}


def test_a_blocked_url_gets_no_discovery() -> None:
    settings = MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED)
    with (
        patch("onyx.integrations.service.get_security_settings", return_value=settings),
        patch("onyx.integrations.service.spec_discovery_urls") as discovery,
        pytest.raises(OnyxError) as error,
    ):
        import_openapi_document(Req(spec_url="http://169.254.169.254/latest"))
    assert error.value.error_code is OnyxErrorCode.BAD_GATEWAY
    # The add flow shows why Onyx blocked the URL, not only that it cannot
    # reach it.
    assert error.value.extra == {"blocked": True}
    discovery.assert_not_called()


def test_a_url_that_does_not_connect_is_not_blocked() -> None:
    fetch = MagicMock(side_effect=requests.ConnectionError("refused"))
    with pytest.raises(OnyxError) as error:
        _import_url(fetch)
    assert error.value.error_code is OnyxErrorCode.BAD_GATEWAY
    assert not error.value.extra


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


OAUTH_AND_KEY = {
    "oauth": {"type": "oauth2", "flows": {"authorizationCode": CODE}},
    "key": {"type": "http", "scheme": "bearer"},
}


def _secured(top: Any, *operations: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "paths": {
            f"/{i}": {"get": {} if security is None else {"security": security}}
            for i, security in enumerate(operations)
        },
        "components": {"securitySchemes": OAUTH_AND_KEY},
    }
    if top is not None:
        spec["security"] = top
    return spec


KEY, OAUTH, NONE = [{"key": []}], [{"oauth": ["r"]}], [{}]


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        # The top-level requirement wins over the first scheme.
        (_secured(KEY, None), "api_key"),
        (_secured([{"oauth": [], "key": []}, {"key": []}], OAUTH), "api_key"),
        (_secured(NONE + KEY, None), None),
        # With no top-level one, the most common one of the operations.
        (_secured(None, KEY, KEY, OAUTH), "api_key"),
        (_secured([], OAUTH, OAUTH, KEY), "oauth2"),
        (_secured(None, NONE, NONE, KEY), None),
        (_secured(None, [{"other": []}]), None),
        # A top-level `security: []` with no operation requirement: no sign-in.
        (_secured([], None), None),
        # With no requirement, the first scheme.
        (_secured(None, None), "oauth2"),
    ],
)
def test_the_security_requirements_choose_the_sign_in(
    spec: dict[str, Any], expected: str | None
) -> None:
    sign_in = detected_sign_in(spec, None)
    assert (sign_in and sign_in.auth_method) == expected


WIDE_CODE = {**CODE, "scopes": {"r": "", "w": "", "admin": ""}}


def _scoped(top: Any, *operations: Any) -> dict[str, Any]:
    spec = _secured(top, *operations)
    spec["components"]["securitySchemes"] = {
        "oauth": {"type": "oauth2", "flows": {"authorizationCode": WIDE_CODE}}
    }
    return spec


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        # The requirement names the scopes, not the flow's whole list.
        (_scoped([{"oauth": ["r"]}], None), ["r"]),
        (_scoped([{"other": []}, {"oauth": ["w", "r"]}], None), ["w", "r"]),
        (_scoped([{"oauth": []}], None), []),
        # The operations that use the scheme add their scopes, once each.
        (_scoped(None, [{"oauth": ["r"]}], [{"oauth": ["w", "r"]}]), ["r", "w"]),
        # With no requirement, the first scheme with each scope of its flow.
        (_scoped(None, None), ["r", "w", "admin"]),
    ],
)
def test_an_oauth_sign_in_asks_for_the_scopes_of_its_requirement(
    spec: dict[str, Any], expected: list[str]
) -> None:
    sign_in = detected_sign_in(spec, None)
    assert sign_in is not None
    assert sign_in.scopes == expected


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


@pytest.mark.parametrize("server", ["https://api.example.com/v1/", None])
def test_a_malformed_oauth_url_gives_no_sign_in(server: str | None) -> None:
    code = {**RELATIVE, "authorizationUrl": "https://[broken"}
    scheme = {"type": "oauth2", "flows": {"authorizationCode": code}}
    spec = {"components": {"securitySchemes": {"s": scheme}}}
    assert detected_sign_in(spec, server) is None


def _oauth_spec(servers: list[str], **flows: dict[str, Any]) -> dict[str, Any]:
    return {
        **SPEC,
        "servers": [{"url": server} for server in servers],
        "paths": {"/a": {"get": {"operationId": "a", "summary": "A"}}},
        "components": {
            "securitySchemes": {
                key: {"type": "oauth2", "flows": {"authorizationCode": code}}
                for key, code in flows.items()
            }
        },
    }


SEVERAL = ["https://api.example.com/v1/", "/v2"]


@pytest.mark.parametrize(
    ("servers", "flows", "expected"),
    [
        # A relative server URL resolves against the spec URL.
        (
            ["/api/v1"],
            {"s": RELATIVE},
            (
                "https://cloud.example.com/oauth/authorize",
                "https://cloud.example.com/api/token",
            ),
        ),
        # The trailing slash of the server URL stays.
        (
            ["https://api.example.com/v1/"],
            {"s": RELATIVE},
            (
                "https://api.example.com/oauth/authorize",
                "https://api.example.com/v1/token",
            ),
        ),
        (
            ["https://api.example.com/v1"],
            {"s": RELATIVE},
            (
                "https://api.example.com/oauth/authorize",
                "https://api.example.com/token",
            ),
        ),
        # No server of several is the base. An absolute URL still signs in.
        (SEVERAL, {"r": RELATIVE}, None),
        (SEVERAL, {"r": RELATIVE, "a": CODE}, ("https://a", "https://t")),
    ],
)
def test_an_imported_spec_resolves_relative_oauth_urls(
    servers: list[str], flows: dict[str, Any], expected: Any
) -> None:
    spec = _oauth_spec(servers, **flows)
    view = _import_url(_serving(json.dumps(spec).encode()), f"{URL}/openapi.json")
    sign_in = view.detected_sign_in
    assert (sign_in and (sign_in.authorization_url, sign_in.token_url)) == expected
    assert view.operation_keys == ["GET /a"]


@pytest.mark.parametrize("keep", [["GET /a"], ["DELETE /a"], []])
def test_create_keeps_only_the_chosen_operations(keep: list[str]) -> None:
    config = OpenApiConfigInput(openapi_document=json.dumps(SPEC), operations=keep)
    try:
        _, spec = _openapi_document(config, None, title="Onyx", description=None)
        assert keep == ["GET /a"] and list(spec["paths"]["/a"]) == ["get"]
    except OnyxError as e:
        assert keep != ["GET /a"] and e.error_code is OnyxErrorCode.VALIDATION_ERROR


@pytest.mark.parametrize("by_lines", [False, True])
def test_the_kept_operations_fit_the_size_limit(by_lines: bool) -> None:
    """JSON on more than one line dumps again with indents, which can make
    the document larger than the 5 MB limit: on keep, or on a new server URL
    from endpoint lines before the kept operations compact it. Only the
    stored spec must fit, or the next save of the configuration refuses it."""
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
        "servers": [{"url": "/api" if by_lines else URL}],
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
        base_url=URL if by_lines else None,
        endpoints=endpoint_lines(spec) if by_lines else None,
        operations=["GET /a"],
    )
    stored, saved = _openapi_document(config, None, title="Onyx", description=None)
    assert len(stored.encode()) <= 5 * 1024 * 1024
    assert list(saved["paths"]["/a"]) == ["get"]
    assert saved["servers"] == [{"url": URL}]


@pytest.mark.parametrize(
    ("sdl", "descriptions"),
    [
        (
            '"""A."""type C{a:ID} type Query{"""B."""b:C c:C d:[ID!]!" "e:[ID]}',
            [
                "B.",
                "A.",
                "GraphQL query d. Returns [ID!]!.",
                "GraphQL query e. Returns [ID].",
            ],
        ),
        # A blank field description does not hide the type one.
        (
            '"""Object info""" type C { id: ID } type Query { " " c: C }',
            ["Object info"],
        ),
        # Each field of a shared type gets a short copy of its description.
        pytest.param(
            f'"""{"x" * 5000}""" type C {{ id: ID }} type Query {{ c: C d: C }}',
            ["x" * 2000, "x" * 2000],
            id="long-shared-type-description",
        ),
    ],
)
def test_graphql_actions_take_a_description_when_the_field_has_none(
    sdl: str, descriptions: list[str]
) -> None:
    assert [spec.description for spec in graphql_action_specs(sdl)] == descriptions
    # The chat tool tells the model the same description.
    schema = parse_graphql_schema(sdl)
    tools = [
        GraphQLTool(
            integration_id=1,
            action_id=1,
            integration_name="Shop",
            action_key=key,
            schema=schema,
            field=field,
            parameters={},
            endpoint_url=URL,
            headers={},
            approval=None,
            credentials=NO_CREDENTIALS,
        )
        for key, field in graphql_root_fields(schema)
    ]
    assert [tool.tool_definition().description for tool in tools] == descriptions


SHARED_QUERY = {
    "name": "q",
    "in": "query",
    "required": True,
    "schema": {"type": "string"},
}


@pytest.mark.parametrize("by_lines", [False, True])
def test_a_kept_operation_keeps_a_parameter_of_a_removed_one(by_lines: bool) -> None:
    """``GET /a`` uses a parameter of ``POST /b``, which is a parameter of
    ``POST /c``. Removing both must not remove the parameter from ``GET /a``."""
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
                    "parameters": [{"$ref": "#/paths/~1c/post/parameters/0"}],
                }
            },
            "/c": {
                "post": {
                    "operationId": "c",
                    "summary": "C",
                    "parameters": [SHARED_QUERY],
                }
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
        else [k for k in operation_keys(spec) if not k.startswith("POST")],
    )
    _, saved = _openapi_document(config, None, title="Onyx", description=None)
    assert "/b" not in saved["paths"] and "/c" not in saved["paths"]
    item = saved["paths"]["/a"]
    assert operation_parameters(saved, item, item["get"]) == [SHARED_QUERY]


def test_an_import_refuses_copies_of_removed_parts_that_grow_too_far() -> None:
    """``GET /a`` answers with a schema of a removed operation. Each removed
    schema uses the next one twice, so copies of them double at each level.
    The import must refuse the spec, not exhaust the memory of the server."""

    def body(schema: dict[str, Any]) -> dict[str, Any]:
        return {"content": {"application/json": {"schema": schema}}}

    def ref(i: int) -> dict[str, str]:
        return {
            "$ref": f"#/paths/~1r{i}/post/requestBody/content/application~1json/schema"
        }

    removed = {
        f"/r{i}": {
            "post": {
                "requestBody": body(
                    {"type": "object", "properties": {"x": ref(i + 1), "y": ref(i + 1)}}
                    if i < 15
                    else {"type": "string"}
                )
            }
        }
        for i in range(16)
    }
    get = {"operationId": "a", "summary": "A", "responses": {"200": body(ref(0))}}
    spec = {**SPEC, "paths": {"/a": {"get": get}, **removed}}
    with pytest.raises(OnyxError) as error:
        import_openapi_document(Req(openapi_document=json.dumps(spec)))
    assert error.value.error_code is OnyxErrorCode.VALIDATION_ERROR
    assert "expand too far" in error.value.detail


def _removed_schema(i: int) -> dict[str, str]:
    return {"$ref": f"#/paths/~1r{i}/post/requestBody/content/application~1json/schema"}


def _import_with_removed(
    get: dict[str, Any], removed: dict[int, dict[str, Any]]
) -> OnyxError:
    paths = {
        f"/r{i}": {
            "post": {"requestBody": {"content": {"application/json": {"schema": s}}}}
        }
        for i, s in removed.items()
    }
    spec = {**SPEC, "paths": {"/a": {"get": get}, **paths}}
    with pytest.raises(OnyxError) as error:
        import_openapi_document(Req(openapi_document=json.dumps(spec)))
    assert error.value.error_code is OnyxErrorCode.VALIDATION_ERROR
    return error.value


def test_an_import_refuses_many_copies_of_a_long_text() -> None:
    """Few values, but each copy of the removed schema has a 100 KB text."""
    answers = {
        str(200 + i): {
            "description": "OK",
            "content": {"application/json": {"schema": _removed_schema(0)}},
        }
        for i in range(100)
    }
    get = {"operationId": "a", "summary": "A", "responses": answers}
    error = _import_with_removed(get, {0: {"description": "x" * 100_000}})
    assert "expand too far" in error.detail


def test_an_import_refuses_a_long_chain_of_removed_parts() -> None:
    """Each removed schema uses the next one, 1100 times in a row. The spec
    itself is flat, but its copies would nest deeper than Python recurses."""
    removed = {
        i: {"type": "object", "properties": {"x": _removed_schema(i + 1)}}
        for i in range(1100)
    }
    get = {
        "operationId": "a",
        "summary": "A",
        "responses": {
            "200": {
                "description": "OK",
                "content": {"application/json": {"schema": _removed_schema(0)}},
            }
        },
    }
    error = _import_with_removed(get, removed)
    assert "nested too deeply" in error.detail
