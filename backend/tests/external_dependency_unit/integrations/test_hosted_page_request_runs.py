"""A run of a data request of a hosted page, against a real MCP server and
a real HTTP API: who may run it, also over the HTTP route, what stops it,
what Onyx keeps of a call, the one call that many runs share, and the limits
of a call."""

import asyncio
import contextvars
import threading
from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Response
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import JsonValue
from sqlalchemy import delete
from sqlalchemy.orm import Session
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.responses import Response as StarletteResponse
from starlette.routing import Route

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CacheBackend
from onyx.cache.postgres_backend import PostgresCacheBackend
from onyx.db import hosted_page
from onyx.db.enums import (
    HostedPageRole,
    IntegrationActionPolicyValue,
    IntegrationActionSource,
    IntegrationAuthMethod,
    IntegrationAuthMode,
)
from onyx.db.hosted_page import stop_hosting_chat_artifact__no_commit
from onyx.db.hosted_page_request import get_page_request
from onyx.db.integration import replace_integration_actions__no_commit
from onyx.db.integration_connection import delete_connection__no_commit
from onyx.db.models import Integration, IntegrationActionPolicy, User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError, register_onyx_exception_handlers
from onyx.integrations import page_requests
from onyx.integrations.access import set_member_on__no_commit
from onyx.integrations.connections import connect_with_fields__no_commit
from onyx.integrations.page_requests import (
    PAGE_REQUEST_FAILURE_KEPT_S,
    PAGE_REQUEST_KEPT_S,
    PageRequestErrorReason,
    PageRequestStopCause,
    kept_result_key,
    plan_page_requests,
    publish_page_requests__no_commit,
)
from onyx.server.query_and_chat import chat_backend
from onyx.server.query_and_chat.chat_backend import (
    remove_hosted_page_user_share,
    run_hosted_page_request,
    share_hosted_page_with_user,
)
from onyx.server.query_and_chat.models import (
    HostedPageShareRequest,
    PageRequestResult,
    PageRequestRun,
)
from onyx.server.security.models import SSRFProtectionLevel
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    make_mcp_integration,
    make_openapi_integration,
    set_policy,
)
from tests.external_dependency_unit.integrations.conftest import add_connection
from tests.external_dependency_unit.integrations.test_hosted_page_requests import (
    READ,
    _action,
    _key,
    _Page,
    _publish_file,
    _refresh_actions,
    _spec,
)
from tests.external_dependency_unit.mcp_test_servers import serve_asgi

pytestmark = pytest.mark.usefixtures("initialize_file_store")

REQUEST = "open_issues"
Reason = PageRequestErrorReason
Cause = PageRequestStopCause


class _Server:
    """A local MCP server whose tools all return `result`, and the calls
    that it got. While `hold` is set, a call waits for it."""

    def __init__(self) -> None:
        self.url = ""
        self.result: dict[str, Any] = {
            "content": [{"type": "text", "text": '{"open": 3}'}],
            "structuredContent": {"open": 3},
        }
        self.calls: list[dict[str, Any]] = []
        self.hold: threading.Event | None = None
        self.got_call = threading.Event()

    async def handle(self, request: Request) -> StarletteResponse:
        message = await request.json()
        if "id" not in message:
            return StarletteResponse(status_code=202)
        if message["method"] == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "issues", "version": "1"},
            }
        elif message["method"] == "tools/call":
            self.calls.append(
                {
                    "tool": message["params"]["name"],
                    "arguments": message["params"].get("arguments"),
                    "authorization": request.headers.get("authorization"),
                }
            )
            self.got_call.set()
            if self.hold is not None:
                await asyncio.to_thread(self.hold.wait, 30)
            result = self.result
        else:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "Method not found"},
                }
            )
        return JSONResponse({"jsonrpc": "2.0", "id": message["id"], "result": result})


@pytest.fixture
def server() -> Generator[_Server, None, None]:
    server = _Server()
    app = Starlette(routes=[Route("/mcp", server.handle, methods=["POST"])])
    # The server listens on loopback, which only the SSRF level Disabled allows.
    with (
        patch(
            "onyx.server.features.mcp.ssrf.get_security_settings",
            return_value=MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED),
        ),
        serve_asgi(app) as base,
    ):
        server.url = f"{base}/mcp"
        try:
            yield server
        finally:
            if server.hold is not None:
                server.hold.set()


@pytest.fixture
def owner(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_request_runs_owner")


@pytest.fixture
def other(make_test_user: MakeTestUser) -> User:
    return make_test_user("page_request_runs_other")


@pytest.fixture(autouse=True)
def hosted_pages_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)


@pytest.fixture(params=["redis", "postgres"])
def cache(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> CacheBackend:
    """The cache of the kept results: the default one, and the one of a
    deployment without Redis."""
    backend: CacheBackend = (
        PostgresCacheBackend(get_current_tenant_id())
        if request.param == "postgres"
        else get_cache_backend()
    )
    monkeypatch.setattr(page_requests, "get_cache_backend", lambda: backend)
    return backend


class _Api:
    """A local HTTP API with one GET operation, which answers with `body`.
    While `hold` is set, a request waits for it."""

    def __init__(self) -> None:
        self.url = ""
        self.body = b'{"open": 3}'
        self.queries: list[dict[str, str]] = []
        self.hold: threading.Event | None = None
        self.answered = threading.Event()

    async def handle(self, request: Request) -> StarletteResponse:
        self.queries.append(dict(request.query_params))
        if self.hold is not None:
            await asyncio.to_thread(self.hold.wait, 30)
        self.answered.set()
        return StarletteResponse(self.body, media_type="application/json")

    def integration(self, db_session: Session) -> Integration:
        integration, _ = make_openapi_integration(
            db_session,
            openapi_schema={
                "openapi": "3.0.0",
                "info": {"title": "Issues", "description": "Issues", "version": "1"},
                "servers": [{"url": self.url}],
                "paths": {
                    "/issues": {
                        "get": {
                            "operationId": READ,
                            "summary": "List issues",
                            "parameters": [
                                {
                                    "name": "state",
                                    "in": "query",
                                    "schema": {"type": "string"},
                                }
                            ],
                        }
                    }
                },
            },
        )
        return integration


@pytest.fixture
def api() -> Generator[_Api, None, None]:
    api = _Api()
    app = Starlette(routes=[Route("/issues", api.handle, methods=["GET"])])
    # The API listens on loopback, which only the SSRF level Disabled allows.
    with (
        patch(
            "onyx.tools.tool_implementations.http_request.get_security_settings",
            return_value=MagicMock(ssrf_protection_level=SSRFProtectionLevel.DISABLED),
        ),
        serve_asgi(app) as base,
    ):
        api.url = base
        try:
            yield api
        finally:
            if api.hold is not None:
                api.hold.set()


class _Dashboard:
    """A hosted page of `owner` with one data request, on an integration of
    the local MCP server that the owner signs in to with a key, or on
    `app`."""

    def __init__(
        self,
        db_session: Session,
        owner: User,
        server: _Server | None,
        app: Integration | None = None,
    ) -> None:
        if app is not None:
            self.app = app
        else:
            assert server is not None
            self.app, _ = make_mcp_integration(
                db_session,
                server_url=server.url,
                tools=(READ,),
                read_only={READ: True},
                auth_mode=IntegrationAuthMode.INDIVIDUAL,
                auth_method=IntegrationAuthMethod.API_KEY,
                header_template={"Authorization": "Bearer {api_key}"},
            )
        give_access(db_session, [self.app], turned_on_for=[owner.id])
        if app is None:
            add_connection(db_session, self.app, owner.id, _key("owner-key"))
        self.page = _Page(db_session, owner)
        self.owner = owner
        self.publish(db_session)

    def publish(self, db_session: Session) -> None:
        card = plan_page_requests(
            db_session, self.page.id, self.owner, [_spec(self.app)]
        )
        assert card is not None
        publish_page_requests__no_commit(db_session, card, approver=self.owner)
        db_session.commit()

    def run(
        self, user: User | None = None, *, name: str = REQUEST, version: int = 1
    ) -> PageRequestResult:
        return run_hosted_page_request(
            self.page.id,
            name,
            PageRequestRun(version=version),
            Response(),
            user=user or self.owner,
        )

    def refused(
        self, user: User | None = None, *, name: str = REQUEST, version: int = 1
    ) -> tuple[OnyxErrorCode, JsonValue, JsonValue]:
        """The error code of a run that gives no result, with its reason and
        cause."""
        with pytest.raises(OnyxError) as error:
            self.run(user, name=name, version=version)
        extra = error.value.extra or {}
        reason, cause = extra.get("reason"), extra.get("cause")
        assert reason is None or isinstance(reason, str)
        assert cause is None or isinstance(cause, str)
        return error.value.error_code, reason, cause

    def share(self, db_session: Session, user: User) -> None:
        share_hosted_page_with_user(
            self.page.id,
            user.id,
            HostedPageShareRequest.model_validate({"role": HostedPageRole.VIEWER}),
            user=self.owner,
            db_session=db_session,
        )

    def kept_key(self, db_session: Session) -> str:
        db_session.expire_all()
        stored = get_page_request(db_session, self.page.id, 1, REQUEST)
        assert stored is not None
        return kept_result_key(stored)


FAILED = (OnyxErrorCode.BAD_GATEWAY, Reason.FAILED.value, None)
TOO_LARGE = (OnyxErrorCode.BAD_GATEWAY, Reason.TOO_LARGE.value, None)
TIMED_OUT = (OnyxErrorCode.GATEWAY_TIMEOUT, Reason.FAILED.value, None)
IN_PROGRESS = (OnyxErrorCode.CONFLICT, "in_progress", None)


class _Runs:
    """Runs of one request in threads of their own. `all_read` is set after
    this many threads read what Onyx kept."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, readers: int) -> None:
        self.all_read = threading.Event()
        self._threads: list[threading.Thread] = []
        read_by: set[int] = set()
        read_kept = page_requests._kept_outcome

        def counted(cache: CacheBackend, key: str) -> page_requests._CallOutcome | None:
            kept = read_kept(cache, key)
            read_by.add(threading.get_ident())
            if len(read_by) >= readers:
                self.all_read.set()
            return kept

        monkeypatch.setattr(page_requests, "_kept_outcome", counted)

    def start(self, work: Callable[[], None]) -> None:
        thread = threading.Thread(target=contextvars.copy_context().run, args=(work,))
        thread.start()
        self._threads.append(thread)

    def join(self) -> None:
        for thread in self._threads:
            thread.join(timeout=30)
            assert not thread.is_alive()


def _stopped(cause: Cause) -> tuple[OnyxErrorCode, str, str]:
    return OnyxErrorCode.CONFLICT, Reason.STOPPED.value, cause.value


def test_a_run_makes_the_stored_call_on_the_owners_login(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    response = Response()
    result = run_hosted_page_request(
        dashboard.page.id, REQUEST, PageRequestRun(version=1), response, user=owner
    )
    assert (result.name, result.version, result.result) == (REQUEST, 1, {"open": 3})
    assert server.calls == [
        {
            "tool": READ,
            "arguments": {"state": "open"},
            "authorization": "Bearer owner-key",
        }
    ]
    assert response.headers["Cache-Control"] == "no-store"


def test_the_result_is_the_actions_own_output(
    db_session: Session, owner: User, server: _Server
) -> None:
    """A tool that answers with text only gives its text, parsed when it is
    JSON."""
    server.result = {"content": [{"type": "text", "text": '[{"id": 1}, {"id": 2}]'}]}
    assert _Dashboard(db_session, owner, server).run().result == [{"id": 1}, {"id": 2}]


def test_only_a_user_who_may_open_the_page_runs_its_requests(
    db_session: Session,
    owner: User,
    other: User,
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    assert dashboard.refused(other) == (OnyxErrorCode.NOT_FOUND, None, None)

    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: False)
    assert dashboard.refused() == (OnyxErrorCode.FEATURE_DISABLED, None, None)
    monkeypatch.setattr(hosted_page, "load_hosted_pages_enabled", lambda: True)

    stop_hosting_chat_artifact__no_commit(db_session, dashboard.page.id)
    db_session.commit()
    assert dashboard.refused() == (OnyxErrorCode.NOT_FOUND, None, None)
    assert server.calls == []


def test_a_viewer_of_the_page_gets_the_data_of_the_owners_login(
    db_session: Session,
    owner: User,
    other: User,
    server: _Server,
) -> None:
    """A user that the page is shared with runs a request. The call is the
    owner's, also when the viewer has a sign-in of their own."""
    dashboard = _Dashboard(db_session, owner, server)
    add_connection(db_session, dashboard.app, other.id, _key("viewer-key"))
    dashboard.share(db_session, other)
    assert dashboard.run(other).result == {"open": 3}
    assert [call["authorization"] for call in server.calls] == ["Bearer owner-key"]


class _Http:
    """The chat routes behind a real HTTP client. `caller` is the signed-in
    user of the next request."""

    def __init__(self, caller: User) -> None:
        self.caller = caller
        app = FastAPI()
        app.include_router(chat_backend.router)
        register_onyx_exception_handlers(app)
        for route in app.routes:
            if not isinstance(route, APIRoute) or "/requests/" not in route.path:
                continue
            for dependency in route.dependant.dependencies:
                if dependency.name == "user":
                    assert dependency.call is not None
                    app.dependency_overrides[dependency.call] = lambda: self.caller
        self.client = TestClient(app)

    def run(
        self, user: User, page_id: UUID, name: str = REQUEST, version: int = 1
    ) -> tuple[int, dict[str, JsonValue], str | None]:
        """The status, the JSON body and the Cache-Control header of a run of
        the request by `user`."""
        self.caller = user
        response = self.client.post(
            f"/chat/pages/{page_id}/requests/{name}/run", json={"version": version}
        )
        return (
            response.status_code,
            response.json(),
            response.headers.get("Cache-Control"),
        )


def test_the_route_runs_a_listed_request_for_a_shared_viewer_only(
    db_session: Session, owner: User, other: User, server: _Server
) -> None:
    """Over HTTP: a viewer of a shared page gets the data of the owner's
    login. A name outside the list, an older version and a user with no
    share get no data, and the user with no share gets the answer of a page
    that does not exist."""
    dashboard = _Dashboard(db_session, owner, server)
    http = _Http(other)
    no_page = http.run(other, uuid4())
    assert no_page[0] == 404
    # No share: the same answer as for no page, and no call.
    assert http.run(other, dashboard.page.id) == no_page

    dashboard.share(db_session, other)
    status, body, cache_control = http.run(other, dashboard.page.id)
    assert (status, cache_control) == (200, "no-store")
    assert (body["name"], body["version"], body["result"]) == (REQUEST, 1, {"open": 3})
    assert [call["authorization"] for call in server.calls] == ["Bearer owner-key"]

    status, body, _ = http.run(other, dashboard.page.id, name="all_issues")
    assert (status, body["reason"]) == (404, Reason.UNKNOWN_REQUEST.value)
    # The action's own name is no request of the page.
    status, body, _ = http.run(other, dashboard.page.id, name=READ)
    assert (status, body["reason"]) == (404, Reason.UNKNOWN_REQUEST.value)

    _publish_file(dashboard.page.chat)
    status, body, _ = http.run(other, dashboard.page.id, version=1)
    assert (status, body["reason"]) == (409, Reason.STALE_VERSION.value)
    assert http.run(other, dashboard.page.id, version=2)[0] == 200

    # A removed share ends the access at once, also to the kept result.
    remove_hosted_page_user_share(
        dashboard.page.id, other.id, user=owner, db_session=db_session
    )
    assert http.run(other, dashboard.page.id, version=2) == no_page
    assert len(server.calls) == 1


def test_a_name_outside_the_list_and_an_older_version_do_not_run(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    assert dashboard.refused(name="all_issues") == (
        OnyxErrorCode.NOT_FOUND,
        Reason.UNKNOWN_REQUEST.value,
        None,
    )
    # The action's own name is no request of the page.
    assert dashboard.refused(name=READ)[1] == Reason.UNKNOWN_REQUEST.value

    _publish_file(dashboard.page.chat)
    assert dashboard.refused(version=1) == (
        OnyxErrorCode.CONFLICT,
        Reason.STALE_VERSION.value,
        None,
    )
    assert dashboard.refused(version=3)[1] == Reason.STALE_VERSION.value
    assert server.calls == []
    # The new version kept the list.
    assert dashboard.run(version=2).version == 2
    assert len(server.calls) == 1


def test_a_rule_that_asks_stops_a_request_until_the_rule_goes(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    set_policy(db_session, dashboard.app.id, READ, IntegrationActionPolicyValue.ASK)
    assert dashboard.refused() == _stopped(Cause.POLICY)
    assert server.calls == []

    db_session.execute(
        delete(IntegrationActionPolicy).where(
            IntegrationActionPolicy.integration_id == dashboard.app.id
        )
    )
    db_session.commit()
    assert dashboard.run().result == {"open": 3}


def test_a_changed_action_stops_a_request_until_a_new_publish(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    schema = dict(_action(db_session, dashboard.app).input_schema or {})
    _refresh_actions(
        db_session,
        dashboard.app,
        input_schema={**schema, "required": []},
        description="The same words.",
    )
    assert dashboard.refused() == _stopped(Cause.DEFINITION_CHANGED)
    assert server.calls == []

    dashboard.publish(db_session)
    assert dashboard.run().result == {"open": 3}


def test_a_deleted_action_leaves_a_stopped_request(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    # A refresh in which the server no longer lists the tool.
    read = _action(db_session, dashboard.app)
    assert read.mcp_server_id is not None
    replace_integration_actions__no_commit(
        dashboard.app.id,
        [IntegrationActionSource.MCP],
        [],
        db_session,
        authoritative=True,
        listed_mcp_server_ids=[read.mcp_server_id],
    )
    db_session.commit()
    db_session.expire_all()

    stored = get_page_request(db_session, dashboard.page.id, 1, REQUEST)
    assert stored is not None and stored.integration_action_id is None
    assert dashboard.refused() == _stopped(Cause.ACTION_UNAVAILABLE)
    assert server.calls == []


def test_a_new_sign_in_of_the_owner_stops_a_request(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    connect_with_fields__no_commit(
        dashboard.app, owner, {"api_key": "another-account"}, db_session
    )
    set_member_on__no_commit(owner.id, dashboard.app, True, db_session)
    db_session.commit()
    assert dashboard.refused() == _stopped(Cause.CONNECTION_CHANGED)
    assert server.calls == []


def test_runs_share_one_kept_result_for_15_minutes(
    db_session: Session, owner: User, server: _Server, cache: CacheBackend
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    first = dashboard.run()
    server.result = {"content": [], "structuredContent": {"open": 4}}
    second = dashboard.run()
    assert (second.result, second.fetched_at) == ({"open": 3}, first.fetched_at)
    assert len(server.calls) == 1

    stored = get_page_request(db_session, dashboard.page.id, 1, REQUEST)
    assert stored is not None
    key = kept_result_key(stored)
    assert PAGE_REQUEST_KEPT_S == 900
    assert 0 < cache.ttl(key) <= PAGE_REQUEST_KEPT_S
    # After the 15 minutes, the next run calls again.
    cache.delete(key)
    assert dashboard.run().result == {"open": 4}
    assert len(server.calls) == 2


def test_a_stop_hides_the_kept_result(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    dashboard.run()
    set_policy(db_session, dashboard.app.id, READ, IntegrationActionPolicyValue.BLOCKED)
    assert dashboard.refused() == _stopped(Cause.POLICY)
    assert len(server.calls) == 1


def test_a_request_that_a_publish_changed_never_gets_the_old_result(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    dashboard.run()
    card = plan_page_requests(
        db_session,
        dashboard.page.id,
        owner,
        [_spec(dashboard.app, arguments={"state": "closed"})],
    )
    assert card is not None
    publish_page_requests__no_commit(db_session, card, approver=owner)
    db_session.commit()

    dashboard.run()
    assert [call["arguments"] for call in server.calls] == [
        {"state": "open"},
        {"state": "closed"},
    ]


def test_runs_of_a_request_with_no_kept_result_make_one_call(
    db_session: Session,
    owner: User,
    server: _Server,
    cache: CacheBackend,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    server.hold = threading.Event()
    monkeypatch.setattr(page_requests, "PAGE_REQUEST_WAIT_S", 30)
    count = 4
    runs = _Runs(monkeypatch, readers=count)
    results: list[PageRequestResult] = []
    for _ in range(count):
        runs.start(lambda: results.append(dashboard.run()))
    # Every run found nothing kept, and one of them makes the call.
    assert runs.all_read.wait(30) and server.got_call.wait(30)
    server.hold.set()
    runs.join()

    assert len(server.calls) == 1
    assert len(results) == count
    assert {result.fetched_at for result in results} == {results[0].fetched_at}


def test_a_run_that_waits_on_the_call_of_another_run_answers_in_progress(
    db_session: Session,
    owner: User,
    server: _Server,
    cache: CacheBackend,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    server.hold = threading.Event()
    runs = _Runs(monkeypatch, readers=1)
    results: list[PageRequestResult] = []
    runs.start(lambda: results.append(dashboard.run()))
    assert server.got_call.wait(30)

    monkeypatch.setattr(page_requests, "PAGE_REQUEST_WAIT_S", 0)
    assert dashboard.refused() == IN_PROGRESS
    assert len(server.calls) == 1

    server.hold.set()
    runs.join()
    # The next run of the caller gets what the call gave.
    assert dashboard.run().fetched_at == results[0].fetched_at
    assert len(server.calls) == 1


def test_a_request_that_stops_during_a_wait_gives_no_kept_result(
    db_session: Session,
    owner: User,
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run waits on the call of another run. The request stops before the
    call ends, so neither run gets the result of the call, and Onyx does not
    keep it."""
    dashboard = _Dashboard(db_session, owner, server)
    server.hold = threading.Event()
    monkeypatch.setattr(page_requests, "PAGE_REQUEST_WAIT_S", 30)
    runs = _Runs(monkeypatch, readers=2)
    refusals: list[tuple[OnyxErrorCode, JsonValue, JsonValue]] = []
    runs.start(lambda: refusals.append(dashboard.refused()))
    assert server.got_call.wait(30)
    runs.start(lambda: refusals.append(dashboard.refused()))
    assert runs.all_read.wait(30)

    set_policy(db_session, dashboard.app.id, READ, IntegrationActionPolicyValue.BLOCKED)
    server.hold.set()
    runs.join()
    assert refusals == [_stopped(Cause.POLICY)] * 2

    # The call's result was not kept: the next run makes a call of its own.
    db_session.rollback()
    db_session.execute(
        delete(IntegrationActionPolicy).where(
            IntegrationActionPolicy.integration_id == dashboard.app.id
        )
    )
    db_session.commit()
    server.hold = None
    assert dashboard.run().result == {"open": 3}
    assert len(server.calls) == 2


def test_an_owner_who_is_inactive_or_disconnected_hides_the_kept_result(
    db_session: Session, owner: User, server: _Server
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    dashboard.run()

    owner.is_active = False
    db_session.commit()
    assert dashboard.refused() == _stopped(Cause.OWNER_INACTIVE)
    owner.is_active = True
    db_session.commit()
    assert dashboard.run().result == {"open": 3}

    delete_connection__no_commit(db_session, dashboard.app.id, owner.id)
    db_session.commit()
    assert dashboard.refused() == _stopped(Cause.NOT_CONNECTED)
    assert len(server.calls) == 1


def test_runs_share_the_failure_of_one_call_for_a_minute(
    db_session: Session,
    owner: User,
    server: _Server,
    cache: CacheBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    server.result = {"content": [{"type": "text", "text": "No."}], "isError": True}
    server.hold = threading.Event()
    monkeypatch.setattr(page_requests, "PAGE_REQUEST_WAIT_S", 30)
    count = 3
    runs = _Runs(monkeypatch, readers=count)
    refusals: list[tuple[OnyxErrorCode, JsonValue, JsonValue]] = []
    for _ in range(count):
        runs.start(lambda: refusals.append(dashboard.refused()))
    assert runs.all_read.wait(30) and server.got_call.wait(30)
    server.hold.set()
    runs.join()
    assert refusals == [FAILED] * count
    assert len(server.calls) == 1

    # The app works again, and a run in the same minute makes no call.
    server.result = {"content": [], "structuredContent": {"open": 5}}
    assert dashboard.refused() == FAILED
    assert len(server.calls) == 1
    key = dashboard.kept_key(db_session)
    assert PAGE_REQUEST_FAILURE_KEPT_S == 60
    assert 0 < cache.ttl(key) <= PAGE_REQUEST_FAILURE_KEPT_S
    # After the minute, the next run calls again.
    cache.delete(key)
    assert dashboard.run().result == {"open": 5}
    assert len(server.calls) == 2


def test_a_result_over_the_limit_is_kept_as_long_as_a_result(
    db_session: Session,
    owner: User,
    server: _Server,
    cache: CacheBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    limit = 200
    monkeypatch.setattr(page_requests, "PAGE_REQUEST_RESULT_MAX_BYTES", limit)
    server.result = {"content": [], "structuredContent": {"rows": "x" * limit}}
    assert dashboard.refused() == TOO_LARGE
    server.result = {"content": [], "structuredContent": {"rows": "x"}}
    assert dashboard.refused() == TOO_LARGE
    assert len(server.calls) == 1
    assert (
        PAGE_REQUEST_FAILURE_KEPT_S
        < cache.ttl(dashboard.kept_key(db_session))
        <= PAGE_REQUEST_KEPT_S
    )


def test_a_call_past_the_time_limit_is_an_error(
    db_session: Session,
    owner: User,
    server: _Server,
    cache: CacheBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    monkeypatch.setattr(page_requests, "PAGE_REQUEST_CALL_TIMEOUT_S", 0.5)
    server.hold = threading.Event()
    assert dashboard.refused() == TIMED_OUT
    server.hold.set()
    server.hold = None
    # The claim of the call is free again.
    cache.delete(dashboard.kept_key(db_session))
    assert dashboard.run().result == {"open": 3}


def test_an_error_of_the_tool_setup_is_a_failed_call_without_its_text(
    db_session: Session,
    owner: User,
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(db_session, owner, server)
    secret = "Integration 12 has no API settings."

    def no_tool(*_args: object) -> None:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, secret)

    monkeypatch.setattr(page_requests, "build_action_tool", no_tool)
    with pytest.raises(OnyxError) as error:
        dashboard.run()
    assert error.value.error_code is OnyxErrorCode.BAD_GATEWAY
    assert (error.value.extra or {}).get("reason") == Reason.FAILED.value
    assert "API settings" not in error.value.detail
    assert server.calls == []


def test_an_api_request_runs_with_the_stored_arguments(
    db_session: Session, owner: User, api: _Api
) -> None:
    dashboard = _Dashboard(db_session, owner, None, api.integration(db_session))
    assert dashboard.run().result == {"open": 3}
    assert api.queries == [{"state": "open"}]


def test_an_api_response_over_the_limit_is_too_large_before_it_is_parsed(
    db_session: Session,
    owner: User,
    api: _Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The body is longer than the limit, and the JSON value in it is not:
    the limit is on the bytes that Onyx reads."""
    dashboard = _Dashboard(db_session, owner, None, api.integration(db_session))
    limit = 200
    monkeypatch.setattr(page_requests, "PAGE_REQUEST_RESULT_MAX_BYTES", limit)
    api.body = b'{"open": 3}' + b" " * limit
    assert dashboard.refused() == TOO_LARGE
    assert len(api.queries) == 1


def test_an_api_request_ends_at_the_time_limit(
    db_session: Session,
    owner: User,
    api: _Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(db_session, owner, None, api.integration(db_session))
    monkeypatch.setattr(page_requests, "PAGE_REQUEST_CALL_TIMEOUT_S", 0.5)
    api.hold = threading.Event()
    # The run returns while the API still holds its answer.
    assert dashboard.refused() == TIMED_OUT
    assert not api.answered.is_set()
