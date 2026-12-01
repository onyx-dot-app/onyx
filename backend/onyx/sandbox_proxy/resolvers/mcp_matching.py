"""Shared request attribution for integration endpoints.

MCP servers and OpenAPI and GraphQL integrations use these helpers. The
credential resolver and the approval evaluator must agree, exactly, on which
enabled integration endpoint (if any) a sandbox request belongs to — otherwise a
request could be gated as one server but injected with another's credentials, or
gated by one layer and not the other. Both import these pure primitives so the
attribution is defined once.
"""

from __future__ import annotations

import posixpath
from urllib.parse import unquote, urlparse

from mitmproxy import http
from pydantic import BaseModel, ConfigDict

from onyx.db.enums import ExternalAppType, IntegrationKind
from onyx.external_apps.matching.engine import url_matches_patterns
from onyx.integrations.models import ApiShape
from onyx.utils.logger import setup_logger

logger = setup_logger()

_SCHEME_DEFAULT_PORTS = {"http": 80, "https": 443}


class AmbiguousMCPTargetError(Exception):
    """Two configured servers claim the same endpoint at the same prefix depth —
    attribution is arbitrary, so consumers must fail closed."""

    def __init__(self, host: str, path: str, server_ids: list[int]) -> None:
        self.server_ids = server_ids
        super().__init__(
            f"request path {path!r} on MCP host {host} matches "
            f"{len(server_ids)} MCP servers ({server_ids}) at the same "
            "endpoint; attribution is ambiguous"
        )


class CraftMCPTarget(BaseModel):
    """One enabled server's parsed `server_url`, ready for matching."""

    model_config = {"frozen": True}

    server_id: int
    scheme: str
    host: str
    port: int
    path_prefix: str  # no trailing slash; "" claims the whole host


class IntegrationMatchTarget(BaseModel):
    """What the proxy needs to find the integrations a request can be for,
    with no query. ``endpoint`` is the server URL of an MCP server, the base
    URL of an OpenAPI spec, or the endpoint of a GraphQL app (``graphql``).
    ``url_regexes`` are the URL patterns of a preset or URL-pattern app.
    ``load_error`` tells that the stored settings could not be read; such a
    target blocks each request of a user who can use it."""

    model_config = ConfigDict(frozen=True)

    integration_id: int
    kind: IntegrationKind
    endpoint: CraftMCPTarget | None = None
    graphql: bool = False
    app_type: ExternalAppType | None = None
    url_regexes: tuple[str, ...] = ()
    load_error: str | None = None

    @property
    def api_shape(self) -> ApiShape | None:
        """None for an MCP server."""
        if self.kind is not IntegrationKind.API:
            return None
        if self.endpoint is not None:
            return ApiShape.GRAPHQL if self.graphql else ApiShape.OPENAPI
        if self.app_type is None:
            return ApiShape.PRESET
        return ApiShape.of_external_app(self.app_type)


def may_match(target: IntegrationMatchTarget, request: http.Request) -> bool:
    """The host of an endpoint or the URL patterns of an app. The kind
    handler then checks the path and finds the actions."""
    if target.load_error is not None:
        return True
    if target.endpoint is not None:
        return bool(
            host_targets((target.endpoint,), request.scheme, request.host, request.port)
        )
    return url_matches_patterns(request.url, target.url_regexes)


def parse_target(server_id: int, server_url: str) -> CraftMCPTarget | None:
    parsed = urlparse(server_url)
    scheme = (parsed.scheme or "").lower()
    # `is None`, not falsy: an explicit `:0` must stay 0, not become 80/443.
    port = parsed.port if parsed.port is not None else _SCHEME_DEFAULT_PORTS.get(scheme)
    if not scheme or not parsed.hostname or port is None:
        logger.warning(
            "integration %s has an unusable endpoint URL; "
            "it will not be reachable from sandboxes",
            server_id,
        )
        return None
    return CraftMCPTarget(
        server_id=server_id,
        scheme=scheme,
        host=parsed.hostname.lower(),
        port=port,
        # Normalized as the request path is, so an encoded prefix still matches.
        path_prefix=(
            normalized_request_path(parsed.path).rstrip("/") if parsed.path else ""
        ),
    )


def normalized_request_path(raw_path: str) -> str:
    """Percent-decode and collapse `.`/`..` so prefix matching can't be escaped
    by traversal (`/mcp/../admin`) the upstream would resolve to another path."""
    path = unquote(raw_path.split("?", 1)[0].split("#", 1)[0])
    return posixpath.normpath(path)


def path_within_prefix(request_path: str, path_prefix: str) -> bool:
    if not path_prefix:
        return True
    return request_path == path_prefix or request_path.startswith(path_prefix + "/")


def host_targets(
    targets: tuple[CraftMCPTarget, ...], scheme: str, host: str, port: int
) -> list[CraftMCPTarget]:
    """Scheme must match so an HTTPS server's bearer is never injected onto a
    plaintext request to the same host:port."""
    scheme = scheme.lower()
    host = host.lower()
    return [
        t for t in targets if t.scheme == scheme and t.host == host and t.port == port
    ]


def match_request(
    targets: tuple[CraftMCPTarget, ...], request: http.Request
) -> CraftMCPTarget | None:
    """The integration endpoint owning ``request``, or ``None`` — the single attribution
    the gate evaluator and the credential resolver both key off.

    Longest configured path prefix wins when endpoints share a host. Raises
    ``AmbiguousMCPTargetError`` on a tie at the longest prefix — picking one
    would gate as (or inject credentials of) an arbitrary server.
    """
    path = normalized_request_path(request.path or "")
    candidates = [
        t
        for t in host_targets(targets, request.scheme, request.host, request.port)
        if path_within_prefix(path, t.path_prefix)
    ]
    if not candidates:
        return None
    longest = max(len(t.path_prefix) for t in candidates)
    winners = [t for t in candidates if len(t.path_prefix) == longest]
    if len(winners) > 1:
        raise AmbiguousMCPTargetError(
            request.host, path, sorted(w.server_id for w in winners)
        )
    return winners[0]
