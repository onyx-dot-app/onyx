"""The parsed specs of API apps are kept by content: one parse per text."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import yaml
from graphql import build_schema, print_schema
from sqlalchemy.orm import Session

from onyx.db.enums import ApiAppType, IntegrationAuthMode, IntegrationKind
from onyx.db.models import ApiApp, Integration, IntegrationAction
from onyx.integrations.kinds.api import ApiKindHandler, graphql_action_specs
from onyx.integrations.kinds.models import ChatToolContext
from onyx.sandbox_proxy.usable_integrations import openapi_match_target
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.api_app import graphql_tool, openapi_parsing
from onyx.tools.tool_implementations.api_app.graphql_tool import (
    graphql_request,
    graphql_root_fields,
    parse_graphql_schema,
)
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    parse_openapi_document,
)
from tests.unit.fakes import NO_CREDENTIALS

HANDLER = ApiKindHandler()


def _yaml_document(server_url: str = "https://api.example.com/v1") -> str:
    """A text that no other test has parsed."""
    return f"""\
openapi: 3.0.0
info: {{title: "{uuid4()}", version: "1"}}
servers: [{{url: "{server_url}"}}]
paths:
  /orders:
    get:
      operationId: listOrders
      summary: List orders for USER_EMAIL
      responses: {{200: {{description: OK}}}}
"""


def _sdl() -> str:
    """A text that no other test has parsed."""
    return f'''\
"""{uuid4()}"""
type Query {{ node(id: ID!, kind: Kind = ORDER): Node  search(filter: Filter): [Node] }}
type Mutation {{ close(id: ID!): Order }}
interface Node {{ id: ID! }}
type Order implements Node {{ id: ID! total: Int }}
type Ticket implements Node {{ id: ID! title: String }}
enum Kind {{ ORDER TICKET }}
input Filter {{ text: String any: [Filter!] }}
'''


def _build_chat_tools(app: ApiApp, action_key: str, user_email: str) -> list[Tool]:
    return HANDLER.build_chat_tools(
        Integration(
            id=21,
            kind=IntegrationKind.API,
            name="A",
            auth_mode=IntegrationAuthMode.NONE,
        ),
        [IntegrationAction(id=1, key=action_key)],
        ChatToolContext(
            user_id=uuid4(),
            user_email=user_email,
            chat_session_id=uuid4(),
            credentials=NO_CREDENTIALS,
            additional_headers={},
            approval_for=lambda _: None,
            config=HANDLER.config_from_api_app(app),
        ),
        MagicMock(spec=Session),
    )


def test_turns_and_proxied_requests_parse_a_yaml_spec_once() -> None:
    app = ApiApp(api_type=ApiAppType.REST, openapi_document=_yaml_document())

    with patch.object(openapi_parsing.yaml, "load", wraps=yaml.load) as load:
        turns = [
            _build_chat_tools(app, "listOrders", email)
            for email in ("a@example.com", "b@example.com")
        ]
        targets = [openapi_match_target(21, app.openapi_document) for _ in range(2)]

    assert load.call_count == 1
    assert [tool.description for tools in turns for tool in tools] == [
        "List orders for a@example.com",
        "List orders for b@example.com",
    ]
    assert targets[0] is not None
    assert targets[0] == targets[1]


def test_an_edited_spec_changes_the_proxy_target_at_once() -> None:
    document = _yaml_document("https://old.example.com/v1")
    before = openapi_match_target(21, document)
    after = openapi_match_target(
        21, document.replace("https://old.example.com", "https://new.example.com")
    )

    assert before is not None and before.endpoint is not None
    assert after is not None and after.endpoint is not None
    assert before.endpoint.host == "old.example.com"
    assert after.endpoint.host == "new.example.com"


def test_a_caller_can_change_its_parsed_spec() -> None:
    document = _yaml_document()
    expected = parse_openapi_document(document)
    changed: dict[str, Any] = parse_openapi_document(document)
    changed["servers"][0]["url"] = "https://retired.invalid"
    # A key that is not text stays as YAML gives it.
    del changed["paths"]["/orders"]["get"]["responses"][200]

    assert parse_openapi_document(document) == expected
    assert 200 in expected["paths"]["/orders"]["get"]["responses"]


def test_a_spec_that_does_not_parse_fails_each_time() -> None:
    for _ in range(2):
        with pytest.raises(ValueError, match="not JSON or YAML"):
            parse_openapi_document("openapi: [")
        with pytest.raises(ValueError, match="GraphQL schema is not valid"):
            parse_graphql_schema("type Query {")


def test_concurrent_turns_build_one_graphql_schema() -> None:
    app = ApiApp(
        api_type=ApiAppType.GRAPHQL,
        base_url="https://api.example.com/graphql",
        graphql_schema=_sdl(),
    )
    assert app.graphql_schema is not None

    def turn(_: int) -> dict[str, Any]:
        assert app.graphql_schema is not None
        graphql_action_specs(app.graphql_schema)
        (tool,) = _build_chat_tools(app, "query.node", "a@example.com")
        schema = parse_graphql_schema(app.graphql_schema)
        return {
            "definition": tool.tool_definition().model_dump(),
            "request": graphql_request(
                schema,
                "query",
                "node",
                dict(graphql_root_fields(schema))["query.node"],
                {"id": "1", "selection": "{ id ... on Order { total } }"},
            ),
        }

    with patch.object(graphql_tool, "build_schema", wraps=build_schema) as build:
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(turn, range(32)))

    assert build.call_count == 1
    assert all(result == results[0] for result in results)
    assert print_schema(parse_graphql_schema(app.graphql_schema)) == print_schema(
        build_schema(app.graphql_schema)
    )


def test_a_caller_can_change_its_graphql_schema() -> None:
    sdl = _sdl()
    changed = parse_graphql_schema(sdl)
    assert changed.query_type is not None
    node = changed.query_type.fields["node"]
    node.description = "changed"
    node.args["id"].description = "changed"
    del node.args["kind"]
    del changed.query_type.fields["search"]
    changed.type_map["Order"].description = "changed"
    del changed.type_map["Ticket"]

    assert print_schema(parse_graphql_schema(sdl)) == print_schema(build_schema(sdl))


def test_a_graphql_schema_over_the_cache_limit_is_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdl = _sdl()
    build = MagicMock(wraps=build_schema)
    monkeypatch.setattr(graphql_tool, "build_schema", build)
    monkeypatch.setattr(
        graphql_tool,
        "deep_getsizeof",
        lambda _: graphql_tool._MAX_CACHED_SCHEMA_BYTES + 1,
    )

    for _ in range(2):
        parse_graphql_schema(sdl)

    assert build.call_count == 2


def test_the_graphql_cache_counts_the_memory_and_not_the_text() -> None:
    dense = "type Query {" + " ".join(f"f{i}:Int" for i in range(1000)) + "}"
    sparse = f'type Query {{ "{"x" * len(dense)}" f: Int }}'

    dense_bytes, sparse_bytes = (
        graphql_tool.deep_getsizeof(build_schema(sdl)) for sdl in (dense, sparse)
    )

    assert dense_bytes > 10 * sparse_bytes
