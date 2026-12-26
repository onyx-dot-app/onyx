from functools import partial

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from graphql import build_client_schema, get_introspection_query

from onyx.db.seeding.local_providers import (
    PROVIDERS,
    build_provider_app,
    openapi_spec,
    provider_url,
)

_BASE = "http://127.0.0.1:8123"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "index", range(17), ids=[provider.slug for provider in PROVIDERS]
)
async def test_provider_discovery_and_search(index: int) -> None:
    app = build_provider_app()
    provider = PROVIDERS[index]
    url = provider_url(_BASE, index)
    first = provider.records[0]
    cases = [
        ("", [record.model_dump() for record in provider.records]),
        (first.id.lower(), [first.model_dump()]),
        ("no-such-record", []),
    ]

    http_client = partial(
        httpx2.AsyncClient, transport=httpx2.ASGITransport(app), timeout=5
    )

    async with app.router.lifespan_context(app):
        if provider.shape == "mcp_server":
            transport = StreamableHttpTransport(url, httpx_client_factory=http_client)
            async with Client(transport) as client:
                (tool,) = await client.list_tools()
                assert tool.name == f"search_{provider.slug}"
                assert tool.annotations and tool.annotations.read_only_hint
                for query, expected in cases:
                    result = await client.call_tool(tool.name, {"query": query})
                    assert result.structured_content == {"result": expected}
            return

        async with http_client() as http:
            if provider.shape == "graphql":
                discovery = await http.post(
                    url, json={"query": get_introspection_query()}
                )
                schema = build_client_schema(discovery.json()["data"])
                assert schema.mutation_type is None
                for query, expected in cases:
                    response = await http.post(
                        url,
                        json={
                            "query": "query Search($q:String){ records(query:$q){id title detail} }",
                            "operationName": "Search",
                            "variables": {"q": query},
                        },
                    )
                    assert response.json() == {"data": {"records": expected}}
            else:
                spec = (await http.get(url)).json()
                assert spec == openapi_spec(_BASE, index)
                assert set(spec["paths"]["/records"]) == {"get"}
                endpoint = spec["servers"][0]["url"] + "/records"
                for query, expected in cases:
                    response = await http.get(endpoint, params={"query": query})
                    assert response.json() == expected
                assert (await http.post(endpoint)).status_code == 405
