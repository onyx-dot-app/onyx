"""The mock Notion server.

Run it from the mock_notion_server directory with one worker (the state
lives in the process):

    uvicorn mock_notion.app:app --port 9660

``/v1/...`` copies the Notion REST API and OAuth endpoints that Onyx calls.
``/_mock/...`` drives the state from tests. See README.md.
"""

import asyncio
import base64
import json
import math
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import ValidationError
from starlette.routing import Route

from .api import NotionApi
from .specs import (
    ConnectionRequest,
    FaultRule,
    FaultsRequest,
    GrantRequest,
    LoadCorpusRequest,
    MemberAccessRequest,
    MockSettings,
    ObjectEditRequest,
    SharesRequest,
)
from .workspace import Connection, MockError, TokenBucket, Workspace

_MAX_CALLS_KEPT = 10_000


@dataclass
class CallRecord:
    time: float
    method: str
    path: str
    route: str
    status: int


@dataclass
class ConnectionStats:
    total: int = 0
    rate_limited: int = 0
    by_route: dict[str, int] = field(default_factory=dict)
    calls: list[CallRecord] = field(default_factory=list)


class MockState:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.settings = MockSettings()
        self.workspace = Workspace(self.settings)
        self.api = NotionApi(self.workspace)
        self.faults: list[FaultRule] = []
        self.reset_stats()

    def reset_stats(self) -> None:
        # Connection id ("anonymous" for a call with no valid token).
        self.stats: dict[str, ConnectionStats] = {}
        self.oauth_calls: dict[str, int] = {"authorize": 0, "token": 0}

    def set_settings(self, settings: MockSettings) -> None:
        self.settings = settings
        self.workspace.settings = settings
        for conn in self.workspace.connections.values():
            conn.bucket = None
        self.workspace.workspace_bucket = None


state = MockState()
app = FastAPI(title="Mock Notion server")


def _error(error: MockError) -> JSONResponse:
    headers: dict[str, str] = {}
    if error.retry_after_s is not None:
        headers["Retry-After"] = str(error.retry_after_s)
    return JSONResponse(
        status_code=error.status,
        content={
            "object": "error",
            "status": error.status,
            "code": error.code,
            "message": error.message,
            "request_id": secrets.token_hex(8),
        },
        headers=headers,
    )


def _route_label(request: Request) -> str:
    route = request.scope.get("route")
    path = route.path if isinstance(route, Route) else request.url.path
    return f"{request.method} {path}"


def _record(request: Request, conn_id: str, status: int) -> None:
    stats = state.stats.setdefault(conn_id, ConnectionStats())
    label = _route_label(request)
    stats.total += 1
    stats.by_route[label] = stats.by_route.get(label, 0) + 1
    if status == 429:
        stats.rate_limited += 1
    stats.calls.append(
        CallRecord(
            time=time.time(),
            method=request.method,
            path=request.url.path,
            route=label,
            status=status,
        )
    )
    if len(stats.calls) > _MAX_CALLS_KEPT:
        del stats.calls[: len(stats.calls) - _MAX_CALLS_KEPT]


def _fault_matches(
    rule: FaultRule, request: Request, conn: Connection, token: str
) -> bool:
    ws = state.workspace
    if rule.token is not None and ws.connection_for_token(rule.token) is not conn:
        return False
    if rule.member_id is not None and conn.member_id != rule.member_id:
        return False
    if rule.method is not None and rule.method.upper() != request.method:
        return False
    if rule.path_regex is not None and not re.search(rule.path_regex, request.url.path):
        return False
    return bool(token)


def _take_fault(request: Request, conn: Connection, token: str) -> FaultRule | None:
    for rule in list(state.faults):
        if not _fault_matches(rule, request, conn, token):
            continue
        if rule.count is not None:
            rule.count -= 1
            if rule.count <= 0:
                state.faults.remove(rule)
        return rule
    return None


def _rate_limit(conn: Connection) -> None:
    settings = state.settings
    if not settings.rate_limits_enabled:
        return
    ws = state.workspace
    now = time.monotonic()
    if conn.bucket is None:
        rps = ws.connection_rps()
        conn.bucket = TokenBucket(
            rate=rps,
            capacity=settings.connection_burst,
            tokens=settings.connection_burst,
            updated=now,
        )
    wait = conn.bucket.take(now)
    if wait == 0 and settings.workspace_rps is not None:
        if ws.workspace_bucket is None:
            ws.workspace_bucket = TokenBucket(
                rate=settings.workspace_rps,
                capacity=settings.workspace_burst,
                tokens=settings.workspace_burst,
                updated=now,
            )
        wait = ws.workspace_bucket.take(now)
    if wait > 0:
        raise MockError(
            429,
            "rate_limited",
            "You have been rate limited. Please try again in a few minutes.",
            retry_after_s=max(1, math.ceil(wait)),
        )


def _default_fault_code(status: int) -> str:
    if status == 429:
        return "rate_limited"
    if status == 529:
        return "service_overload"
    if status == 401:
        return "unauthorized"
    if status == 403:
        return "restricted_resource"
    if status == 404:
        return "object_not_found"
    return "internal_server_error"


async def _call(request: Request, handler: Any) -> Response:
    """Authenticates, applies faults, rate limits and latency, runs the
    handler with the connection, and records the call."""
    header = request.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else ""
    conn_id = "anonymous"
    try:
        conn = state.workspace.authenticate(token)
        conn_id = conn.id
        fault = _take_fault(request, conn, token)
        if fault is not None:
            if fault.delay_s:
                delay_s = fault.delay_s
                await asyncio.sleep(delay_s)  # test-flakes: allow injected delay
            if fault.status >= 400:
                raise MockError(
                    fault.status,
                    fault.code or _default_fault_code(fault.status),
                    f"Injected fault (HTTP {fault.status}).",
                    retry_after_s=fault.retry_after_s
                    if fault.status in (429, 529)
                    else None,
                )
        _rate_limit(conn)
        if state.settings.latency_ms:
            await asyncio.sleep(  # test-flakes: allow the configured latency
                state.settings.latency_ms / 1000
            )
        body = handler(conn)
    except MockError as error:
        _record(request, conn_id, error.status)
        return _error(error)
    _record(request, conn_id, 200)
    return JSONResponse(content=body)


async def _json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    try:
        body = json.loads(raw)
    except ValueError as error:
        raise MockError(400, "invalid_json", "The body is not JSON.") from error
    if not isinstance(body, dict):
        raise MockError(400, "validation_error", "The body must be an object.")
    return body


# --------------------------------------------------------------- Notion API


@app.get("/v1/users/me")
async def users_me(request: Request) -> Response:
    return await _call(request, state.api.users_me)


@app.get("/v1/users")
async def list_users(request: Request) -> Response:
    params = request.query_params
    return await _call(
        request,
        lambda _conn: state.api.list_users(
            params.get("start_cursor"), params.get("page_size")
        ),
    )


@app.post("/v1/search")
async def search(request: Request) -> Response:
    try:
        body = await _json_body(request)
    except MockError as error:
        return _error(error)
    return await _call(request, lambda conn: state.api.search(conn, body, time.time()))


@app.get("/v1/pages/{page_id}")
async def get_page(request: Request, page_id: str) -> Response:
    return await _call(request, lambda conn: state.api.get_page(conn, page_id))


@app.get("/v1/databases/{database_id}")
async def get_database(request: Request, database_id: str) -> Response:
    return await _call(request, lambda conn: state.api.get_database(conn, database_id))


@app.get("/v1/blocks/{block_id}")
async def get_block(request: Request, block_id: str) -> Response:
    return await _call(request, lambda conn: state.api.get_block(conn, block_id))


@app.get("/v1/blocks/{block_id}/children")
async def get_block_children(request: Request, block_id: str) -> Response:
    params = request.query_params
    return await _call(
        request,
        lambda conn: state.api.get_block_children(
            conn, block_id, params.get("start_cursor"), params.get("page_size")
        ),
    )


@app.post("/v1/data_sources/{data_source_id}/query")
async def query_data_source(request: Request, data_source_id: str) -> Response:
    try:
        body = await _json_body(request)
    except MockError as error:
        return _error(error)
    return await _call(
        request, lambda conn: state.api.query_data_source(conn, data_source_id, body)
    )


# -------------------------------------------------------------------- OAuth


def _oauth_error(status: int, error: str, description: str) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": error, "error_description": description}
    )


@app.get("/v1/oauth/authorize")
async def oauth_authorize(request: Request) -> Response:
    """No consent screen: the next grant from /_mock/oauth/next-grant is the
    page picker's answer."""
    state.oauth_calls["authorize"] += 1
    params = request.query_params
    redirect_uri = params.get("redirect_uri")
    if params.get("client_id") != state.settings.oauth_client_id:
        return _oauth_error(400, "invalid_client", "Unknown client_id.")
    if params.get("response_type") != "code" or params.get("owner") != "user":
        return _oauth_error(
            400, "invalid_request", "Needs response_type=code and owner=user."
        )
    if not redirect_uri:
        return _oauth_error(400, "invalid_request", "Needs redirect_uri.")
    if not state.workspace.pending_grants:
        return _oauth_error(
            400, "invalid_request", "No grant is set: POST /_mock/oauth/next-grant."
        )
    member_id, page_ids, deny = state.workspace.pending_grants.pop(0)
    answer: dict[str, str] = {}
    if deny:
        answer["error"] = "access_denied"
    else:
        code = secrets.token_urlsafe(16)
        state.workspace.codes[code] = (member_id, page_ids, redirect_uri)
        answer["code"] = code
    if params.get("state") is not None:
        answer["state"] = params["state"]
    separator = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(
        f"{redirect_uri}{separator}{urlencode(answer)}", status_code=302
    )


async def _token_form(request: Request) -> dict[str, str] | JSONResponse:
    content_type = request.headers.get("content-type", "").split(";")[0].strip()
    allowed = state.settings.token_body_formats
    raw = (await request.body()).decode()
    if content_type == "application/json" and "json" in allowed:
        try:
            parsed = json.loads(raw or "{}")
        except ValueError:
            return _oauth_error(400, "invalid_request", "The body is not JSON.")
        if not isinstance(parsed, dict):
            return _oauth_error(400, "invalid_request", "The body must be an object.")
        return {str(k): str(v) for k, v in parsed.items()}
    if content_type == "application/x-www-form-urlencoded" and "form" in allowed:
        return dict(parse_qsl(raw))
    return _oauth_error(
        400, "invalid_request", f"Body type {content_type} is not accepted."
    )


def _client_ok(request: Request) -> bool:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:]).decode()
    except (ValueError, UnicodeDecodeError):
        return False
    client_id, _, secret = decoded.partition(":")
    return (
        client_id == state.settings.oauth_client_id
        and secret == state.settings.oauth_client_secret
    )


def _token_answer(conn: Connection) -> dict[str, Any]:
    ws = state.workspace
    member = ws.members.get(conn.member_id or "")
    answer: dict[str, Any] = {
        "access_token": conn.access_token,
        "token_type": "bearer",
        "refresh_token": conn.refresh_token,
        "bot_id": conn.id,
        "workspace_id": ws.id,
        "workspace_name": ws.name,
        "workspace_icon": None,
        "owner": {
            "type": "user",
            "user": {
                "object": "user",
                "id": conn.member_id,
                "type": "person",
                "name": member.name if member else "",
                "person": {"email": member.email if member else None},
            },
        },
        "duplicated_template_id": None,
        "request_id": secrets.token_hex(8),
    }
    if state.settings.access_token_ttl_s is not None:
        answer["expires_in"] = state.settings.access_token_ttl_s
    return answer


@app.post("/v1/oauth/token")
async def oauth_token(request: Request) -> Response:
    state.oauth_calls["token"] += 1
    form = await _token_form(request)
    if isinstance(form, JSONResponse):
        return form
    if not _client_ok(request):
        return _oauth_error(401, "invalid_client", "Client authentication failed.")
    ws = state.workspace
    grant_type = form.get("grant_type")
    if grant_type == "authorization_code":
        grant = ws.codes.pop(form.get("code", ""), None)
        if grant is None:
            return _oauth_error(400, "invalid_grant", "The code is not valid.")
        member_id, page_ids, redirect_uri = grant
        if form.get("redirect_uri") and form["redirect_uri"] != redirect_uri:
            return _oauth_error(400, "invalid_grant", "redirect_uri does not match.")
        existing = (
            ws.public_connection_of(member_id)
            if ws.settings.connection_per_user
            else None
        )
        if existing is not None:
            # A new sign-in of the same member: the picker's answer replaces
            # the shared pages, and the token pair changes.
            kept = {
                pid: ws.shared_at(existing, pid)
                for pid in page_ids
                if pid in existing.shared
            }
            existing.shared = {pid: kept.get(pid, time.time()) for pid in page_ids}
            # A new sign-in grants access again after a revoke.
            existing.revoked = False
            ws.rotate(existing, revoke_old_access=True)
            return JSONResponse(_token_answer(existing))
        conn = ws.create_connection("public", member_id, page_ids, force=True)
        return JSONResponse(_token_answer(conn))
    if grant_type == "refresh_token":
        conn_id = ws.refresh_tokens.get(form.get("refresh_token", ""))
        conn = ws.connections.get(conn_id) if conn_id else None
        if conn is None or conn.revoked:
            return _oauth_error(400, "invalid_grant", "The refresh token is not valid.")
        ws.rotate(
            conn, revoke_old_access=state.settings.refresh_revokes_old_access_token
        )
        return JSONResponse(_token_answer(conn))
    return _oauth_error(
        400, "unsupported_grant_type", f"grant_type {grant_type} is not supported."
    )


# ----------------------------------------------------------------- controls


def _control(func: Any) -> Response:
    try:
        return JSONResponse(content=func())
    except MockError as error:
        return _error(error)


def _conn_or_raise(token: str) -> Connection:
    conn = state.workspace.connection_for_token(token)
    if conn is None:
        raise MockError(404, "object_not_found", f"No connection has token {token}.")
    return conn


def _connection_json(conn: Connection) -> dict[str, Any]:
    return {
        "connection_id": conn.id,
        "kind": conn.kind,
        "member_id": conn.member_id,
        "access_token": conn.access_token,
        "refresh_token": conn.refresh_token,
        "shared_ids": sorted(conn.shared),
        "revoked": conn.revoked,
    }


def _summary() -> dict[str, Any]:
    ws = state.workspace
    return {
        "workspace_id": ws.id,
        "workspace_name": ws.name,
        "plan": ws.plan,
        "members": [member.model_dump() for member in ws.members.values()],
        "objects": [
            {
                "id": obj.id,
                "kind": obj.kind,
                "title": obj.title,
                "parent_id": obj.parent_id,
                "in_trash": obj.in_trash,
            }
            for obj in ws.objects.values()
            if obj.kind != "block" or obj.block_type != "paragraph"
        ],
        "connections": [_connection_json(conn) for conn in ws.connections.values()],
    }


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/_mock/reset")
async def reset() -> Response:
    state.reset()
    return JSONResponse(content={"ok": True})


@app.post("/_mock/corpus")
async def load_corpus(body: LoadCorpusRequest) -> Response:
    def run() -> dict[str, Any]:
        if body.generate is not None and body.corpus is None:
            corpus = state.workspace.generate(body.generate)
        elif body.corpus is not None and body.generate is None:
            corpus = body.corpus
        else:
            raise MockError(400, "validation_error", "Give one of corpus or generate.")
        state.workspace.load(corpus)
        state.faults.clear()
        state.reset_stats()
        return _summary()

    return _control(run)


@app.get("/_mock/state")
async def get_state() -> Response:
    return _control(_summary)


@app.get("/_mock/settings")
async def get_settings() -> dict[str, Any]:
    return state.settings.model_dump()


@app.post("/_mock/settings")
async def set_settings(request: Request) -> Response:
    """The fields given replace the current values; the rest stay."""
    try:
        patch = await _json_body(request)
        merged = MockSettings.model_validate({**state.settings.model_dump(), **patch})
    except MockError as error:
        return _error(error)
    except ValidationError as error:
        return JSONResponse(
            status_code=400, content={"detail": json.loads(error.json())}
        )
    state.set_settings(merged)
    return JSONResponse(content=merged.model_dump())


@app.post("/_mock/oauth/next-grant")
async def next_grant(body: GrantRequest) -> Response:
    def run() -> dict[str, Any]:
        ws = state.workspace
        if body.member_id not in ws.members:
            raise MockError(
                400, "validation_error", f"Unknown member {body.member_id}."
            )
        page_ids = [] if body.deny else ws.check_share(body.member_id, body.page_ids)
        ws.pending_grants.append((body.member_id, page_ids, body.deny))
        return {"pending_grants": len(ws.pending_grants)}

    return _control(run)


@app.post("/_mock/connections")
async def create_connection(body: ConnectionRequest) -> Response:
    return _control(
        lambda: _connection_json(
            state.workspace.create_connection(
                body.kind,
                body.member_id,
                body.shared_ids,
                access_token=body.access_token,
                refresh_token=body.refresh_token,
                force=body.force,
            )
        )
    )


@app.get("/_mock/connections/{token}")
async def get_connection(token: str) -> Response:
    return _control(lambda: _connection_json(_conn_or_raise(token)))


@app.post("/_mock/connections/{token}/shares")
async def update_shares(token: str, body: SharesRequest) -> Response:
    def run() -> dict[str, Any]:
        conn = _conn_or_raise(token)
        state.workspace.update_shares(conn, body.add, body.remove, body.force)
        return _connection_json(conn)

    return _control(run)


@app.post("/_mock/members/{member_id}/access")
async def member_access(member_id: str, body: MemberAccessRequest) -> Response:
    def run() -> dict[str, Any]:
        ws = state.workspace
        if member_id not in ws.members:
            raise MockError(400, "validation_error", f"Unknown member {member_id}.")
        for raw in body.object_ids:
            obj = ws.get(raw)
            if obj is None:
                raise MockError(400, "validation_error", f"Unknown object {raw}.")
            if body.level is None:
                obj.access.pop(member_id, None)
            else:
                obj.access[member_id] = body.level
        return {"ok": True}

    return _control(run)


@app.post("/_mock/objects/{object_id}")
async def edit_object(object_id: str, body: ObjectEditRequest) -> Response:
    def run() -> dict[str, Any]:
        ws = state.workspace
        obj = ws.get(object_id)
        if obj is None:
            raise MockError(404, "object_not_found", f"Unknown object {object_id}.")
        if body.delete:
            ws.delete(obj)
            return {"deleted": obj.id}
        if body.title is not None:
            obj.title = body.title
        if body.text is not None:
            if obj.kind != "page":
                raise MockError(400, "validation_error", "Only a page has text.")
            ws.set_text(obj, body.text)
        if body.in_trash is not None:
            obj.in_trash = body.in_trash
        if body.move_to is not None:
            ws.move(obj, body.move_to)
        ws.touch(obj)
        return {"id": obj.id, "last_edited": obj.edited}

    return _control(run)


@app.post("/_mock/tokens/{token}/revoke")
async def revoke_token(token: str) -> Response:
    def run() -> dict[str, Any]:
        conn = _conn_or_raise(token)
        conn.revoked = True
        return _connection_json(conn)

    return _control(run)


@app.post("/_mock/tokens/{token}/expire")
async def expire_token(token: str) -> Response:
    def run() -> dict[str, Any]:
        conn = _conn_or_raise(token)
        conn.expires_at = time.time() - 1
        return _connection_json(conn)

    return _control(run)


@app.post("/_mock/faults")
async def add_faults(body: FaultsRequest) -> Response:
    state.faults.extend(body.rules)
    return JSONResponse(
        content={"faults": [rule.model_dump() for rule in state.faults]}
    )


@app.delete("/_mock/faults")
async def clear_faults() -> Response:
    state.faults.clear()
    return JSONResponse(content={"faults": []})


@app.get("/_mock/stats")
async def get_stats(request: Request) -> Response:
    """Calls per connection. ``token`` (any token the connection had) or
    ``member_id`` selects connections; with neither, all of them."""
    params = request.query_params
    ws = state.workspace
    selected: set[str] | None = None
    if params.get("token"):
        conn = ws.connection_for_token(params["token"])
        selected = {conn.id} if conn else set()
    elif params.get("member_id"):
        selected = {
            conn.id
            for conn in ws.connections.values()
            if conn.member_id == params["member_id"]
        }
    connections = []
    for conn_id, stats in state.stats.items():
        if selected is not None and conn_id not in selected:
            continue
        conn = ws.connections.get(conn_id)
        connections.append(
            {
                "connection_id": conn_id,
                "member_id": conn.member_id if conn else None,
                "kind": conn.kind if conn else None,
                "total": stats.total,
                "rate_limited": stats.rate_limited,
                "by_route": stats.by_route,
                "calls": [record.__dict__ for record in stats.calls],
            }
        )
    return JSONResponse(
        content={"connections": connections, "oauth": state.oauth_calls}
    )


@app.post("/_mock/stats/reset")
async def reset_stats() -> Response:
    state.reset_stats()
    return JSONResponse(content={"ok": True})
