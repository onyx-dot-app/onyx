"""Claude streams a tool's input as the model writes it only when the tool
sets `eager_input_streaming`. The real LiteLLM request path sends it on the
Claude platforms that take it, and a streamed input that is not valid JSON, or
that a token limit cuts off, ends as a call that cannot run."""

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from onyx.llm.exceptions import ClassifiedLLMError
from onyx.llm.factory import get_llm
from onyx.llm.models import (
    GenerationRequest,
    ToolCallDeltaEvent,
    ToolCallEndEvent,
    ToolDefinition,
    UserMessage,
)

TOOL = ToolDefinition(
    name="show_widget",
    description="Shows a visual.",
    parameters={
        "type": "object",
        "properties": {"title": {"type": "string"}, "widget_code": {"type": "string"}},
        "required": ["title", "widget_code"],
    },
)


def _anthropic_stream(fragments: list[str], stop_reason: str) -> str:
    events: list[dict[str, Any]] = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-5-5",
                "content": [],
                "stop_reason": None,
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "show_widget",
                "input": {},
            },
        },
        *(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": fragment},
            }
            for fragment in fragments
        ),
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason},
            "usage": {"output_tokens": 20},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def _serve(
    monkeypatch: pytest.MonkeyPatch,
    bodies: list[dict[str, Any]],
    fragments: list[str] | None = None,
    stop_reason: str = "tool_use",
) -> None:
    fragments = fragments or ['{"title": "dot", ', '"widget_code": "<svg/>"}']

    def send(
        _client: httpx.Client, request: httpx.Request, **_kwargs: Any
    ) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            request=request,
            headers={"content-type": "text/event-stream"},
            content=_anthropic_stream(fragments, stop_reason),
        )

    monkeypatch.setattr(httpx.Client, "send", send)


def _stream(client: Any) -> list[Any]:
    with patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False):
        return list(
            client.stream(
                GenerationRequest(
                    messages=[UserMessage(content="Draw a dot")], tools=[TOOL]
                )
            )
        )


@pytest.mark.parametrize(
    ("provider", "model", "api_base"),
    [
        ("anthropic", "claude-sonnet-5-5", None),
        ("azure_ai", "claude-sonnet-5-5", "https://example.services.ai.azure.com"),
    ],
)
def test_a_claude_request_streams_every_tool_input_eagerly(
    monkeypatch: pytest.MonkeyPatch, provider: str, model: str, api_base: str | None
) -> None:
    bodies: list[dict[str, Any]] = []
    _serve(monkeypatch, bodies)
    client = get_llm(
        provider=provider,
        model=model,
        api_base=api_base,
        api_key="test-key",
        max_input_tokens=10000,
        deployment_name=None,
    )

    _stream(client)

    assert [tool["name"] for tool in bodies[0]["tools"]] == ["show_widget"]
    assert bodies[0]["tools"][0]["eager_input_streaming"] is True


@pytest.mark.parametrize("vertex", [False, True])
def test_the_anthropic_tool_mapping_keeps_the_field(vertex: bool) -> None:
    """Vertex AI and Bedrock's invoke route map tools with the Claude API's
    mapping."""
    from litellm.llms.anthropic.chat.transformation import AnthropicConfig
    from litellm.llms.vertex_ai.vertex_ai_partner_models.anthropic.transformation import (
        VertexAIAnthropicConfig,
    )

    from onyx.llm.litellm_singleton.monkey_patches import apply_monkey_patches

    apply_monkey_patches()
    config = VertexAIAnthropicConfig() if vertex else AnthropicConfig()
    tools, _ = config._map_tools(
        [
            {
                "type": "function",
                "function": {"name": "show_widget", "parameters": TOOL.parameters},
                "eager_input_streaming": True,
            },
            {"type": "function", "function": {"name": "plain", "parameters": {}}},
        ]
    )
    assert [tool.get("eager_input_streaming") for tool in tools] == [True, None]


def _first_request_tools(
    monkeypatch: pytest.MonkeyPatch, client: Any
) -> tuple[str, str]:
    """The path and the serialized tools of the client's first request."""
    requests: list[httpx.Request] = []

    def send(
        _client: httpx.Client, request: httpx.Request, **_kwargs: Any
    ) -> httpx.Response:
        requests.append(request)
        return httpx.Response(400, request=request, json={"message": "stop"})

    monkeypatch.setattr(httpx.Client, "send", send)
    with pytest.raises(ClassifiedLLMError):
        _stream(client)
    body = json.loads(requests[0].content)
    return requests[0].url.path, json.dumps(body.get("tools") or body["toolConfig"])


# Fine-grained tool streaming lists Claude 4.6 and later; older Bedrock
# deployments can reject the field, so their tools stream buffered.
@pytest.mark.parametrize(
    ("model", "route", "eager"),
    [
        ("anthropic.claude-sonnet-5-5-v1:0", "invoke-with-response-stream", True),
        ("invoke/us.anthropic.claude-sonnet-4-6", "invoke-with-response-stream", True),
        (
            "invoke/us.anthropic.claude-sonnet-4-5-20250929-v1:0",
            "invoke-with-response-stream",
            False,
        ),
        (
            "invoke/anthropic.claude-haiku-4-5-20251001-v1:0",
            "invoke-with-response-stream",
            False,
        ),
        ("converse/anthropic.claude-sonnet-5-5-v1:0", "converse-stream", False),
    ],
)
def test_bedrock_sends_the_field_on_its_invoke_route_to_current_models_only(
    monkeypatch: pytest.MonkeyPatch, model: str, route: str, eager: bool
) -> None:
    client = get_llm(
        provider="bedrock",
        model=model,
        api_key=None,
        max_input_tokens=10000,
        deployment_name=None,
        custom_config={
            "AWS_ACCESS_KEY_ID": "AKIATEST",
            "AWS_SECRET_ACCESS_KEY": "test-secret",
            "AWS_REGION_NAME": "us-east-1",
        },
    )
    path, tools = _first_request_tools(monkeypatch, client)
    assert path.endswith(route)
    assert ('"eager_input_streaming": true' in tools) == eager


def test_an_openai_request_does_not_send_the_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = get_llm(
        provider="openai",
        model="gpt-6-luna",
        api_key="test-key",
        max_input_tokens=10000,
        deployment_name=None,
    )
    _path, tools = _first_request_tools(monkeypatch, client)
    assert "show_widget" in tools
    assert "eager_input_streaming" not in tools


def test_a_streamed_input_that_is_not_json_ends_as_a_call_that_cannot_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []
    _serve(monkeypatch, bodies, fragments=['{"title": "dot", ', '"widget_code": <svg'])
    client = get_llm(
        provider="anthropic",
        model="claude-sonnet-5-5",
        api_key="test-key",
        max_input_tokens=10000,
        deployment_name=None,
    )

    events = _stream(client)

    [end] = [event for event in events if isinstance(event, ToolCallEndEvent)]
    assert end.tool_call.argument_error is not None
    assert end.tool_call.arguments == {}


def test_a_token_limit_mid_input_ends_as_an_incomplete_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, Any]] = []
    _serve(
        monkeypatch,
        bodies,
        fragments=['{"title": "dot", ', '"widget_code": "<svg vie'],
        stop_reason="max_tokens",
    )
    client = get_llm(
        provider="anthropic",
        model="claude-sonnet-5-5",
        api_key="test-key",
        max_input_tokens=10000,
        deployment_name=None,
    )

    events = _stream(client)

    assert len([e for e in events if isinstance(e, ToolCallDeltaEvent)]) == 2
    [end] = [event for event in events if isinstance(event, ToolCallEndEvent)]
    assert not end.tool_call.arguments_complete
    assert end.tool_call.argument_error is not None
