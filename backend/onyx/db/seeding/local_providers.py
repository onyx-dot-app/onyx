"""Read-only integration examples served by the local development stack."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.openapi.utils import get_openapi
from fastmcp import FastMCP
from graphql import build_schema, graphql_sync
from mcp.types import ToolAnnotations

from onyx.db.seeding.models import LocalGraphQLRequest, Provider, Record, Shape


def _provider(
    name: str, description: str, shape: Shape, *rows: tuple[str, str, str]
) -> Provider:
    return Provider(
        name=name,
        description=description,
        shape=shape,
        records=tuple(
            Record(id=key, title=title, detail=detail) for key, title, detail in rows
        ),
    )


PROVIDERS = (
    _provider(
        "Atlas issues",
        "Search issues, milestones, and release dates.",
        "mcp_server",
        (
            "ATL-412",
            "Restore keyboard navigation",
            "In review · Mira Chen · Search 2.4 · ships 2027-01-14",
        ),
        (
            "ATL-418",
            "Add CSV export to dashboards",
            "Planned · Leo Park · Analytics 3.0 · ships 2027-02-03",
        ),
    ),
    _provider(
        "Studio files",
        "Browse designs and review comments.",
        "mcp_server",
        (
            "F-81",
            "Mobile search / results.fig",
            "Revision 12 · Mira requested a clearer empty state.",
        ),
        (
            "F-94",
            "Dashboard filter prototypes.fig",
            "Revision 7 · Approved by Leo for implementation.",
        ),
    ),
    _provider(
        "Field notes",
        "Find interview recordings and transcripts.",
        "mcp_server",
        (
            "INT-07",
            "Interview with a team lead",
            "08:23 · I need to compare the same dashboard across regions.",
        ),
        (
            "INT-12",
            "Interview with a support agent",
            "12:10 · I use keyboard shortcuts to search for tickets.",
        ),
    ),
    _provider(
        "Northwind CRM",
        "Look up accounts, contacts, and sales opportunities.",
        "openapi",
        (
            "AC-318",
            "Cedar Manufacturing",
            "Jordan Bell · 85 seats · $24,000 renewal in negotiation",
        ),
        (
            "AC-652",
            "Summit Logistics",
            "Casey Vega · 140 seats · $38,400 expansion proposal sent",
        ),
    ),
    _provider(
        "Payroll",
        "View payslips and tax forms.",
        "graphql",
        (
            "PAY-012",
            "December 2026 payslip",
            "Paid Dec 15 · 80 hours · USD 3,200 gross · USD 2,460 net",
        ),
        ("TAX-025", "2025 W-2", "Issued Jan 22, 2026 · Box 1 wages USD 75,400"),
    ),
    _provider(
        "Contracts",
        "Read signed agreements.",
        "mcp_server",
        (
            "MSA-82",
            "Cedar Manufacturing service agreement",
            "Signed 2026-03-10 · 12 months · 30 days notice",
        ),
        (
            "DPA-19",
            "Summit Logistics data processing agreement",
            "Signed 2026-09-04 · US data residency",
        ),
    ),
    _provider(
        "Drive search",
        "Search shared workspaces.",
        "mcp_server",
        (
            "DOC-772",
            "Support escalation handbook",
            "Shared drive / Support / Operations · revised Dec 2",
        ),
        (
            "DOC-808",
            "Quarterly sales plan",
            "Shared drive / Sales / FY27 · revised Dec 10",
        ),
    ),
    _provider(
        "Help desk",
        "Find tickets by customer.",
        "openapi",
        (
            "HD-387",
            "Cedar Manufacturing · Export timed out",
            "Open · High priority · Assigned to Mira Chen",
        ),
        (
            "HD-402",
            "Summit Logistics · Reset SSO mapping",
            "Resolved · Normal priority · Updated the email claim",
        ),
    ),
    _provider(
        "Analytics",
        "Read workspace dashboards.",
        "openapi",
        ("DASH-18", "Search adoption", "Last 7 days · 1,240 weekly users · up 8%"),
        (
            "DASH-55",
            "Support performance",
            "Last 7 days · median first response 23 minutes · 98% SLA",
        ),
    ),
    _provider(
        "Weather",
        "Check regional forecasts.",
        "openapi",
        ("SEA", "Seattle, WA", "Friday · 9°C · light rain · wind 14 km/h SW"),
        ("LIS", "Lisbon, Portugal", "Friday · 15°C · clear skies · wind 8 km/h N"),
    ),
    _provider(
        "Calendar",
        "List upcoming meetings.",
        "mcp_server",
        (
            "EV-13",
            "Search release review",
            "2027-01-08 17:00 UTC · 30 minutes · Mira Chen and Leo Park",
        ),
        (
            "EV-22",
            "Summit Logistics kickoff",
            "2027-01-11 15:00 UTC · 60 minutes · Room Willow",
        ),
    ),
    _provider(
        "Mail archive",
        "Search team mailboxes.",
        "openapi",
        (
            "MSG-77",
            "Re: Summit kickoff agenda",
            "From Casey Vega · Please add SSO migration to the January kickoff.",
        ),
        (
            "MSG-80",
            "Cedar renewal update",
            "From Jordan Bell · Procurement will review the proposal on Monday.",
        ),
    ),
    _provider(
        "Roadmap",
        "Compare feature requests.",
        "graphql",
        (
            "REQ-41",
            "CSV export",
            "48 votes · planned for Q1 · requested by Cedar Manufacturing",
        ),
        (
            "REQ-55",
            "Saved dashboard filters",
            "32 votes · design review · requested by Summit Logistics",
        ),
    ),
    _provider(
        "Directory",
        "Find teammates by office.",
        "mcp_server",
        ("EMP-14", "Mira Chen", "Seattle · Search engineering · mira@example.test"),
        ("EMP-29", "Leo Park", "Lisbon · Product design · leo@example.test"),
    ),
    _provider(
        "Release registry",
        "List package versions.",
        "graphql",
        (
            "PKG-207",
            "search-sdk 2.4.0-rc.1",
            "Preview · 2026-12-15 · adds keyboard shortcuts",
        ),
        (
            "PKG-202",
            "search-sdk 2.3.3",
            "Stable · 2026-11-28 · fixes a pagination error",
        ),
    ),
    _provider(
        "Knowledge base",
        "Find approved answers.",
        "mcp_server",
        (
            "KB-84",
            "How do I reset an SSO mapping?",
            "Approved by IT · Open Identity settings and refresh the email claim.",
        ),
        (
            "KB-91",
            "Why did my CSV export time out?",
            "Approved by Support · Limit the report to one month and export again.",
        ),
    ),
    _provider(
        "Public holidays",
        "Find local office closures.",
        "openapi",
        (
            "US-2027-01",
            "Seattle · New Year’s Day",
            "2027-01-01 · Office closed all day",
        ),
        ("PT-2027-04", "Lisbon · Freedom Day", "2027-04-25 · Office closed all day"),
    ),
)

GRAPHQL_SCHEMA = """
type Record { id: ID!, title: String!, detail: String! }
type Query {
    "Search records by ID, title or detail. Omit the query to list all records."
    records(query: String): [Record!]!
}
"""
_GRAPHQL = build_schema(GRAPHQL_SCHEMA)
_ENDPOINTS = {"graphql": "graphql", "openapi": "openapi.json", "mcp_server": "mcp"}


def provider_url(base_url: str, index: int) -> str:
    return f"{base_url.rstrip('/')}/{index}/{_ENDPOINTS[PROVIDERS[index].shape]}"


def _rest_app(provider: Provider) -> FastAPI:
    app = FastAPI(openapi_url=None)
    app.get(
        "/records",
        operation_id=f"search_{provider.slug}",
        description=provider.description,
    )(provider.search)
    return app


def openapi_spec(base_url: str, index: int) -> dict[str, Any]:
    provider = PROVIDERS[index]
    return get_openapi(
        title=provider.name,
        version="1.0.0",
        description=provider.description,
        servers=[{"url": f"{base_url.rstrip('/')}/{index}"}],
        routes=_rest_app(provider).routes,
    )


def _graphql_app(provider: Provider) -> FastAPI:
    app = FastAPI(openapi_url=None)

    @app.post("/graphql")
    def execute(body: LocalGraphQLRequest) -> dict[str, Any]:
        result = graphql_sync(
            _GRAPHQL,
            body.query,
            root_value={
                "records": lambda _info, query=None: provider.search(query or "")
            },
            variable_values=body.variables,
            operation_name=body.operation_name,
        )
        return dict(result.formatted)

    return app


def _openapi_app(index: int) -> FastAPI:
    app = _rest_app(PROVIDERS[index])

    @app.get("/openapi.json")
    def schema(request: Request) -> dict[str, Any]:
        return openapi_spec(str(request.base_url), index)

    return app


def build_provider_app() -> FastAPI:
    """Mount each service at its catalog index and close all MCP sessions on shutdown."""
    servers = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            for server in servers:
                await stack.enter_async_context(server.lifespan(server))
            yield

    app = FastAPI(openapi_url=None, lifespan=lifespan)
    for index, provider in enumerate(PROVIDERS):
        path = f"/{index}"
        if provider.shape == "mcp_server":
            mcp = FastMCP(provider.name)
            mcp.tool(
                provider.search,
                name=f"search_{provider.slug}",
                description=provider.description,
                annotations=ToolAnnotations(
                    read_only_hint=True, idempotent_hint=True, open_world_hint=False
                ),
            )
            server = mcp.http_app(path="/mcp", stateless_http=True)
            servers.append(server)
            app.mount(path, server)
        elif provider.shape == "openapi":
            app.mount(path, _openapi_app(index))
        else:
            app.mount(path, _graphql_app(provider))
    return app
