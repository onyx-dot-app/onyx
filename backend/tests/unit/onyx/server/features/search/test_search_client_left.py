"""A search stops when its client closes the connection."""

import asyncio
import json
import threading
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from onyx.auth.users import current_user
from onyx.db.enums import Permission
from onyx.error_handling.exceptions import register_onyx_exception_handlers
from onyx.llm.cancellation import check_cancelled, current_cancellation
from onyx.llm.models import ToolResult
from onyx.server.api_key_usage import check_api_key_usage
from onyx.server.features.search import api
from onyx.server.query_and_chat.token_limit import check_token_rate_limits
from onyx.server.utils_vector_db import require_vector_db
from onyx.tools.constants import SEARCH_TOOL_ID
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel

_WAIT_S = 10


async def _pass_through(
    request: Request, call_next: RequestResponseEndpoint
) -> Response:
    return await call_next(request)


@pytest.fixture
def search_tool() -> Iterator[MagicMock]:
    tool = MagicMock()
    with (
        patch.multiple(
            api,
            get_session_with_current_tenant=MagicMock(),
            get_default_llm=MagicMock(),
            check_llm_cost_limit_for_provider=MagicMock(),
            check_model_spend_limits=MagicMock(),
            get_current_search_settings=MagicMock(),
            get_default_document_index=MagicMock(),
            load_settings=MagicMock(),
            get_tools=MagicMock(
                return_value=[MagicMock(id=7, in_code_tool_id=SEARCH_TOOL_ID)]
            ),
            emit_audit_event=MagicMock(),
        ),
        patch.object(api, "SearchTool", return_value=tool) as tool_class,
    ):
        tool_class.NAME = SearchTool.NAME
        yield tool


async def _search(client_leaves: threading.Event | None) -> tuple[int, Any]:
    """POST /search over ASGI, through a middleware as in the real app. The client
    closes the connection when `client_leaves` is set."""
    user = MagicMock(effective_permissions=[Permission.BASIC_ACCESS.value])
    app = FastAPI()
    app.include_router(api.router)
    app.add_middleware(BaseHTTPMiddleware, dispatch=_pass_through)
    register_onyx_exception_handlers(app)
    app.dependency_overrides[current_user] = lambda: user
    for check in (check_token_rate_limits, check_api_key_usage, require_vector_db):
        app.dependency_overrides[check] = lambda: None
    body_sent = False
    sent: list[Any] = []

    async def receive() -> dict[str, Any]:
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": json.dumps({"query": "q"}).encode()}
        if client_leaves is None:
            await asyncio.Event().wait()
        else:
            assert await asyncio.to_thread(client_leaves.wait, _WAIT_S)
        return {"type": "http.disconnect"}

    async def send(message: Any) -> None:
        sent.append(message)

    await app(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "path": "/search",
            "raw_path": b"/search",
            "query_string": b"",
            "root_path": "",
            "scheme": "http",
            "server": ("test", 80),
            "client": ("test", 1),
            "headers": [(b"content-type", b"application/json")],
        },
        receive,
        send,
    )
    body = b"".join(message.get("body", b"") for message in sent)
    return sent[0]["status"], json.loads(body)


def test_a_search_makes_no_more_model_calls_after_its_client_left(
    search_tool: MagicMock,
) -> None:
    left = threading.Event()
    calls: list[str] = []

    def model_call(name: str) -> None:
        # Each model call makes this check first.
        check_cancelled()
        calls.append(name)

    def search(*_args: object, **_kwargs: object) -> ToolResult:
        signal = current_cancellation()
        assert signal is not None
        model_call("first")
        cancelled = threading.Event()
        with signal.on_cancel(cancelled.set):
            left.set()
            assert cancelled.wait(_WAIT_S)
        # The search makes its model calls in worker threads.
        run_functions_tuples_in_parallel(
            [(model_call, ("second",)), (model_call, ("third",))], allow_failures=True
        )
        return ToolResult(content="")

    search_tool.search.side_effect = search
    with patch.object(api, "emit_audit_event") as emit_audit_event:
        status, body = asyncio.run(_search(client_leaves=left))

    emit_audit_event.assert_not_called()
    assert calls == ["first"]
    assert status == 499
    assert body["error_code"] == "CLIENT_CLOSED_REQUEST"


def test_a_search_with_a_waiting_client_is_not_cancelled(
    search_tool: MagicMock,
) -> None:
    def search(*_args: object, **_kwargs: object) -> ToolResult:
        check_cancelled()
        return ToolResult(content="")

    search_tool.search.side_effect = search
    assert asyncio.run(_search(client_leaves=None)) == (200, {"results": []})
