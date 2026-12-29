import asyncio
import threading
from collections.abc import Iterator
from contextvars import ContextVar

import httpx
import pytest
from anyio import to_thread
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Response
from fastapi.exceptions import ResponseValidationError
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, field_validator

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import (
    OnyxError,
    register_onyx_exception_handlers,
)
from onyx.server.route_threads import validate_responses_in_handler_thread


class _Item(BaseModel):
    name: str
    note: str | None = None


def _client(router: APIRouter) -> TestClient:
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(validate_responses_in_handler_thread(router))
    return TestClient(app)


def test_response_is_validated_in_the_thread_of_the_handler() -> None:
    threads: list[int] = []

    class Recorded(BaseModel):
        name: str

        @field_validator("name")
        @classmethod
        def record(cls, value: str) -> str:
            threads.append(threading.get_ident())
            return value

    router = APIRouter()

    @router.get("/item", response_model=Recorded)
    def read_item() -> dict[str, str]:
        threads.append(threading.get_ident())
        return {"name": "a"}

    assert _client(router).get("/item").json() == {"name": "a"}
    handler_thread, *validation_threads = threads
    assert validation_threads == [handler_thread]


def test_sync_route_keeps_its_response_options() -> None:
    router = APIRouter()

    def tag() -> str:
        return "tag"

    @router.post("/item", status_code=201, response_model_exclude_unset=True)
    def create_item(item: _Item, response: Response, tag: str = Depends(tag)) -> _Item:
        response.headers["X-Tag"] = tag
        response.set_cookie("seen", "1")
        return item

    created = _client(router).post("/item", json={"name": "a"})
    assert (created.status_code, created.json()) == (201, {"name": "a"})
    assert created.headers["X-Tag"] == "tag"
    assert created.cookies["seen"] == "1"


def test_response_object_and_empty_response_pass_through() -> None:
    router = APIRouter()

    @router.get("/text")
    def read_text() -> Response:
        return Response("plain", media_type="text/plain")

    @router.delete("/item", status_code=204)
    def delete_item() -> None:
        return None

    client = _client(router)
    assert client.get("/text").text == "plain"
    deleted = client.delete("/item")
    assert (deleted.status_code, deleted.content) == (204, b"")


def test_errors_of_the_handler_and_of_the_validation_reach_the_client() -> None:
    router = APIRouter()

    @router.get("/missing")
    def read_missing() -> _Item:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "No item")

    @router.get("/invalid", response_model=_Item)
    def read_invalid() -> dict[str, int]:
        return {"other": 1}

    client = _client(router)
    assert client.get("/missing").status_code == 404
    with pytest.raises(ResponseValidationError):
        client.get("/invalid")


def test_the_original_router_does_not_change() -> None:
    router = APIRouter()

    @router.get("/item")
    def read_item() -> _Item:
        return _Item(name="a")

    first = validate_responses_in_handler_thread(router)
    second = validate_responses_in_handler_thread(router)
    assert [route.endpoint for route in router.routes] == [read_item]  # ty: ignore[unresolved-attribute]
    assert len(first.routes) == len(second.routes) == 1


_TENANT: ContextVar[str] = ContextVar("tenant", default="none")


class _LazyRow:
    """Like an ORM row: the note loads on first use and needs the session. It
    records the tenant and the thread of that load."""

    def __init__(self, session: dict[str, bool], loads: list[tuple[str, int]]) -> None:
        self.name = "a"
        self._session = session
        self._loads = loads

    @property
    def note(self) -> str:
        assert self._session["open"]
        self._loads.append((_TENANT.get(), threading.get_ident()))
        return "loaded"


class _LazyItem(_Item):
    model_config = ConfigDict(from_attributes=True)


def test_lazy_fields_load_once_in_the_open_session_and_the_tenant() -> None:
    router = APIRouter()
    loads: list[tuple[str, int]] = []
    handler_threads: list[int] = []

    def open_session() -> Iterator[dict[str, bool]]:
        session = {"open": True}
        yield session
        session["open"] = False

    async def pin_tenant() -> None:
        _TENANT.set("tenant_1")

    @router.get(
        "/item", response_model=list[_LazyItem], dependencies=[Depends(pin_tenant)]
    )
    def read_item(
        session: dict[str, bool] = Depends(open_session),
    ) -> list[_LazyRow]:
        handler_threads.append(threading.get_ident())
        return [_LazyRow(session, loads)]

    response = _client(router).get("/item")
    assert response.json() == [{"name": "a", "note": "loaded"}]
    assert loads == [("tenant_1", handler_threads[0])]


def test_stream_of_a_sync_route_is_not_read_in_the_handler() -> None:
    router = APIRouter()
    steps: list[str] = []

    @router.get("/stream")
    def read_stream() -> StreamingResponse:
        def body() -> Iterator[bytes]:
            for part in (b"a", b"b"):
                steps.append(part.decode())
                yield part

        response = StreamingResponse(body())
        steps.append("returned")
        return response

    assert _client(router).get("/stream").content == b"ab"
    assert steps == ["returned", "a", "b"]


def test_a_request_never_holds_one_thread_while_it_waits_for_another() -> None:
    """All kinds of thread work of a request finish with a pool of one thread."""
    router = APIRouter()

    def session() -> Iterator[str]:
        yield "a"

    def check(name: str = Depends(session)) -> str:
        return name

    @router.get("/item")
    def read_item(background: BackgroundTasks, name: str = Depends(check)) -> _Item:
        background.add_task(lambda: None)
        return _Item(name=name)

    @router.get("/stream")
    def read_stream(name: str = Depends(check)) -> StreamingResponse:
        return StreamingResponse(iter([name.encode()]))

    app = FastAPI()
    app.include_router(validate_responses_in_handler_thread(router))

    async def burst() -> list[int]:
        to_thread.current_default_thread_limiter().total_tokens = 1
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://onyx"
        ) as client:
            requests = [client.get(path) for path in ("/item", "/stream") * 10]
            responses = await asyncio.wait_for(asyncio.gather(*requests), 10)
        return [response.status_code for response in responses]

    assert asyncio.run(burst()) == [200] * 20
