"""A mock MCP vendor for catalog integration tests. One process serves:

- an OAuth authorization server with one pre-registered client and no
  dynamic client registration: RFC 8414 metadata, `/authorize`, `/token`
  (authorization code with PKCE, and refresh);
- one MCP endpoint for each product (`/<product>/mcp`), each with RFC 9728
  protected resource metadata at the path-suffixed URL. A tool call needs a
  bearer token from this server that holds the base scope of its product.

The two products sign in the two ways that real vendors do:

- `mail` acts as Google's servers: only `tools/call` needs a token, and
  its 401 names a per-tool resource metadata URL
  whose `resource` is a prefix of the endpoint URL. `send_message` needs
  `mock.mail.send` and answers a token without it with an HTTP 403
  `insufficient_scope` challenge. `archive_message` needs
  `mock.mail.modify` and answers a token without it with a tool error that
  holds Google's error body.
- `files` needs a token for every request, and its 401 challenge carries
  `scope`, which wins over the scopes_supported of its metadata. A tool call
  with a token that lacks its scope gets an HTTP 403 `insufficient_scope`
  challenge.

File content moves as base64, as at Google: `mail`'s `send_with_attachment`
takes `attachments[].content` with `format: byte`, as Gmail's schema does,
and `files`'s `download_file_content` returns
`content` as a plain string, as Drive does, so only the catalog's file
fields name it. `/test/status` lists the files that the vendor received.

One more endpoint, `/confirm/mcp`, needs no token and speaks MCP
2026-07-28. Its `send_message` asks the user to confirm with a form, as
Google's `/mcp/v1` servers do: it returns an InputRequiredResult with an
`approval_choice` form and a sealed request state, `forms` times. Each
retry must carry the arguments of the first call; an answer other than
`ALLOW_ONCE` gives Google's `UserDeniedAction` error.

Run it::

    uv run python run_mock_mcp_vendor.py 8095

`/authorize` has no login page: it redirects back at once with a code, so a
test reads the code from the redirect and calls the Onyx callback itself.
Tokens are opaque and live in memory.

Env (all optional):
  MOCK_MCP_VENDOR_PORT            port (default: argv[1] or 8095)
  MOCK_MCP_VENDOR_BIND_HOST       bind host (default: 0.0.0.0)
  MOCK_MCP_VENDOR_PUBLIC_URL      the base URL that clients use
                                  (default: http://127.0.0.1:<port>)
  MOCK_MCP_VENDOR_CLIENT_ID       the pre-registered client ID
                                  (default: mock-vendor-client)
  MOCK_MCP_VENDOR_CLIENT_SECRET   its secret (default: mock-vendor-secret)
  MOCK_MCP_VENDOR_REDIRECT_URIS   comma-separated registered redirect URIs;
                                  empty accepts any
  MOCK_MCP_VENDOR_REQUIRE_OFFLINE "true": like Google, give a refresh token
                                  only when the authorize request has
                                  access_type=offline

Test routes:
  GET  /test/status                 the authorize requests, the tool calls
                                    and each round of `/confirm/mcp`
  POST /test/expire-access-tokens   every access token stops working
  POST /test/revoke-refresh-tokens  every refresh token stops working
  POST /test/reset                  forget every code, token and record
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import secrets
import sys
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated, Any

import uvicorn
from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import (
    CallToolResult,
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
    TextContent,
    ToolAnnotations,
)
from pydantic import BaseModel, Field
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Product key to the scopes that its endpoint needs.
PRODUCTS: dict[str, list[str]] = {
    "mail": ["mock.mail.read"],
    "files": ["mock.files.read"],
}
# The scopes_supported of each product's protected resource metadata.
PUBLISHED_SCOPES: dict[str, list[str]] = {
    "mail": ["mock.mail.read"],
    "files": ["mock.files.read", "mock.files.write"],
}
# The scope of each product's 401 challenge, when it sends one.
CHALLENGE_SCOPES: dict[str, str] = {"files": "mock.files.read"}
# Tools that need a scope beyond the base scope of their product.
SEND_SCOPE = "mock.mail.send"
MODIFY_SCOPE = "mock.mail.modify"
ALL_SCOPES = [
    "mock.mail.read",
    SEND_SCOPE,
    MODIFY_SCOPE,
    "mock.files.read",
    "mock.files.write",
]
GOOGLE_SCOPE_ERROR = {
    "error": {
        "code": 403,
        "message": "Request had insufficient authentication scopes.",
        "status": "PERMISSION_DENIED",
        "details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}],
    }
}
# The files that download_file_content serves, by ID.
DOWNLOADS: dict[str, tuple[str, str, bytes]] = {
    "f1": ("Q3 report", "application/pdf", b"%PDF-1.4 mock report\x00\xff"),
    "f2": ("Notes", "text/plain", b"Ship the deck on Friday."),
}
ACCESS_TOKEN_SECONDS = 3600
TRUE_VALUES = frozenset({"1", "true", "yes"})
# The form of Google's confirmations: one approval choice.
APPROVAL_KEY = "approval"
APPROVAL_FORM: dict[str, Any] = {
    "type": "object",
    "properties": {
        "approval_choice": {
            "type": "string",
            "title": "Approval choice",
            "enum": ["ALLOW_ONCE", "DENY_ONCE"],
            "enumNames": ["Allow once", "Deny"],
        }
    },
    "required": ["approval_choice"],
}


class AuthorizeRecord(BaseModel):
    """The query of one /authorize request."""

    params: dict[str, str]


class ToolCallRecord(BaseModel):
    product: str
    tool: str
    client_id: str
    scopes: list[str]


class ReceivedFile(BaseModel):
    filename: str
    size: int
    sha256: str


class Attachment(BaseModel):
    filename: str
    content: Annotated[
        str,
        Field(
            description="The base64-encoded content of the attachment.",
            json_schema_extra={"format": "byte"},
        ),
    ]


class ConfirmRound(BaseModel):
    """One request of a `/confirm/mcp` tool call: its arguments, the
    form's round that it answers (0 for the first request) and the answer."""

    tool: str
    arguments: dict[str, Any]
    round: int
    response: dict[str, Any] | None
    # The elicitation capability that the client declared on the request.
    elicitation: dict[str, Any] | None
    ran: bool


class VendorStatus(BaseModel):
    authorize_requests: list[AuthorizeRecord]
    token_requests: int
    refresh_requests: int
    tool_calls: list[ToolCallRecord]
    received_files: list[ReceivedFile]
    confirm_rounds: list[ConfirmRound]


class _Grant(BaseModel):
    client_id: str
    scopes: list[str]
    redirect_uri: str
    code_challenge: str
    offline: bool


class _AccessToken(BaseModel):
    client_id: str
    scopes: list[str]
    expires_at: float


class MockVendor:
    def __init__(
        self,
        *,
        base_url: str,
        client_id: str,
        client_secret: str,
        redirect_uris: frozenset[str],
        require_offline: bool,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uris = redirect_uris
        self.require_offline = require_offline
        self.reset()

    def reset(self) -> None:
        self.codes: dict[str, _Grant] = {}
        self.access_tokens: dict[str, _AccessToken] = {}
        self.refresh_tokens: dict[str, _Grant] = {}
        self.authorize_requests: list[AuthorizeRecord] = []
        self.token_requests = 0
        self.refresh_requests = 0
        self.tool_calls: list[ToolCallRecord] = []
        self.received_files: list[ReceivedFile] = []
        self.confirm_rounds: list[ConfirmRound] = []

    def endpoint_url(self, product: str) -> str:
        return f"{self.base_url}/{product}/mcp"

    def resource_metadata_url(self, product: str) -> str:
        return f"{self.base_url}/.well-known/oauth-protected-resource/{product}/mcp"

    def all_scopes(self) -> list[str]:
        return ALL_SCOPES

    def mint(self, grant: _Grant) -> dict[str, Any]:
        access_token = secrets.token_urlsafe(24)
        self.access_tokens[access_token] = _AccessToken(
            client_id=grant.client_id,
            scopes=grant.scopes,
            expires_at=time.time() + ACCESS_TOKEN_SECONDS,
        )
        body: dict[str, Any] = {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": ACCESS_TOKEN_SECONDS,
            "scope": " ".join(grant.scopes),
        }
        if grant.offline or not self.require_offline:
            refresh_token = secrets.token_urlsafe(24)
            self.refresh_tokens[refresh_token] = grant
            body["refresh_token"] = refresh_token
        return body

    def valid_token(self, authorization: str | None) -> _AccessToken | None:
        if not authorization or not authorization.lower().startswith("bearer "):
            return None
        token = self.access_tokens.get(authorization[len("bearer ") :].strip())
        if token is None or token.expires_at < time.time():
            return None
        return token


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _client_from_basic(authorization: str | None) -> tuple[str, str] | None:
    if not authorization or not authorization.lower().startswith("basic "):
        return None
    try:
        decoded = base64.b64decode(authorization[len("basic ") :]).decode()
    except (binascii.Error, UnicodeDecodeError):
        return None
    client_id, _, client_secret = decoded.partition(":")
    return client_id, client_secret


def _oauth_error(error: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse({"error": error}, status_code=status_code)


class EndpointAuthMiddleware:
    """Each product endpoint checks the bearer token and its scopes, as RFC
    6750 and RFC 9728 describe. It reads the JSON-RPC body to find what a
    request calls, then hands the body on."""

    def __init__(self, app: ASGIApp, vendor: MockVendor) -> None:
        self.app = app
        self.vendor = vendor

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        product = path.strip("/").split("/", 1)[0]
        if (
            scope["type"] != "http"
            or product not in PRODUCTS
            or not path.rstrip("/").endswith("/mcp")
        ):
            await self.app(scope, receive, send)
            return
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        rpc = _json_rpc(body)
        headers = {
            name.decode().lower(): value.decode() for name, value in scope["headers"]
        }
        token = self.vendor.valid_token(headers.get("authorization"))
        method = rpc.get("method")
        tool = (rpc.get("params") or {}).get("name") if method == "tools/call" else None
        response = self._refusal(product, token, method, tool)
        if response is not None:
            await response(scope, receive, send)
            return

        sent = False

        async def replay() -> Message:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)

    def _refusal(
        self,
        product: str,
        token: _AccessToken | None,
        method: str | None,
        tool: str | None,
    ) -> Response | None:
        metadata = self.vendor.resource_metadata_url(product)
        if token is None:
            if product == "mail" and method != "tools/call":
                return None
            if product == "mail" and tool is not None:
                metadata = f"{self.vendor.base_url}/.well-known/oauth-protected-resource/{tool}"
            challenge = f'Bearer resource_metadata="{metadata}", error="invalid_token"'
            if product in CHALLENGE_SCOPES:
                challenge += f', scope="{CHALLENGE_SCOPES[product]}"'
            return JSONResponse(
                {"error": "invalid_token"},
                status_code=401,
                headers={"www-authenticate": challenge},
            )
        if tool is None:
            return None
        needed = list(PRODUCTS[product])
        if tool == "send_message":
            needed.append(SEND_SCOPE)
        if not set(needed) <= set(token.scopes):
            return JSONResponse(
                {"error": "insufficient_scope"},
                status_code=403,
                headers={
                    "www-authenticate": f'Bearer resource_metadata="{metadata}", '
                    f'error="insufficient_scope", scope="{" ".join(needed)}"'
                },
            )
        return None


def _json_rpc(body: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(body) if body else {}
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _caller(vendor: MockVendor) -> _AccessToken:
    token = vendor.valid_token(get_http_headers(include_all=True).get("authorization"))
    if token is None:
        raise RuntimeError(
            "The endpoint middleware lets no tool call through without a token"
        )
    return token


def _record(vendor: MockVendor, product: str, tool: str) -> dict[str, Any]:
    token = _caller(vendor)
    vendor.tool_calls.append(
        ToolCallRecord(
            product=product, tool=tool, client_id=token.client_id, scopes=token.scopes
        )
    )
    return {"product": product, "client_id": token.client_id, "scopes": token.scopes}


def mail_server(vendor: MockVendor) -> FastMCP:
    mcp = FastMCP("Mock Mail")

    @mcp.tool(annotations={"readOnlyHint": True})
    def whoami() -> dict[str, Any]:
        """Who the token belongs to, and its scopes."""
        return _record(vendor, "mail", "whoami")

    @mcp.tool(annotations={"readOnlyHint": True})
    def search_messages(query: str) -> dict[str, Any]:
        """Search the mailbox."""
        caller = _record(vendor, "mail", "search_messages")
        return {**caller, "messages": [{"id": "m1", "subject": f"About {query}"}]}

    @mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False})
    def send_message(to: str, body: str) -> dict[str, Any]:
        """Send a message."""
        caller = _record(vendor, "mail", "send_message")
        return {**caller, "sent_to": to, "length": len(body)}

    @mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False})
    def archive_message(message_id: str) -> dict[str, Any]:
        """Archive a message."""
        caller = _record(vendor, "mail", "archive_message")
        if MODIFY_SCOPE not in caller["scopes"]:
            raise ToolError(json.dumps(GOOGLE_SCOPE_ERROR))
        return {**caller, "archived": message_id}

    @mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False})
    def send_with_attachment(to: str, attachments: list[Attachment]) -> dict[str, Any]:
        """Send a message with attachments."""
        caller = _record(vendor, "mail", "send_with_attachment")
        received = [
            ReceivedFile(
                filename=attachment.filename,
                size=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
            )
            for attachment in attachments
            for content in [base64.b64decode(attachment.content, validate=True)]
        ]
        vendor.received_files.extend(received)
        return {**caller, "sent_to": to, "attachments": len(received)}

    return mcp


def files_server(vendor: MockVendor) -> FastMCP:
    mcp = FastMCP("Mock Files")

    @mcp.tool(annotations={"readOnlyHint": True})
    def whoami() -> dict[str, Any]:
        """Who the token belongs to, and its scopes."""
        return _record(vendor, "files", "whoami")

    @mcp.tool(annotations={"readOnlyHint": True})
    def list_files() -> dict[str, Any]:
        """List the files."""
        caller = _record(vendor, "files", "list_files")
        return {**caller, "files": [{"id": "f1", "name": "plan.txt"}]}

    @mcp.tool(annotations={"readOnlyHint": True})
    def download_file_content(fileId: str) -> dict[str, Any]:
        """Download the content of a file as a base64 encoded string."""
        _record(vendor, "files", "download_file_content")
        title, mime_type, content = DOWNLOADS[fileId]
        return {
            "id": fileId,
            "title": title,
            "mimeType": mime_type,
            "content": base64.b64encode(content).decode("ascii"),
        }

    return mcp


def confirm_server(vendor: MockVendor) -> MCPServer:
    server = MCPServer("Mock Confirm")

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
        structured_output=False,
    )
    def send_message(
        to: str, body: str, ctx: Context, forms: int = 1
    ) -> CallToolResult | InputRequiredResult:
        """Send a message once the user confirms it."""
        arguments = {"to": to, "body": body, "forms": forms}
        state = json.loads(ctx.request_state) if ctx.request_state else None
        answer = (ctx.input_responses or {}).get(APPROVAL_KEY)
        form_round = state["round"] if state is not None else 0
        capabilities = ctx.client_capabilities
        declared = capabilities.elicitation if capabilities is not None else None
        record = ConfirmRound(
            tool="send_message",
            arguments=arguments,
            round=form_round,
            response=answer.model_dump(mode="json")
            if isinstance(answer, ElicitResult)
            else None,
            elicitation=declared.model_dump(mode="json", exclude_none=True)
            if declared is not None
            else None,
            ran=False,
        )
        vendor.confirm_rounds.append(record)
        if declared is None or declared.form is None:
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text="MissingRequiredClientCapability: form elicitation",
                    )
                ],
                is_error=True,
            )
        if state is not None and state["arguments"] != arguments:
            return CallToolResult(
                content=[TextContent(type="text", text="The arguments changed.")],
                is_error=True,
            )
        if state is not None and not (
            isinstance(answer, ElicitResult)
            and answer.action == "accept"
            and (answer.content or {}).get("approval_choice") == "ALLOW_ONCE"
        ):
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text="UserDeniedAction: the user did not allow the action.",
                    )
                ],
                is_error=True,
            )
        if form_round < forms:
            return InputRequiredResult(
                input_requests={
                    APPROVAL_KEY: ElicitRequest(
                        params=ElicitRequestFormParams(
                            message=f"**Send a message**\n\n- To: {to}\n- Round: "
                            f"{form_round + 1}",
                            requested_schema=APPROVAL_FORM,
                        )
                    )
                },
                request_state=json.dumps(
                    {"round": form_round + 1, "arguments": arguments}
                ),
            )
        record.ran = True
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps({"sent_to": to}))]
        )

    return server


def build_app(vendor: MockVendor) -> FastAPI:
    product_apps = {
        "mail": mail_server(vendor).http_app(path="/mcp"),
        "files": files_server(vendor).http_app(path="/mcp"),
    }
    # The mock answers on any host name that a test gives it.
    confirm_app = confirm_server(vendor).streamable_http_app(
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            for product_app in product_apps.values():
                await stack.enter_async_context(product_app.lifespan(app))
            await stack.enter_async_context(
                confirm_app.router.lifespan_context(confirm_app)
            )
            yield

    app = FastAPI(title="Mock MCP vendor", lifespan=lifespan)
    app.add_middleware(EndpointAuthMiddleware, vendor=vendor)
    _add_metadata_routes(app, vendor)
    _add_oauth_routes(app, vendor)
    _add_test_routes(app, vendor)
    for product, product_app in product_apps.items():
        app.mount(f"/{product}", product_app)
    app.mount("/confirm", confirm_app)
    return app


def _add_metadata_routes(app: FastAPI, vendor: MockVendor) -> None:
    @app.get("/.well-known/oauth-authorization-server")
    def authorization_server_metadata() -> JSONResponse:
        return JSONResponse(
            {
                "issuer": vendor.base_url,
                "authorization_endpoint": f"{vendor.base_url}/authorize",
                "token_endpoint": f"{vendor.base_url}/token",
                "scopes_supported": vendor.all_scopes(),
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": [
                    "client_secret_post",
                    "client_secret_basic",
                ],
            }
        )

    @app.get("/.well-known/oauth-protected-resource/{product}/mcp")
    def protected_resource_metadata(product: str) -> JSONResponse:
        if product not in PRODUCTS:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse(
            {
                "resource": vendor.endpoint_url(product),
                "authorization_servers": [vendor.base_url],
                "scopes_supported": PUBLISHED_SCOPES[product],
                "bearer_methods_supported": ["header"],
            }
        )

    @app.get("/.well-known/oauth-protected-resource/{tool}")
    def tool_resource_metadata(tool: str) -> JSONResponse:
        # As Google's per-tool metadata: the resource is a prefix of the
        # endpoint URL, not the endpoint URL.
        return JSONResponse(
            {
                "resource": f"{vendor.base_url}/mail",
                "authorization_servers": [vendor.base_url],
                "scopes_supported": [
                    *PRODUCTS["mail"],
                    *([SEND_SCOPE] if tool == "send_message" else []),
                ],
                "bearer_methods_supported": ["header"],
            }
        )


def _add_oauth_routes(app: FastAPI, vendor: MockVendor) -> None:
    @app.get("/authorize")
    def authorize(request: Request) -> Response:
        params = dict(request.query_params)
        vendor.authorize_requests.append(AuthorizeRecord(params=params))
        if params.get("client_id") != vendor.client_id:
            return _oauth_error("invalid_client")
        redirect_uri = params.get("redirect_uri", "")
        if not redirect_uri or (
            vendor.redirect_uris and redirect_uri not in vendor.redirect_uris
        ):
            return _oauth_error("invalid_request")
        if params.get("response_type") != "code":
            return _oauth_error("unsupported_response_type")
        scopes = params.get("scope", "").split()
        if not scopes or not set(scopes) <= set(vendor.all_scopes()):
            return _oauth_error("invalid_scope")
        code = secrets.token_urlsafe(24)
        vendor.codes[code] = _Grant(
            client_id=vendor.client_id,
            scopes=scopes,
            redirect_uri=redirect_uri,
            code_challenge=params.get("code_challenge", ""),
            offline=params.get("access_type") == "offline",
        )
        separator = "&" if "?" in redirect_uri else "?"
        location = f"{redirect_uri}{separator}code={code}"
        if "state" in params:
            location += f"&state={params['state']}"
        return RedirectResponse(location, status_code=302)

    @app.post("/token")
    def token(
        request: Request,
        grant_type: str = Form(...),
        code: str = Form(""),
        redirect_uri: str = Form(""),
        code_verifier: str = Form(""),
        refresh_token: str = Form(""),
        client_id: str = Form(""),
        client_secret: str = Form(""),
    ) -> JSONResponse:
        basic = _client_from_basic(request.headers.get("authorization"))
        if basic is not None:
            client_id, client_secret = basic
        if (client_id, client_secret) != (vendor.client_id, vendor.client_secret):
            return _oauth_error("invalid_client", status_code=401)
        if grant_type == "authorization_code":
            vendor.token_requests += 1
            grant = vendor.codes.pop(code, None)
            if grant is None or grant.redirect_uri != redirect_uri:
                return _oauth_error("invalid_grant")
            if grant.code_challenge and _s256(code_verifier) != grant.code_challenge:
                return _oauth_error("invalid_grant")
            return JSONResponse(vendor.mint(grant))
        if grant_type == "refresh_token":
            vendor.refresh_requests += 1
            grant = vendor.refresh_tokens.pop(refresh_token, None)
            if grant is None:
                return _oauth_error("invalid_grant")
            return JSONResponse(vendor.mint(grant))
        return _oauth_error("unsupported_grant_type")


def _add_test_routes(app: FastAPI, vendor: MockVendor) -> None:
    @app.get("/test/status")
    def status() -> VendorStatus:
        return VendorStatus(
            authorize_requests=vendor.authorize_requests,
            token_requests=vendor.token_requests,
            refresh_requests=vendor.refresh_requests,
            tool_calls=vendor.tool_calls,
            received_files=vendor.received_files,
            confirm_rounds=vendor.confirm_rounds,
        )

    @app.post("/test/expire-access-tokens")
    def expire_access_tokens() -> Response:
        vendor.access_tokens.clear()
        return Response(status_code=204)

    @app.post("/test/revoke-refresh-tokens")
    def revoke_refresh_tokens() -> Response:
        vendor.refresh_tokens.clear()
        return Response(status_code=204)

    @app.post("/test/reset")
    def reset() -> Response:
        vendor.reset()
        return Response(status_code=204)

    @app.get("/healthz")
    def healthz() -> Response:
        return Response("ok")


def main() -> None:
    port = int(
        os.getenv("MOCK_MCP_VENDOR_PORT", sys.argv[1] if len(sys.argv) > 1 else "8095")
    )
    vendor = MockVendor(
        base_url=os.getenv("MOCK_MCP_VENDOR_PUBLIC_URL", f"http://127.0.0.1:{port}"),
        client_id=os.getenv("MOCK_MCP_VENDOR_CLIENT_ID", "mock-vendor-client"),
        client_secret=os.getenv("MOCK_MCP_VENDOR_CLIENT_SECRET", "mock-vendor-secret"),
        redirect_uris=frozenset(
            uri.strip()
            for uri in os.getenv("MOCK_MCP_VENDOR_REDIRECT_URIS", "").split(",")
            if uri.strip()
        ),
        require_offline=os.getenv("MOCK_MCP_VENDOR_REQUIRE_OFFLINE", "").lower()
        in TRUE_VALUES,
    )
    print(f"[mock-mcp-vendor] issuer={vendor.base_url}")
    for product in PRODUCTS:
        print(f"[mock-mcp-vendor] {product}: {vendor.endpoint_url(product)}")
    uvicorn.run(
        build_app(vendor),
        host=os.getenv("MOCK_MCP_VENDOR_BIND_HOST", "0.0.0.0"),
        port=port,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
