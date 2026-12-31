import asyncio
import time
from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from model_server import encoders, warm_up
from model_server.encoders import router as encoders_router
from model_server.management_endpoints import router as management_router
from model_server.warm_up import warm_up_query_model
from shared_configs.enums import EmbedTextType
from shared_configs.model_server_models import EmbedRequest, QueryModel

_QUERY_MODEL = QueryModel(
    model_name="custom/embedding-model",
    max_context_length=512,
    last_query_at=time.time(),
)
_LOAD_MODEL = "model_server.warm_up.get_embedding_model_off_loop"


@pytest.fixture(autouse=True)
def _no_query_yet() -> Iterator[None]:
    with patch.object(encoders, "_LAST_QUERY_MODEL", None):
        yield


def _peer(payload: object) -> MagicMock:
    response = MagicMock()
    response.json.return_value = payload
    return MagicMock(return_value=response)


def _client(warm_up_task: MagicMock | None) -> TestClient:
    app = FastAPI()
    app.include_router(management_router)
    app.include_router(encoders_router)
    app.state.query_model_warm_up = warm_up_task
    return TestClient(app)


async def _embed(model_name: str, text_type: EmbedTextType) -> None:
    with patch("model_server.encoders.embed_text", AsyncMock(return_value=[[0.1]])):
        await encoders.process_embed_request(
            EmbedRequest(
                texts=["hello"],
                model_name=model_name,
                max_context_length=512,
                normalize_embeddings=True,
                text_type=text_type,
            )
        )


@pytest.mark.asyncio
async def test_loads_the_query_model_of_the_running_server() -> None:
    with (
        patch.object(warm_up.requests, "get", _peer(_QUERY_MODEL.model_dump())),
        patch(_LOAD_MODEL, AsyncMock()) as load,
    ):
        await warm_up_query_model()
    load.assert_awaited_once_with("custom/embedding-model", 512)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "get",
    [
        _peer(None),
        _peer({"detail": "Not Found"}),
        MagicMock(side_effect=requests.ConnectionError("refused")),
    ],
    ids=["no-query-yet", "unknown-answer", "no-running-server"],
)
async def test_loads_nothing_when_no_server_names_a_model(get: MagicMock) -> None:
    with (
        patch.object(warm_up.requests, "get", get),
        patch(_LOAD_MODEL, AsyncMock()) as load,
    ):
        await warm_up_query_model()
    load.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_or_endless_load_ends_the_warm_up() -> None:
    async def never_loads(*_: object) -> None:
        await asyncio.Event().wait()

    with (
        patch.object(warm_up.requests, "get", _peer(_QUERY_MODEL.model_dump())),
        patch.object(warm_up, "WARM_UP_TIMEOUT_SECONDS", 0.05),
    ):
        with patch(_LOAD_MODEL, never_loads):
            await warm_up_query_model()
        with patch(_LOAD_MODEL, AsyncMock(side_effect=OSError("no such model"))):
            await warm_up_query_model()


def test_only_the_readiness_probe_waits_for_the_load() -> None:
    task = MagicMock()
    client = _client(task)
    task.done.return_value = False
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/health?ready=true").status_code == 503
    task.done.return_value = True
    assert client.get("/api/health?ready=true").status_code == 200


def test_a_server_without_a_warm_up_is_ready() -> None:
    assert _client(None).get("/api/health?ready=true").status_code == 200


@pytest.mark.asyncio
async def test_reports_the_model_of_the_last_query() -> None:
    client = _client(None)
    assert client.get("/encoder/query-model").json() is None

    await _embed("old/model", EmbedTextType.QUERY)
    await _embed("new/model", EmbedTextType.QUERY)
    await _embed("future/model", EmbedTextType.PASSAGE)

    assert client.get("/encoder/query-model").json()["model_name"] == "new/model"


async def _warm_up_from(answer: object) -> object:
    """Start a new server that asks one with this answer. Returns its own answer."""
    with (
        patch.object(encoders, "_LAST_QUERY_MODEL", None),
        patch.object(warm_up.requests, "get", _peer(answer)),
        patch(_LOAD_MODEL, AsyncMock()),
    ):
        await warm_up_query_model()
        return _client(None).get("/encoder/query-model").json()


@pytest.mark.asyncio
async def test_a_warm_server_without_a_query_names_the_model() -> None:
    a = _QUERY_MODEL.model_dump()
    b = await _warm_up_from(a)
    c = await _warm_up_from(b)
    assert a == b == c


@pytest.mark.asyncio
async def test_a_model_without_queries_is_forgotten() -> None:
    old = _QUERY_MODEL.model_copy(update={"last_query_at": time.time() - 8 * 86400})
    assert await _warm_up_from(old.model_dump()) is None


@pytest.mark.asyncio
async def test_a_query_during_the_load_wins() -> None:
    async def load(*_: object) -> None:
        await _embed("new/model", EmbedTextType.QUERY)

    with (
        patch.object(warm_up.requests, "get", _peer(_QUERY_MODEL.model_dump())),
        patch(_LOAD_MODEL, load),
    ):
        await warm_up_query_model()
    answer = _client(None).get("/encoder/query-model").json()
    assert answer["model_name"] == "new/model"
