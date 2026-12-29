"""The mock ServiceNow instance: Table API, OAuth and `/_mock` control routes.

Run it with `python -m mock_servicenow` from the mock_servicenow_server
directory (see README.md). One worker: all state lives in the process.
"""

import asyncio
import base64
import binascii
import html
from typing import Annotated
from urllib.parse import urlencode

from fastapi import FastAPI, Form, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response as StarletteResponse

from .instance import (
    DEFAULT_LIMIT,
    REFERENCE_FIELDS,
    SUPPORTED_TABLES,
    MockInstance,
    Stats,
    StatsView,
    TableNotReadable,
)
from .models import (
    ArticlePatch,
    CriteriaPatch,
    FaultRule,
    GenerateRequest,
    KnowledgeBasePatch,
    MockUser,
    NextUserRequest,
    OAuthClient,
    PagingSettings,
    Seed,
    SettingsPatch,
    TokenRegistration,
    UserPatch,
)
from .oauth import DEFAULT_SCOPE, OAuthError, OAuthServer
from .query import QueryError, Row, parse_query

app = FastAPI(title="Mock ServiceNow")
instance = MockInstance()
oauth = OAuthServer()


def _error(status: int, message: str, detail: str) -> JSONResponse:
    """The body shape of a Table API error."""
    return JSONResponse(
        {"error": {"message": message, "detail": detail}, "status": "failure"},
        status_code=status,
    )


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[len("bearer ") :].strip()
    return None


def _basic_user(request: Request) -> MockUser | None:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        return None
    try:
        decoded = base64.b64decode(header[len("basic ") :]).decode()
    except (binascii.Error, UnicodeDecodeError):
        return None
    user_name, _, password = decoded.partition(":")
    user = instance.users.get(user_name)
    if user is None or user.password is None or user.password != password:
        return None
    return user


def _request_user(request: Request) -> MockUser | None:
    token = _bearer_token(request)
    if token is not None:
        user_name = oauth.user_for_token(token)
        user = instance.users.get(user_name) if user_name else None
    else:
        user = _basic_user(request)
    if user is None or not user.active:
        return None
    return user


class _FaultMiddleware(BaseHTTPMiddleware):
    """Applies the first matching fault rule to a ServiceNow route."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> StarletteResponse:
        path = request.url.path
        if path.startswith("/_mock") or path == "/health":
            return await call_next(request)
        rule = _matching_fault(request)
        if rule is None:
            return await call_next(request)
        if rule.delay_s:
            delay = rule.delay_s
            await asyncio.sleep(delay)  # test-flakes: allow injected fault delay
        if rule.response is None:
            return await call_next(request)
        return JSONResponse(
            rule.response.body
            or {
                "error": {"message": "Mock fault", "detail": "Injected"},
                "status": "failure",
            },
            status_code=rule.response.status,
            headers=rule.response.headers,
        )


def _matching_fault(request: Request) -> FaultRule | None:
    path = request.url.path
    token = _bearer_token(request)
    user = _request_user(request)
    table = path.split("/")[4] if path.startswith("/api/now/table/") else None
    query = request.query_params.get("sysparm_query", "")
    with instance.lock:
        for rule in instance.faults:
            match = rule.match
            if match.path_prefix is not None and not path.startswith(match.path_prefix):
                continue
            if match.table is not None and match.table != table:
                continue
            if match.token is not None and match.token != token:
                continue
            if match.user_name is not None and (
                user is None or user.user_name != match.user_name
            ):
                continue
            if match.query_contains is not None and match.query_contains not in query:
                continue
            if rule.count is not None:
                rule.count -= 1
                if rule.count <= 0:
                    instance.faults.remove(rule)
            instance.stats.fault_hits += 1
            return rule
    return None


app.add_middleware(_FaultMiddleware)


def _render(
    table: str, row: Row, fields: list[str] | None, base_url: str, links: bool
) -> dict[str, str | dict[str, str]]:
    references = REFERENCE_FIELDS.get(table, {})
    rendered: dict[str, str | dict[str, str]] = {}
    for key, value in row.items():
        if fields is not None and key not in fields:
            continue
        if key in references and value and links:
            rendered[key] = {
                "link": f"{base_url}/api/now/table/{references[key]}/{value}",
                "value": value,
            }
        else:
            rendered[key] = value
    return rendered


def _count_request(request: Request, route: str, user: MockUser, table: str) -> None:
    stats = instance.stats
    with instance.lock:
        stats.requests_by_route[route] += 1
        stats.requests_by_user[user.user_name] += 1
        stats.requests_by_table[table] += 1
        token = _bearer_token(request)
        if token is not None:
            stats.requests_by_token[token] += 1
        fields = request.query_params.get("sysparm_fields")
        stats.fields_by_user[user.user_name][table].update(
            fields.split(",") if fields else ["*"]
        )


def _unauthenticated() -> JSONResponse:
    return _error(401, "User Not Authenticated", "Required to provide Auth information")


def _table_forbidden(table: str) -> JSONResponse:
    return _error(
        403,
        "User Not Authorized",
        f"ACL restricts the record retrieval from table {table}",
    )


def _next_link(request: Request, next_offset: int) -> str:
    params = dict(request.query_params)
    params["sysparm_offset"] = str(next_offset)
    return f'<{request.url.replace(query=urlencode(params))}>;rel="next"'


@app.get("/api/now/table/{table}")
def list_rows(
    request: Request,
    table: str,
    sysparm_query: str | None = None,
    sysparm_fields: str | None = None,
    sysparm_limit: int = DEFAULT_LIMIT,
    sysparm_offset: int = 0,
    sysparm_no_count: bool = False,
    sysparm_exclude_reference_link: bool = False,
    sysparm_display_value: str = "false",
) -> Response:
    user = _request_user(request)
    if user is None:
        return _unauthenticated()
    if table not in SUPPORTED_TABLES:
        return _error(400, "Invalid table", f"Invalid table {table}")
    if sysparm_display_value != "false":
        return _error(
            400, "Unsupported", "The mock serves sysparm_display_value=false only"
        )
    _count_request(request, "table_list", user, table)
    try:
        query = parse_query(sysparm_query)
        page = instance.read_table(user, table, query, sysparm_offset, sysparm_limit)
    except QueryError as e:
        return _error(400, "Invalid query", str(e))
    except TableNotReadable:
        return _table_forbidden(table)
    base_url = str(request.base_url).rstrip("/")
    fields = sysparm_fields.split(",") if sysparm_fields else None
    headers: dict[str, str] = {}
    if page.next_offset is not None:
        headers["Link"] = _next_link(request, page.next_offset)
    if not sysparm_no_count:
        total = (
            page.total_before_acl
            if instance.settings.total_count_before_acl
            else page.total_after_acl
        )
        headers["X-Total-Count"] = str(total)
    return JSONResponse(
        {
            "result": [
                _render(
                    table, row, fields, base_url, not sysparm_exclude_reference_link
                )
                for row in page.rows
            ]
        },
        headers=headers,
    )


@app.get("/api/now/table/{table}/{sys_id}")
def get_row(
    request: Request,
    table: str,
    sys_id: str,
    sysparm_fields: str | None = None,
    sysparm_exclude_reference_link: bool = False,
) -> Response:
    user = _request_user(request)
    if user is None:
        return _unauthenticated()
    if table not in SUPPORTED_TABLES:
        return _error(400, "Invalid table", f"Invalid table {table}")
    _count_request(request, "table_row", user, table)
    try:
        row = instance.read_row(user, table, sys_id)
    except TableNotReadable:
        return _table_forbidden(table)
    if row is None:
        return _error(
            404,
            "No Record found",
            "Record doesn't exist or ACL restricts the record retrieval",
        )
    fields = sysparm_fields.split(",") if sysparm_fields else None
    base_url = str(request.base_url).rstrip("/")
    return JSONResponse(
        {
            "result": _render(
                table, row, fields, base_url, not sysparm_exclude_reference_link
            )
        }
    )


# OAuth


def _redirect_with(redirect_uri: str, params: dict[str, str]) -> RedirectResponse:
    separator = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(
        f"{redirect_uri}{separator}{urlencode(params)}", status_code=302
    )


def _login_form(params: dict[str, str], message: str | None) -> HTMLResponse:
    hidden = "".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
        for k, v in params.items()
    )
    notice = f'<p id="login_error">{html.escape(message)}</p>' if message else ""
    return HTMLResponse(
        "<!DOCTYPE html><html><head><title>ServiceNow sign in (mock)</title></head><body>"
        f"<h1>Mock ServiceNow</h1>{notice}"
        '<form method="post" action="/oauth_auth.do">'
        f"{hidden}"
        '<label>User name <input id="user_name" name="user_name"></label>'
        '<label>Password <input id="user_password" name="user_password" type="password"></label>'
        '<button id="sysverb_login" type="submit">Log in</button>'
        '<button id="deny" name="deny" value="1" type="submit">Deny</button>'
        "</form></body></html>"
    )


def _authorize(params: dict[str, str], user: MockUser) -> RedirectResponse:
    client = oauth.client_for_authorization(params["client_id"], params["redirect_uri"])
    code = oauth.issue_code(
        client,
        params["redirect_uri"],
        user.user_name,
        params.get("scope") or DEFAULT_SCOPE,
        params.get("code_challenge") or None,
    )
    answer = {"code": code}
    if params.get("state"):
        answer["state"] = params["state"]
    return _redirect_with(params["redirect_uri"], answer)


_AUTHORIZE_PARAMS = (
    "response_type",
    "client_id",
    "redirect_uri",
    "state",
    "scope",
    "code_challenge",
    "code_challenge_method",
)


@app.get("/oauth_auth.do")
def authorize_page(request: Request) -> Response:
    params = {k: v for k, v in request.query_params.items() if k in _AUTHORIZE_PARAMS}
    try:
        oauth.client_for_authorization(
            params.get("client_id", ""), params.get("redirect_uri", "")
        )
    except OAuthError as e:
        return JSONResponse({"error": e.error, "error_description": e.description}, 400)
    if params.get("response_type") != "code":
        return _redirect_with(
            params["redirect_uri"], {"error": "unsupported_response_type"}
        )
    if oauth.next_user is not None:
        user = instance.users.get(oauth.next_user)
        if user is not None:
            return _authorize(params, user)
    return _login_form(params, None)


@app.post("/oauth_auth.do")
async def authorize_submit(request: Request) -> Response:
    form = await request.form()
    values = {k: str(v) for k, v in form.items()}
    params = {k: v for k, v in values.items() if k in _AUTHORIZE_PARAMS}
    try:
        oauth.client_for_authorization(
            params.get("client_id", ""), params.get("redirect_uri", "")
        )
    except OAuthError as e:
        return JSONResponse({"error": e.error, "error_description": e.description}, 400)
    if values.get("deny"):
        denied = {"error": "access_denied"}
        if params.get("state"):
            denied["state"] = params["state"]
        return _redirect_with(params["redirect_uri"], denied)
    user = instance.users.get(values.get("user_name", ""))
    if (
        user is None
        or not user.active
        or user.password is None
        or user.password != values.get("user_password")
    ):
        return _login_form(params, "User name or password invalid")
    if user.web_service_only:
        return _login_form(params, "Web service access only users cannot sign in")
    try:
        return _authorize(params, user)
    except OAuthError as e:
        return JSONResponse({"error": e.error, "error_description": e.description}, 400)


def _client_auth(
    request: Request, client_id: str | None, client_secret: str | None
) -> tuple[str | None, str | None]:
    """client_secret_basic, else client_secret_post."""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(header[len("basic ") :]).decode()
        except (binascii.Error, UnicodeDecodeError):
            return None, None
        basic_id, _, basic_secret = decoded.partition(":")
        return basic_id, basic_secret
    return client_id, client_secret


@app.post("/oauth_token.do")
def token(
    request: Request,
    grant_type: Annotated[str, Form()],
    client_id: Annotated[str | None, Form()] = None,
    client_secret: Annotated[str | None, Form()] = None,
    code: Annotated[str | None, Form()] = None,
    redirect_uri: Annotated[str | None, Form()] = None,
    code_verifier: Annotated[str | None, Form()] = None,
    refresh_token: Annotated[str | None, Form()] = None,
    username: Annotated[str | None, Form()] = None,
    password: Annotated[str | None, Form()] = None,
) -> Response:
    with instance.lock:
        instance.stats.token_requests_by_grant[grant_type] += 1
    try:
        client = oauth.authenticate_client(
            *_client_auth(request, client_id, client_secret)
        )
        if grant_type == "authorization_code":
            if code is None:
                raise OAuthError(400, "invalid_request", "code is required")
            answer = oauth.exchange_code(client, code, redirect_uri, code_verifier)
        elif grant_type == "refresh_token":
            if refresh_token is None:
                raise OAuthError(400, "invalid_request", "refresh_token is required")
            answer = oauth.refresh(client, refresh_token)
        elif grant_type == "client_credentials":
            if not instance.settings.client_credentials_enabled:
                raise OAuthError(
                    400, "unsupported_grant_type", "client_credentials is off"
                )
            answer = oauth.client_credentials(client)
        elif grant_type == "password":
            user = instance.users.get(username or "")
            if user is None or user.password is None or user.password != password:
                raise OAuthError(401, "invalid_grant", "access_denied")
            answer = oauth.issue_password_grant(client, user.user_name)
        else:
            raise OAuthError(400, "unsupported_grant_type", grant_type)
    except OAuthError as e:
        return JSONResponse(
            {"error": e.error, "error_description": e.description}, status_code=e.status
        )
    return JSONResponse(answer.model_dump(exclude_none=True))


@app.post("/oauth_revoke_token.do")
def revoke(token: Annotated[str, Form()]) -> Response:
    oauth.revoke(token)
    return Response(status_code=200)


# Control routes. No authentication: publish the port only where tests run.


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/_mock/reset")
def reset() -> Response:
    instance.reset()
    oauth.reset()
    return Response(status_code=204)


@app.post("/_mock/seed")
def seed(body: Seed) -> Response:
    instance.seed(body)
    with oauth.lock:
        oauth.clients.update({c.client_id: c for c in body.oauth_clients})
    return Response(status_code=204)


@app.post("/_mock/generate")
def generate(body: GenerateRequest) -> Seed:
    return instance.generate(body)


@app.patch("/_mock/articles/{sys_id}")
def patch_article(sys_id: str, body: ArticlePatch) -> Response:
    with instance.lock:
        article = instance.articles.get(sys_id)
        if article is None:
            return Response(status_code=404)
        changes = body.model_dump(exclude_unset=True)
        criteria_only = set(changes) <= {
            "can_read_user_criteria",
            "cannot_read_user_criteria",
        }
        for key, value in changes.items():
            setattr(article, key, value)
        # A criteria change does not touch the article on an instance.
        if not criteria_only:
            instance.touch_article(article)
    return Response(status_code=204)


@app.delete("/_mock/articles/{sys_id}")
def delete_article(sys_id: str) -> Response:
    with instance.lock:
        instance.articles.pop(sys_id, None)
    return Response(status_code=204)


@app.patch("/_mock/users/{user_name}")
def patch_user(user_name: str, body: UserPatch) -> Response:
    with instance.lock:
        user = instance.users.get(user_name)
        if user is None:
            return Response(status_code=404)
        for key, value in body.model_dump(exclude_unset=True).items():
            setattr(user, key, value)
    return Response(status_code=204)


@app.patch("/_mock/criteria/{sys_id}")
def patch_criteria(sys_id: str, body: CriteriaPatch) -> Response:
    with instance.lock:
        criteria = instance.criteria.get(sys_id)
        if criteria is None:
            return Response(status_code=404)
        for key, value in body.model_dump(exclude_unset=True).items():
            setattr(criteria, key, value)
    return Response(status_code=204)


@app.patch("/_mock/knowledge-bases/{sys_id}")
def patch_knowledge_base(sys_id: str, body: KnowledgeBasePatch) -> Response:
    with instance.lock:
        kb = instance.knowledge_bases.get(sys_id)
        if kb is None:
            return Response(status_code=404)
        for key, value in body.model_dump(exclude_unset=True).items():
            setattr(kb, key, value)
    return Response(status_code=204)


@app.patch("/_mock/settings")
def patch_settings(body: SettingsPatch) -> Response:
    with instance.lock:
        for key, value in body.model_dump(exclude_unset=True).items():
            setattr(instance.settings, key, value)
    return Response(status_code=204)


@app.post("/_mock/tokens")
def register_token(body: TokenRegistration) -> Response:
    if body.user_name not in instance.users:
        return Response(status_code=404)
    oauth.register_token(body.user_name, body.access_token, body.expires_in)
    return Response(status_code=204)


@app.post("/_mock/tokens/{token}/expire")
def expire_token(token: str) -> Response:
    return Response(status_code=204 if oauth.expire_access_token(token) else 404)


@app.post("/_mock/refresh-tokens/{token}/revoke")
def revoke_refresh_token(token: str) -> Response:
    return Response(status_code=204 if oauth.revoke_refresh_token(token) else 404)


@app.get("/_mock/refresh-tokens")
def list_refresh_tokens(user_name: str) -> list[str]:
    """The user's live refresh tokens, so a test can revoke one."""
    with oauth.lock:
        return [
            token
            for token, record in oauth.refresh_tokens.items()
            if record.user_name == user_name and not record.revoked
        ]


@app.post("/_mock/oauth/clients")
def register_client(body: OAuthClient) -> Response:
    with oauth.lock:
        oauth.clients[body.client_id] = body
    return Response(status_code=204)


@app.post("/_mock/oauth/next-user")
def set_next_user(body: NextUserRequest) -> Response:
    if body.user_name is not None and body.user_name not in instance.users:
        return Response(status_code=404)
    with oauth.lock:
        oauth.next_user = body.user_name
    return Response(status_code=204)


@app.post("/_mock/faults")
def add_fault(body: FaultRule) -> Response:
    with instance.lock:
        instance.faults.append(body)
    return Response(status_code=204)


@app.delete("/_mock/faults")
def clear_faults() -> Response:
    with instance.lock:
        instance.faults.clear()
    return Response(status_code=204)


@app.post("/_mock/paging")
def set_paging(body: PagingSettings) -> Response:
    with instance.lock:
        instance.paging = body
    return Response(status_code=204)


@app.get("/_mock/stats")
def stats(
    user_name: Annotated[str | None, Query()] = None,
    token: Annotated[str | None, Query()] = None,
) -> StatsView:
    with instance.lock:
        return instance.stats.view(user_name=user_name, token=token)


@app.post("/_mock/stats/reset")
def reset_stats() -> Response:
    with instance.lock:
        instance.stats = Stats()
    return Response(status_code=204)
