"""Provider base URLs (LLM, embedding, rerank, decision, tracing, web search)
reach a loopback server on a self-hosted deployment and are refused on a
multi-tenant one, before any connection, with a 4xx error where an admin sees
it.

A local HTTP server stands in for every provider. The resolver is faked so a
name can resolve to a cluster-internal address."""

import asyncio
import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.error_handling.exceptions import OnyxError
from onyx.llm.decisions.client import DecisionClient
from onyx.llm.decisions.models import (
    DecisionProvider,
    DecisionRequest,
    PredicateQuestion,
)
from onyx.natural_language_processing.search_nlp_models import litellm_rerank
from onyx.server.manage.embedding import api as embedding_api
from onyx.server.manage.embedding.models import (
    TestEmbeddingRequest as EmbeddingTestRequest,
)
from onyx.server.manage.llm import api as llm_api
from onyx.server.manage.llm.models import OllamaModelsRequest
from onyx.server.manage.llm.models import TestLLMRequest as LLMTestRequest
from onyx.server.security import models as security_models
from onyx.tools.tool_implementations.web_search.clients.searxng_client import (
    SearXNGClient,
)
from onyx.tracing.flows import LLMFlow
from onyx.tracing.validation import validate_tracing_credentials
from onyx.utils.url import SSRFException
from shared_configs.enums import EmbeddingProvider, TracingProviderType

_INTERNAL_NAME = "llm.tools.svc.cluster.local"

_GET_RESPONSES: dict[str, object] = {
    "/v1/models": {"data": [{"id": "served-model"}]},
    "/api/tags": {"models": [{"name": "llama3"}]},
    "/v1/project": {"objects": []},
    "/config": {"brand": {"GIT_URL": "https://github.com/searxng/searxng"}},
}
_POST_RESPONSES: dict[str, object] = {
    "/api/show": {
        "model_info": {"general.architecture": "llama"},
        "capabilities": ["completion"],
    },
    "/v1/decisions": {
        "model": "served-model",
        "answers": [{"type": "predicate", "name": "check", "probability": 0.9}],
    },
    "/search": {"results": []},
    "/rerank": {"results": [{"index": 0, "relevance_score": 0.5}]},
    "/embeddings": {"data": [{"embedding": [0.1, 0.2, 0.3]}]},
}


class _Server:
    def __init__(self) -> None:
        self.paths: list[str] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, responses: dict[str, object]) -> None:
                server.paths.append(self.path)
                path = self.path.split("?")[0]
                body = json.dumps(responses.get(path, {})).encode()
                self.send_response(200 if path in responses else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                self._reply(_GET_RESPONSES)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self._reply(_POST_RESPONSES)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ARG002
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port: int = self.httpd.server_address[1]
        self.loopback = f"http://127.0.0.1:{self.port}"
        self.internal = f"http://{_INTERNAL_NAME}:{self.port}"


@pytest.fixture
def server() -> Iterator[_Server]:
    srv = _Server()
    thread = threading.Thread(target=srv.httpd.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    real_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list:
        if host == _INTERNAL_NAME:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.96.0.12", port))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=fake_getaddrinfo):
        yield srv
    srv.httpd.shutdown()
    srv.httpd.server_close()


@pytest.fixture
def self_hosted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security_models, "MULTI_TENANT", False)


@pytest.fixture
def multi_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security_models, "MULTI_TENANT", True)


def _targets(server: _Server) -> list[str]:
    return [server.loopback, server.internal]


def _assert_refused_as_field_error(error: pytest.ExceptionInfo[OnyxError]) -> None:
    assert 400 <= error.value.status_code < 500


# LLM model list


@pytest.mark.usefixtures("self_hosted")
def test_ollama_models_are_listed_from_a_loopback_server(server: _Server) -> None:
    models = llm_api.get_ollama_available_models(
        OllamaModelsRequest(api_base=server.loopback), MagicMock(), MagicMock()
    )

    assert [model.name for model in models] == ["llama3"]


@pytest.mark.usefixtures("multi_tenant")
def test_ollama_models_from_an_internal_server_are_refused(server: _Server) -> None:
    for target in _targets(server):
        with pytest.raises(OnyxError) as error:
            llm_api.get_ollama_available_models(
                OllamaModelsRequest(api_base=target), MagicMock(), MagicMock()
            )
        _assert_refused_as_field_error(error)
        assert "Invalid API base URL" in error.value.detail

    assert server.paths == []


@pytest.mark.usefixtures("self_hosted")
def test_openai_compatible_models_are_listed_from_a_loopback_server(
    server: _Server,
) -> None:
    response = llm_api._get_openai_compatible_server_response(server.loopback)

    assert response == {"data": [{"id": "served-model"}]}


@pytest.mark.usefixtures("multi_tenant")
def test_openai_compatible_models_from_an_internal_server_are_refused(
    server: _Server,
) -> None:
    for target in _targets(server):
        with pytest.raises(OnyxError) as error:
            llm_api._get_openai_compatible_server_response(target)
        _assert_refused_as_field_error(error)

    assert server.paths == []


# LLM provider test


def _llm_test_request(api_base: str) -> LLMTestRequest:
    return LLMTestRequest(
        provider="openai",
        model="gpt-4o",
        api_key="sk-test",
        api_base=api_base,
        api_key_changed=True,
        custom_config_changed=False,
    )


@pytest.mark.usefixtures("self_hosted")
def test_llm_test_reaches_a_loopback_provider(server: _Server) -> None:
    with (
        patch("onyx.server.manage.llm.api.get_llm") as get_llm,
        patch("onyx.server.manage.llm.api.test_llm", return_value=None),
    ):
        llm_api.test_llm_configuration(
            _llm_test_request(server.loopback), MagicMock(), MagicMock()
        )

    assert get_llm.call_args.kwargs["api_base"] == server.loopback


@pytest.mark.usefixtures("multi_tenant")
def test_llm_test_refuses_an_internal_provider(server: _Server) -> None:
    for target in _targets(server):
        with (
            patch("onyx.server.manage.llm.api.get_llm") as get_llm,
            pytest.raises(OnyxError) as error,
        ):
            llm_api.test_llm_configuration(
                _llm_test_request(target), MagicMock(), MagicMock()
            )
        _assert_refused_as_field_error(error)
        get_llm.assert_not_called()


@pytest.mark.usefixtures("multi_tenant")
def test_llm_test_refuses_an_internal_base_url_in_custom_config(
    server: _Server,
) -> None:
    for target in _targets(server):
        request = _llm_test_request(target).model_copy(
            update={"api_base": None, "custom_config": {"OPENAI_API_BASE": target}}
        )
        with (
            patch("onyx.server.manage.llm.api.get_llm") as get_llm,
            pytest.raises(OnyxError) as error,
        ):
            llm_api.test_llm_configuration(request, MagicMock(), MagicMock())
        _assert_refused_as_field_error(error)
        get_llm.assert_not_called()


# Embedding and rerank


def _embedding_test_request(api_url: str) -> EmbeddingTestRequest:
    return EmbeddingTestRequest(
        provider_type=EmbeddingProvider.LITELLM,
        api_key="sk-test",
        api_url=f"{api_url}/embeddings",
        model_name="embedder",
    )


@pytest.mark.usefixtures("self_hosted")
def test_embedding_test_reaches_a_loopback_provider(server: _Server) -> None:
    response = embedding_api.test_embedding_configuration(
        _embedding_test_request(server.loopback), MagicMock(), MagicMock()
    )

    assert response.dimension == 3
    assert server.paths == ["/embeddings"]


@pytest.mark.usefixtures("multi_tenant")
def test_embedding_test_refuses_an_internal_provider(server: _Server) -> None:
    for target in _targets(server):
        with pytest.raises(OnyxError) as error:
            embedding_api.test_embedding_configuration(
                _embedding_test_request(target), MagicMock(), MagicMock()
            )
        _assert_refused_as_field_error(error)

    assert server.paths == []


@pytest.mark.usefixtures("self_hosted")
def test_rerank_reaches_a_loopback_server(server: _Server) -> None:
    scores = asyncio.run(
        litellm_rerank("q", ["doc"], f"{server.loopback}/rerank", "reranker", None)
    )

    assert scores == [0.5]


@pytest.mark.usefixtures("multi_tenant")
def test_rerank_refuses_an_internal_server(server: _Server) -> None:
    for target in _targets(server):
        with pytest.raises(SSRFException):
            asyncio.run(litellm_rerank("q", ["doc"], f"{target}/rerank", "r", None))

    assert server.paths == []


# Decision model


def _decide(api_base: str) -> None:
    DecisionClient(
        provider=DecisionProvider.OPENAI,
        model="served-model",
        api_key="sk-test",
        api_base=f"{api_base}/v1",
    ).decide(
        DecisionRequest(
            input="The sky is blue.",
            questions=[PredicateQuestion(name="check", instructions="Sky?")],
        ),
        flow=LLMFlow.MODEL_VALIDATION,
    )


@pytest.mark.usefixtures("self_hosted")
def test_decision_model_reaches_a_loopback_server(server: _Server) -> None:
    _decide(server.loopback)

    assert server.paths == ["/v1/decisions"]


@pytest.mark.usefixtures("multi_tenant")
def test_decision_model_refuses_an_internal_server(server: _Server) -> None:
    for target in _targets(server):
        with pytest.raises(SSRFException):
            _decide(target)

    assert server.paths == []


# Tracing


def _validate_braintrust(api_url: str) -> None:
    validate_tracing_credentials(
        provider_type=TracingProviderType.BRAINTRUST,
        api_key="bt-key",
        config={"api_url": api_url},
    )


@pytest.mark.usefixtures("self_hosted")
def test_tracing_validation_reaches_a_loopback_server(server: _Server) -> None:
    _validate_braintrust(server.loopback)

    assert server.paths == ["/v1/project?limit=1"]


@pytest.mark.usefixtures("multi_tenant")
def test_tracing_validation_refuses_an_internal_server(server: _Server) -> None:
    for target in _targets(server):
        with pytest.raises(ValueError, match="Could not reach Braintrust"):
            _validate_braintrust(target)

    assert server.paths == []


# SearXNG


@pytest.mark.usefixtures("self_hosted")
def test_searxng_test_reaches_a_loopback_server(server: _Server) -> None:
    assert SearXNGClient(server.loopback).test_connection() == {"status": "ok"}


@pytest.mark.usefixtures("multi_tenant")
def test_searxng_test_refuses_an_internal_server(server: _Server) -> None:
    for target in _targets(server):
        with pytest.raises(OnyxError) as error:
            SearXNGClient(target).test_connection()
        _assert_refused_as_field_error(error)
        assert "Invalid SearXNG URL" in error.value.detail

    assert server.paths == []
