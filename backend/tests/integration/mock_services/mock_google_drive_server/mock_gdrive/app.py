"""The mock Google Drive server.

Run it from the mock_google_drive_server directory (one worker: the corpus,
quotas and stats live in the process):

    uvicorn mock_gdrive.app:app --port 9650

Point Onyx at it with patch_onyx.py or ../sitecustomize.py (see README.md).
"""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, Literal
from urllib.parse import parse_qsl

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from .api import ApiRequest, FileAccess, MockGoogleApi
from .auth import (
    RegisteredToken,
    ServiceAccountKeys,
    handle_token_request,
    oauth_credentials,
)
from .batch import handle_batch
from .mcp import mcp_answer
from .responses import MockResponse
from .settings import SCOPE_PREFIX, MockSettings, deep_merge, load_settings_from_env


class TouchRequest(BaseModel):
    count: int = Field(default=10, ge=1)


class TokenRequest(BaseModel):
    token: str = Field(min_length=1)
    email: str
    scopes: list[str] = Field(default_factory=lambda: [SCOPE_PREFIX + "drive.readonly"])
    expired: bool = False


class AccessRequest(BaseModel):
    email: str
    file_ids: list[str]
    access: FileAccess
    # "slow": the wait before each answer.
    delay_ms: int = Field(default=0, ge=0)
    # "flaky": how many calls answer 404 first.
    calls: int = Field(default=1, ge=1)


class MockServer:
    def __init__(self, settings: MockSettings) -> None:
        self.api = MockGoogleApi(settings)
        self.keys = ServiceAccountKeys()


def _server(request: Request) -> MockServer:
    server = request.app.state.server
    if not isinstance(server, MockServer):
        raise RuntimeError("The mock server is not initialized")
    return server


def _to_response(mock: MockResponse) -> Response:
    return Response(content=mock.body, status_code=mock.status, headers=mock.headers)


def _token_uri(request: Request) -> str:
    return f"{str(request.base_url).rstrip('/')}/token"


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.server = MockServer(load_settings_from_env())
    yield


app = FastAPI(title="Mock Google Drive", lifespan=_lifespan)


@app.middleware("http")
async def _track_inflight(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if request.url.path.startswith("/_mock") or request.url.path == "/health":
        return await call_next(request)
    stats = _server(request).api.stats
    stats.http_started()
    try:
        return await call_next(request)
    finally:
        stats.http_finished()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/_mock/stats")
async def get_stats(request: Request) -> dict[str, Any]:
    api = _server(request).api
    return api.stats.snapshot(api.quota.usage(time.monotonic()))


@app.post("/_mock/stats/reset")
async def reset_stats(request: Request) -> dict[str, str]:
    api = _server(request).api
    api.stats.reset()
    api.quota.reset()
    return {"status": "reset"}


@app.get("/_mock/stats/files/{file_id}")
async def file_stats(request: Request, file_id: str) -> dict[str, int]:
    """Successful content reads of one file since the last stats reset: a
    download, an export or a Docs API read."""
    reads = _server(request).api.stats.content_reads_by_file.get(file_id, 0)
    return {"content_reads": reads}


@app.get("/_mock/config")
async def get_config(request: Request) -> dict[str, Any]:
    return _server(request).api.settings.model_dump()


@app.patch("/_mock/config")
async def patch_config(request: Request, patch: dict[str, Any]) -> Response:
    """Changes the quota, latency and fault settings. Use POST /_mock/corpus to
    change the corpus."""
    api = _server(request).api
    if "corpus" in patch:
        return JSONResponse(
            {"detail": "Use POST /_mock/corpus to change the corpus."}, status_code=400
        )
    try:
        settings = MockSettings.model_validate(
            deep_merge(api.settings.model_dump(), patch)
        )
    except ValidationError as e:
        return JSONResponse(
            {
                "detail": e.errors(
                    include_url=False, include_context=False, include_input=False
                )
            },
            status_code=400,
        )
    api.update_settings(settings)
    return JSONResponse(settings.model_dump(mode="json"))


@app.post("/_mock/corpus")
async def regenerate_corpus(request: Request, patch: dict[str, Any]) -> Response:
    """Generates a new corpus from the current corpus settings merged with the
    body. Resets the stats."""
    api = _server(request).api
    merged = deep_merge(api.settings.model_dump(), {"corpus": patch})
    try:
        settings = MockSettings.model_validate(merged)
    except ValidationError as e:
        return JSONResponse(
            {
                "detail": e.errors(
                    include_url=False, include_context=False, include_input=False
                )
            },
            status_code=400,
        )
    api.regenerate(settings)
    return JSONResponse(api.corpus.summary())


@app.get("/_mock/corpus/summary")
async def corpus_summary(request: Request, include_ids: bool = False) -> dict[str, Any]:
    corpus = _server(request).api.corpus
    summary: dict[str, Any] = dict(corpus.summary())
    summary["user_emails"] = list(corpus.users)
    summary["shared_drive_ids"] = list(corpus.drives)
    if include_ids:
        summary["content_file_ids"] = [f.id for f in corpus.content_files()]
    return summary


@app.get("/_mock/corpus/files/{file_id}")
async def describe_file(request: Request, file_id: str) -> Response:
    """A file as the corpus stores it, with who can read it: to explain a
    document an indexing run missed."""
    corpus = _server(request).api.corpus
    file = corpus.files.get(file_id)
    if file is None:
        return JSONResponse({"detail": "No such file"}, status_code=404)
    return JSONResponse(
        {
            "file": file.model_dump(mode="json"),
            "readers": [e for e in corpus.users if corpus.can_read(e, file)],
            "drive_members": sorted(
                corpus.drive_member_emails.get(file.drive_id or "", set())
            ),
        }
    )


@app.get("/_mock/corpus/folders/{folder_id}/content-ids")
async def folder_content_ids(request: Request, folder_id: str) -> Response:
    """The content files under a folder at any depth: what a folder target
    must index."""
    corpus = _server(request).api.corpus
    folder = corpus.files.get(folder_id)
    if folder is None or not folder.is_folder:
        return JSONResponse({"detail": "No such folder"}, status_code=404)
    return JSONResponse({"file_ids": corpus.subtree_content_ids(folder_id)})


@app.get("/_mock/corpus/users/{email}/content-ids")
async def user_content_ids(
    request: Request,
    email: str,
    scope: Literal["all_drives", "owned", "shared_with_me"] = "all_drives",
) -> Response:
    """The content files a user lists: "all_drives" is what corpora=allDrives
    returns, "owned" and "shared_with_me" split the user corpus by owner.
    These are what an OAuth connector of that user must index."""
    corpus = _server(request).api.corpus
    if email not in corpus.users:
        return JSONResponse({"detail": "No such user"}, status_code=404)
    if scope == "all_drives":
        return JSONResponse({"file_ids": corpus.all_drives_content_ids(email)})
    mine = corpus.user_corpus[email]
    owned = scope == "owned"
    return JSONResponse(
        {
            "file_ids": [
                f.id
                for f in corpus.content_files()
                if f.id in mine
                and (f.owner == email) == owned
                and not corpus.is_revoked(email, f.id)
            ]
        }
    )


@app.post("/_mock/tokens")
async def register_token(request: Request, body: TokenRequest) -> Response:
    """Registers an opaque access token for a domain user, as an OAuth sign-in
    stores it. Each call replaces the token's grant: set ``expired`` to make
    Google refuse it with 401."""
    api = _server(request).api
    if body.email not in api.corpus.users:
        return JSONResponse({"detail": "No such user"}, status_code=404)
    api.register_token(
        body.token,
        RegisteredToken(
            email=body.email, scopes=frozenset(body.scopes), expired=body.expired
        ),
    )
    return JSONResponse({"status": "registered"})


@app.post("/_mock/access")
async def set_access(request: Request, body: AccessRequest) -> Response:
    """Changes what one user gets for files or folders. The values are in
    api.py (``FileAccess``). "granted" puts back the corpus's own answer."""
    api = _server(request).api
    if body.email not in api.corpus.users:
        return JSONResponse({"detail": "No such user"}, status_code=404)
    api.set_file_access(
        body.email,
        body.file_ids,
        body.access,
        delay_ms=body.delay_ms,
        calls=body.calls,
    )
    return JSONResponse({"status": "changed"})


@app.get("/_mock/calls")
async def get_calls(
    request: Request, email: str | None = None, op: str | None = None
) -> dict[str, Any]:
    """Each Drive, Docs and Admin API call since the last reset, in order:
    the account, the operation (for example ``drive.files.get``), the file
    and the status. Batch parts count one each. Filter by account and by
    operation."""
    calls = _server(request).api.calls
    return {
        "calls": [
            call.model_dump()
            for call in calls
            if (email is None or call.email == email) and (op is None or call.op == op)
        ]
    }


@app.post("/_mock/calls/reset")
async def reset_calls(request: Request) -> dict[str, str]:
    _server(request).api.calls.clear()
    return {"status": "reset"}


@app.post("/_mock/reset-state")
async def reset_state(request: Request) -> dict[str, str]:
    """Drops tokens, sign-ins, access changes, calls and stats. Keeps the
    corpus, so a test can start clean without a new Workspace."""
    _server(request).api.reset_state()
    return {"status": "reset"}


@app.post("/_mock/corpus/touch")
async def touch_files(request: Request, body: TouchRequest) -> dict[str, list[str]]:
    """Marks random content files as modified now, for incremental runs."""
    return {"file_ids": _server(request).api.touch(body.count)}


@app.get("/_mock/service-account-key")
async def service_account_key(request: Request) -> dict[str, str]:
    """A service account key to upload as the Onyx credential. Use the corpus
    admin (admin@<domain>) as the primary admin email."""
    server = _server(request)
    return server.keys.service_account_key(
        server.api.settings.faults, _token_uri(request)
    )


@app.get("/_mock/oauth-credentials")
async def get_oauth_credentials(request: Request, email: str) -> Response:
    """An OAuth token of one domain user. External accounts get none."""
    if email not in _server(request).api.corpus.users:
        return JSONResponse({"detail": "No such user"}, status_code=404)
    return JSONResponse(oauth_credentials(email, _token_uri(request)))


@app.post("/token")
async def token(request: Request) -> Response:
    api = _server(request).api
    started = time.monotonic()
    form = dict(parse_qsl((await request.body()).decode(), keep_blank_values=True))
    if api.oauth.handles(form):
        response = api.oauth.token(
            form, request.headers.get("authorization"), api.settings.oauth
        )
    else:
        response = handle_token_request(form, api.corpus, api.settings.faults)
    if api.settings.latency.enabled:
        await asyncio.sleep(api.settings.latency.token_ms / 1000)
    api.stats.record(
        op="oauth.token",
        status=response.status,
        units=0,
        nbytes=len(response.body),
        duration_ms=(time.monotonic() - started) * 1000,
        user=None,
        rate_limited=False,
        content_file_id=None,
    )
    return _to_response(response)


@app.post("/batch/drive/v3")
async def batch(request: Request) -> Response:
    api = _server(request).api
    headers = {k.lower(): v for k, v in request.headers.items()}
    response = await handle_batch(
        api, await request.body(), headers.get("content-type", ""), headers
    )
    return _to_response(response)


class OAuthAccountRequest(BaseModel):
    email: str


class TokenFaultRequest(BaseModel):
    count: int = Field(ge=0)
    status: int = Field(default=503, ge=400, le=599)


@app.get("/o/oauth2/v2/auth")
async def authorize(request: Request) -> Response:
    """Google's authorization endpoint with no login page. The test names
    the consent: ``mock_email`` (the account), ``mock_grant`` (the scopes the
    user leaves checked, space separated; default all) or ``mock_deny`` (an
    error such as access_denied)."""
    api = _server(request).api
    decision = api.oauth.authorize(
        dict(request.query_params), set(api.corpus.users), api.settings.oauth
    )
    if decision.location is not None:
        return Response(status_code=302, headers={"location": decision.location})
    return JSONResponse({"error": decision.detail}, status_code=decision.status)


@app.post("/_mock/oauth/revoke")
async def revoke_grant(request: Request, body: OAuthAccountRequest) -> dict[str, int]:
    """The user removed the app's access in their Google account."""
    return {"grants": _server(request).api.oauth.revoke(body.email)}


@app.post("/_mock/oauth/expire")
async def expire_access_tokens(
    request: Request, body: OAuthAccountRequest
) -> dict[str, int]:
    """Every access token of the account answers 401; refresh still works."""
    return {"grants": _server(request).api.oauth.expire(body.email)}


@app.post("/_mock/oauth/token-faults")
async def token_faults(request: Request, body: TokenFaultRequest) -> dict[str, str]:
    """The next ``count`` requests of the sign-in flow at /token fail."""
    _server(request).api.oauth.set_token_faults(body.count, body.status)
    return {"status": "set"}


@app.get("/_mock/oauth/stats")
async def oauth_stats(request: Request) -> dict[str, Any]:
    oauth = _server(request).api.oauth
    return {
        "authorize_requests": oauth.authorize_requests,
        "accounts": {email: stats.model_dump() for email, stats in oauth.stats.items()},
        "grants": [
            grant.model_dump(exclude={"refresh_tokens"})
            for grant in oauth.grants.values()
        ],
    }


@app.post("/_mock/oauth/reset")
async def reset_oauth(request: Request) -> dict[str, str]:
    _server(request).api.oauth.reset()
    return {"status": "reset"}


# A forwarder in front of the mock (an https front) sends its own base URL
# here, so the discovery documents name the URLs that the client called.
_FORWARDED_BASE = "x-forwarded-base"


def _public_base(request: Request) -> str:
    return request.headers.get(_FORWARDED_BASE) or str(request.base_url).rstrip("/")


async def _mcp(request: Request, resource_path: str) -> Response:
    api = _server(request).api
    principal = api.authenticate({k.lower(): v for k, v in request.headers.items()})
    if principal is None:
        metadata = (
            f"{_public_base(request)}/.well-known/oauth-protected-resource/"
            f"{resource_path}"
        )
        return JSONResponse(
            {"error": "invalid_token"},
            status_code=401,
            headers={
                "www-authenticate": (
                    f'Bearer error="invalid_token", resource_metadata="{metadata}"'
                )
            },
        )
    return mcp_answer(await request.body(), principal.email, api.mcp_calls)


@app.post("/mcp")
async def mcp(request: Request) -> Response:
    """A minimal MCP server (streamable HTTP with JSON answers) with one
    read-only tool, as Google's Drive MCP server stands in the sign-in: Onyx
    lists its tools with the new token."""
    return await _mcp(request, "mcp")


@app.post("/mcp/{product}")
async def product_mcp(request: Request, product: str) -> Response:
    """The same server at one path per product, as the catalog's Google
    Workspace entry has one MCP server per product."""
    return await _mcp(request, f"mcp/{product}")


@app.get("/mcp/{product}")
async def product_mcp_stream(product: str) -> Response:  # noqa: ARG001
    return Response(status_code=405)


@app.get("/.well-known/oauth-protected-resource/{resource_path:path}")
async def protected_resource_metadata(
    request: Request, resource_path: str
) -> dict[str, Any]:
    """RFC 9728 metadata of an MCP server, as Google's MCP servers publish
    it: the mock is its own authorization server."""
    base = _public_base(request)
    return {
        "resource": f"{base}/{resource_path}",
        "authorization_servers": [base],
        "bearer_methods_supported": ["header"],
    }


@app.get("/.well-known/oauth-authorization-server")
@app.get("/.well-known/openid-configuration")
async def authorization_server_metadata(request: Request) -> dict[str, Any]:
    """RFC 8414 metadata of the mock's OAuth server (oauth_flow.py)."""
    base = _public_base(request)
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/o/oauth2/v2/auth",
        "token_endpoint": f"{base}/token",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": [
            "client_secret_post",
            "client_secret_basic",
        ],
    }


@app.get("/mcp")
async def mcp_stream() -> Response:
    # No server-to-client stream.
    return Response(status_code=405)


@app.get("/_mock/mcp/calls")
async def mcp_calls(request: Request) -> dict[str, Any]:
    return {"calls": _server(request).api.mcp_calls}


@app.get("/{path:path}")
async def google_api(request: Request, path: str) -> Response:
    api = _server(request).api
    mock_request = ApiRequest(
        method="GET",
        path=path,
        query=dict(request.query_params),
        headers={k.lower(): v for k, v in request.headers.items()},
    )
    return _to_response(await api.handle(mock_request))
