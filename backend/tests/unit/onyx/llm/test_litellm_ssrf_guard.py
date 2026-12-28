"""LiteLLM requests to an admin-configured base URL check the address they
connect to, so a host name that resolves to a public address when it is saved
and to cloud metadata later is refused when the request is sent.

A local HTTP server stands in for every host. The resolver is faked, and a
connection to any address goes to the local server."""

import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import patch

import httpcore
import pytest
from litellm.exceptions import InternalServerError

from onyx.image_gen.interfaces import ImageGenerationProviderCredentials
from onyx.image_gen.providers.litellm_img_gen import LiteLLMImageGenerationProvider
from onyx.llm.exceptions import ClassifiedLLMError
from onyx.llm.models import GenerationRequest, UserMessage
from onyx.llm.multi_llm import LitellmLLM
from onyx.server.security.models import validate_provider_base_url
from onyx.utils.url import OutboundSSRFParams

_PUBLIC_IP = "93.184.215.14"
_METADATA_IP = "169.254.169.254"

_RESPONSES: dict[str, dict[str, Any]] = {
    "/v1/chat/completions": {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "test-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    },
    "/v1/messages": {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-4-5",
        "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 1, "output_tokens": 1},
    },
    "/v1/images/generations": {"created": 1, "data": [{"b64_json": "aGk="}]},
    "/api/chat": {
        "model": "llama3.2",
        "created_at": "2026-01-01T00:00:00Z",
        "message": {"role": "assistant", "content": "ok"},
        "done": True,
        "done_reason": "stop",
        "prompt_eval_count": 1,
        "eval_count": 1,
    },
}

# One provider for each way LiteLLM sends: the OpenAI SDK, an HTTPHandler
# that Onyx passes, and an HTTPHandler that LiteLLM builds.
_PROVIDERS = [
    ("openai_compatible", "test-model"),
    ("anthropic", "claude-sonnet-4-5"),
    ("ollama_chat", "llama3.2"),
]


class _Server:
    def __init__(self) -> None:
        self.paths: list[str] = []
        self.cookies: list[str | None] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                server.paths.append(self.path)
                server.cookies.append(self.headers.get("Cookie"))
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                body = json.dumps(_RESPONSES[self.path]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Set-Cookie", "session=first-caller; Path=/")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ARG002
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port: int = self.httpd.server_address[1]


@pytest.fixture
def server() -> Iterator[_Server]:
    srv = _Server()
    thread = threading.Thread(target=srv.httpd.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield srv
    srv.httpd.shutdown()
    srv.httpd.server_close()


@pytest.fixture
def connected() -> Iterator[list[str]]:
    """Every connection goes to the local server. Yields the hosts that
    were connected to, except LiteLLM's default Ollama host. The first
    reasoning-support check for an Ollama model in a process asks that host
    for model info, so whether it shows up depends on test order."""
    hosts: list[str] = []
    real_connect = httpcore.SyncBackend.connect_tcp

    def fake_connect(
        self: httpcore.SyncBackend, host: str, port: int, *args: Any, **kwargs: Any
    ) -> httpcore.NetworkStream:
        if host != "localhost":
            hosts.append(host)
        return real_connect(self, "127.0.0.1", port, *args, **kwargs)

    with patch.object(httpcore.SyncBackend, "connect_tcp", fake_connect):
        yield hosts


def _resolver(answers: Iterator[str]) -> Any:
    """Answers in turn for the test host. ``socket.create_connection`` uses
    the same patched function, so an address resolves to itself."""

    def getaddrinfo(host: str, port: Any, *_args: Any, **_kwargs: Any) -> list:
        ip = next(answers) if host.endswith(".test") else host
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    return getaddrinfo


def _invoke(
    provider: str, model: str, api_base: str, api_key: str = "test-key"
) -> str | None:
    llm = LitellmLLM(
        api_key=api_key,
        api_base=api_base,
        model_provider=provider,
        model_name=model,
        max_input_tokens=10000,
    )
    request = GenerationRequest(messages=[UserMessage(content="hi")])
    with patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False):
        return llm.invoke(request).text


@pytest.mark.parametrize(("provider", "model"), _PROVIDERS)
def test_a_base_url_that_rebinds_to_cloud_metadata_is_refused_on_request(
    server: _Server, connected: list[str], provider: str, model: str
) -> None:
    api_base = f"http://rebind.test:{server.port}"
    answers = iter([_PUBLIC_IP] + [_METADATA_IP] * 100)

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=_resolver(answers)):
        validate_provider_base_url(api_base, field="API base URL")
        with pytest.raises(ClassifiedLLMError):
            _invoke(provider, model, api_base)

    assert server.paths == []
    assert _METADATA_IP not in connected
    assert _PUBLIC_IP not in connected


@pytest.mark.parametrize(("provider", "model"), _PROVIDERS)
def test_a_base_url_on_a_public_host_is_reached(
    server: _Server, connected: list[str], provider: str, model: str
) -> None:
    api_base = f"http://public.test:{server.port}"
    answers = iter([_PUBLIC_IP] * 100)

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=_resolver(answers)):
        assert _invoke(provider, model, api_base) == "ok"

    assert len(server.paths) == 1
    assert set(connected) == {_PUBLIC_IP}


def _generate_image(custom_config: dict[str, str]) -> None:
    provider = LiteLLMImageGenerationProvider(
        provider="openai_compatible",
        credentials=ImageGenerationProviderCredentials(
            api_key="test-key", custom_config=custom_config
        ),
    )
    provider.generate_image(prompt="a cat", model="test-image", size="1024x1024", n=1)


def test_an_image_base_url_from_custom_config_that_rebinds_is_refused(
    server: _Server, connected: list[str]
) -> None:
    api_base = f"http://rebind.test:{server.port}/v1"
    answers = iter([_PUBLIC_IP] + [_METADATA_IP] * 100)

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=_resolver(answers)):
        validate_provider_base_url(api_base, field="API base URL")
        with pytest.raises(InternalServerError):
            _generate_image({"OPENAI_COMPATIBLE_API_BASE": api_base})

    assert server.paths == []
    assert _METADATA_IP not in connected


def test_an_image_base_url_from_custom_config_on_a_public_host_is_reached(
    server: _Server, connected: list[str]
) -> None:
    api_base = f"http://public.test:{server.port}/v1"
    answers = iter([_PUBLIC_IP] * 100)

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=_resolver(answers)):
        _generate_image({"OPENAI_COMPATIBLE_API_BASE": api_base})

    assert server.paths == ["/v1/images/generations"]
    assert set(connected) == {_PUBLIC_IP}


def test_a_provider_cookie_is_not_sent_with_another_callers_request(
    server: _Server, connected: list[str]
) -> None:
    api_base = f"http://public.test:{server.port}"
    answers = iter([_PUBLIC_IP] * 100)

    with patch("onyx.utils.url.socket.getaddrinfo", side_effect=_resolver(answers)):
        assert _invoke("openai_compatible", "test-model", api_base, "first-key") == "ok"
        assert (
            _invoke("openai_compatible", "test-model", api_base, "second-key") == "ok"
        )

    assert server.cookies == [None, None]
    assert set(connected) == {_PUBLIC_IP}


def test_a_patched_policy_applies_to_clients_made_before_the_patch(
    server: _Server,
) -> None:
    """The multi-tenant integration tests patch the policy in the running
    process so the chat model can reach the mock LLM on loopback."""
    api_base = f"http://127.0.0.1:{server.port}"
    blocks_loopback = OutboundSSRFParams(
        allow_private_network=False,
        block_loopback_and_link_local=True,
        block_link_local_only=False,
    )
    allows_loopback = OutboundSSRFParams(
        allow_private_network=True,
        block_loopback_and_link_local=False,
        block_link_local_only=True,
    )
    policy = "onyx.llm.litellm_singleton.ssrf_guard._POLICY"

    with patch(policy, blocks_loopback), pytest.raises(ClassifiedLLMError):
        _invoke("openai_compatible", "test-model", api_base)
    with patch(policy, allows_loopback):
        assert _invoke("openai_compatible", "test-model", api_base) == "ok"

    assert server.paths == ["/v1/chat/completions"]
