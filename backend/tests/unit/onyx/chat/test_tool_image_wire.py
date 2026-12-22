"""The request that a provider gets for the images of a step's tool results,
through prompt assembly, Onyx's LLM client and LiteLLM's conversion, read from
the HTTP body. A route that takes images in a tool result (the OpenAI Responses
bridge, Anthropic, Bedrock and Gemini) gets each image in the result of its
call. On OpenAI Chat Completions, every tool result stays, and the images
follow them in one user message."""

import base64
import json
from collections.abc import Generator, Iterator
from io import BytesIO
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from PIL import Image

from onyx.agents.execution_records import messages_for_model
from onyx.chat.prompt_formatting import prepare_model_messages
from onyx.chat.tool_images import _prepared_image
from onyx.llm.factory import get_llm
from onyx.llm.interfaces import LLM, LLMConfig
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    ToolCall,
    ToolDefinition,
    ToolResultMessage,
    UserMessage,
)
from onyx.llm.multi_llm import _prompt_to_dicts, prepare_request_messages
from onyx.llm.well_known_providers.constants import PORTKEY_API_MODE_CONFIG_KEY
from onyx.tools.models import CustomToolCallSummary, ToolResultFile


def _png(color: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, format="PNG")
    return buffer.getvalue()


IMAGES = {"red-id": _png("red"), "blue-id": _png("blue")}
TOOLS = [
    ToolDefinition(
        name="paint", description="Paints a square.", parameters={"type": "object"}
    )
]


@pytest.fixture(autouse=True)
def file_store() -> Iterator[None]:
    """A file store with the two images."""
    store = MagicMock()
    store.read_file_record.side_effect = lambda file_id: MagicMock(
        file_size=len(IMAGES[file_id])
    )
    store.read_file.side_effect = lambda file_id, **_kwargs: BytesIO(IMAGES[file_id])
    _prepared_image.cache_clear()
    with patch("onyx.chat.tool_images.get_default_file_store", return_value=store):
        yield
    _prepared_image.cache_clear()


def _result(call_id: str, file_id: str) -> ToolResultMessage:
    return ToolResultMessage(
        tool_call_id=call_id,
        tool_name="paint",
        content=json.dumps({"tool_result": f"painted {call_id}"}),
        details=CustomToolCallSummary(
            tool_name="paint",
            response_type="json",
            tool_result={},
            files=[
                ToolResultFile(
                    file_id=file_id, name=f"{file_id}.png", mime_type="image/png"
                )
            ],
        ),
    )


HISTORY = [
    UserMessage(content="Paint two squares."),
    AssistantMessage(
        content=[
            ToolCall(id="c1", name="paint", arguments={}),
            ToolCall(id="c2", name="paint", arguments={}),
        ]
    ),
    _result("c1", "red-id"),
    _result("c2", "blue-id"),
]


@pytest.fixture
def sent() -> Generator[list[dict[str, Any]], None, None]:
    """The JSON body of each HTTP request; the provider answers `reply`."""
    bodies: list[dict[str, Any]] = []
    replies: dict[str, dict[str, Any]] = {
        "/chat/completions": {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": "vision-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Red and blue."},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        },
        "/v1/messages": {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-4-5",
            "content": [{"type": "text", "text": "Red and blue."}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
        "/responses": {
            "id": "resp_1",
            "object": "response",
            "created_at": 1,
            "status": "completed",
            "model": "gpt-6-luna",
            "output": [
                {
                    "type": "message",
                    "id": "msg_1",
                    "status": "completed",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "Red and blue.",
                            "annotations": [],
                        }
                    ],
                }
            ],
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
            "usage": {
                "input_tokens": 1,
                "output_tokens": 1,
                "total_tokens": 2,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 0},
            },
        },
        "/converse": {
            "output": {
                "message": {"role": "assistant", "content": [{"text": "Red and blue."}]}
            },
            "stopReason": "end_turn",
            "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
            "metrics": {"latencyMs": 1},
        },
    }

    def send(
        _client: httpx.Client, request: httpx.Request, **_kwargs: Any
    ) -> httpx.Response:
        bodies.append(json.loads(request.content))
        [reply] = [
            body for path, body in replies.items() if request.url.path.endswith(path)
        ]
        return httpx.Response(200, request=request, json=reply)

    with (
        patch.object(httpx.Client, "send", send),
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False),
    ):
        yield bodies


def _invoke(llm: LLM, tools: list[ToolDefinition]) -> None:
    messages = messages_for_model(prepare_model_messages(HISTORY, llm.config))
    with patch.object(llm, "_track_llm_cost"):
        message = llm.invoke(GenerationRequest(messages=messages, tools=tools))
    assert message.text == "Red and blue."


def _image_bytes(data_url: str) -> bytes:
    return base64.b64decode(data_url.split(",", 1)[1])


def test_openai_chat_completions_gets_the_images_after_both_tool_messages(
    sent: list[dict[str, Any]],
) -> None:
    llm = get_llm(
        provider="openai_compatible",
        model="vision-model",
        deployment_name=None,
        api_key="test-key",
        api_base="https://llm.example.test/v1",
        max_input_tokens=100_000,
        supports_images=True,
    )

    _invoke(llm, TOOLS)

    [body] = sent
    *_, assistant, first, second, images = body["messages"]
    assert [call["id"] for call in assistant["tool_calls"]] == ["c1", "c2"]
    assert (first["role"], first["tool_call_id"]) == ("tool", "c1")
    assert (second["role"], second["tool_call_id"]) == ("tool", "c2")
    assert images["role"] == "user"
    parts = images["content"]
    assert [part["type"] for part in parts] == ["text", "image_url"] * 2
    assert "red-id" in parts[0]["text"]
    assert _image_bytes(parts[1]["image_url"]["url"]) == IMAGES["red-id"]
    assert _image_bytes(parts[3]["image_url"]["url"]) == IMAGES["blue-id"]


def test_openai_responses_gets_each_image_in_its_function_call_output(
    sent: list[dict[str, Any]],
) -> None:
    llm = get_llm(
        provider="openai",
        model="gpt-6-luna",
        deployment_name=None,
        api_key="test-key",
        max_input_tokens=100_000,
        supports_images=True,
    )

    _invoke(llm, TOOLS)

    [body] = sent
    outputs = [
        item for item in body["input"] if item.get("type") == "function_call_output"
    ]
    assert [item["call_id"] for item in outputs] == ["c1", "c2"]
    for output, file_id in zip(outputs, ["red-id", "blue-id"], strict=True):
        parts = output["output"]
        assert [part["type"] for part in parts] == [
            "input_text",
            "input_text",
            "input_image",
        ]
        assert file_id in parts[1]["text"]
        assert _image_bytes(parts[2]["image_url"]) == IMAGES[file_id]
    # No message after the tool results carries the images.
    assert body["input"][-1] is outputs[-1]


def test_anthropic_gets_each_image_in_its_tool_result(
    sent: list[dict[str, Any]],
) -> None:
    llm = get_llm(
        provider="anthropic",
        model="claude-haiku-4-5",
        deployment_name=None,
        api_key="test-key",
        max_input_tokens=100_000,
    )

    _invoke(llm, TOOLS)

    [body] = sent
    *_, assistant, turn = body["messages"]
    assert [
        block["id"] for block in assistant["content"] if block["type"] == "tool_use"
    ] == ["c1", "c2"]
    assert turn["role"] == "user"
    blocks = turn["content"]
    assert [block["type"] for block in blocks] == ["tool_result", "tool_result"]
    for block, call_id, file_id in zip(
        blocks, ["c1", "c2"], ["red-id", "blue-id"], strict=True
    ):
        assert block["tool_use_id"] == call_id
        content = block["content"]
        assert [part["type"] for part in content] == ["text", "text", "image"]
        assert file_id in content[1]["text"]
        assert base64.b64decode(content[2]["source"]["data"]) == IMAGES[file_id]


def _bedrock(monkeypatch: pytest.MonkeyPatch) -> LLM:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-key-id")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setenv("AWS_REGION_NAME", "us-east-1")
    return get_llm(
        provider="bedrock",
        model="anthropic.claude-sonnet-4-20250514-v1:0",
        deployment_name=None,
        api_key=None,
        max_input_tokens=100_000,
    )


def _bedrock_images(blocks: list[dict[str, Any]]) -> list[bytes]:
    return [
        base64.b64decode(block["image"]["source"]["bytes"])
        for block in blocks
        if "image" in block
    ]


def test_bedrock_gets_each_image_in_its_tool_result_without_a_bridge_turn(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _invoke(_bedrock(monkeypatch), TOOLS)

    [body] = sent
    # No assistant turn between the tool results and the images.
    assert [message["role"] for message in body["messages"]] == [
        "user",
        "assistant",
        "user",
    ]
    assert "Please continue" not in json.dumps(body)
    results = [block["toolResult"] for block in body["messages"][2]["content"]]
    assert [result["toolUseId"] for result in results] == ["c1", "c2"]
    for result, file_id in zip(results, ["red-id", "blue-id"], strict=True):
        assert _bedrock_images(result["content"]) == [IMAGES[file_id]]
    assert "toolConfig" in body


def test_bedrock_without_tools_keeps_the_images_after_the_result_text(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _invoke(_bedrock(monkeypatch), [])

    [body] = sent
    # Without tools, the results go as text with their images, and no tool
    # block is sent.
    assert [message["role"] for message in body["messages"]] == [
        "user",
        "assistant",
        "user",
    ]
    blocks = body["messages"][2]["content"]
    text = "".join(block.get("text", "") for block in blocks)
    assert "[Tool Result] id=c1" in text
    assert "[Tool Result] id=c2" in text
    assert text.index("red-id") < text.index("[Tool Result] id=c2")
    assert "toolResult" not in json.dumps(body)
    assert "toolUse" not in json.dumps(body)
    assert _bedrock_images(blocks) == [IMAGES["red-id"], IMAGES["blue-id"]]


def test_gemini_on_vertex_gets_each_image_with_its_function_response() -> None:
    from litellm.llms.vertex_ai.gemini.transformation import (
        _gemini_convert_messages_with_history,
    )

    config = LLMConfig(
        model_provider="vertex_ai",
        model_name="gemini-3-flash-preview",
        temperature=0,
        max_input_tokens=100_000,
        supports_images=True,
    )
    request = GenerationRequest(
        messages=messages_for_model(prepare_model_messages(HISTORY, config)),
        tools=TOOLS,
    )
    messages, _ = prepare_request_messages(request, config)

    # LiteLLM types its messages as TypedDicts; Onyx sends plain dicts.
    provider_messages: Any = _prompt_to_dicts(messages)
    contents: Any = _gemini_convert_messages_with_history(messages=provider_messages)

    *_, turn = contents
    responses = [part["function_response"] for part in turn["parts"]]
    assert len(responses) == 2
    for response, file_id in zip(responses, ["red-id", "blue-id"], strict=True):
        assert file_id in response["response"]["content"]
        # Gemini takes the media of a function response inside it.
        assert [
            base64.b64decode(part["inline_data"]["data"]) for part in response["parts"]
        ] == [IMAGES[file_id]]


@pytest.mark.parametrize(
    ("provider", "model", "custom_config", "expected"),
    [
        ("openai", "gpt-6-luna", None, True),
        ("azure", "gpt-6-luna", None, True),
        ("anthropic", "claude-haiku-4-5", None, True),
        ("bedrock", "anthropic.claude-sonnet-4-20250514-v1:0", None, True),
        ("bedrock_converse", "amazon.nova-pro-v1:0", None, True),
        ("bedrock", "us.amazon.nova-2-lite-v1:0", None, True),
        # Bedrock rejects an image in a Pixtral tool result; Llama goes the
        # same safe way.
        ("bedrock", "us.mistral.pixtral-large-2502-v1:0", None, False),
        ("bedrock", "us.meta.llama4-maverick-17b-instruct-v1:0", None, False),
        ("vertex_ai", "gemini-3-flash-preview", None, True),
        ("vertex_ai", "gemini-3.1-pro-preview", None, True),
        ("vertex_ai", "gemini-helium", None, True),
        # Gemini 2.x takes the request but does not see the image.
        ("vertex_ai", "gemini-2.5-flash", None, False),
        ("vertex_ai", "gemini-2.5-pro", None, False),
        ("vertex_ai", "claude-sonnet-4", None, True),
        ("vertex_ai", "meta/llama-4-maverick", None, False),
        ("portkey", "gpt-6-luna", {PORTKEY_API_MODE_CONFIG_KEY: "responses"}, True),
        (
            "portkey",
            "claude-haiku-4-5",
            {PORTKEY_API_MODE_CONFIG_KEY: "messages"},
            True,
        ),
        (
            "portkey",
            "gpt-6-luna",
            {PORTKEY_API_MODE_CONFIG_KEY: "chat_completions"},
            False,
        ),
        ("openrouter", "openai/gpt-6-luna", None, False),
        ("openai_compatible", "gpt-6-luna", None, False),
        ("ollama_chat", "llava", None, False),
        ("lm_studio", "qwen2.5-vl", None, False),
        ("azure", "my-deployment", None, False),
    ],
)
def test_only_routes_that_take_images_in_a_tool_result_get_them_there(
    provider: str, model: str, custom_config: dict[str, str] | None, expected: bool
) -> None:
    config = LLMConfig(
        model_provider=provider,
        model_name=model,
        temperature=0,
        max_input_tokens=100_000,
        custom_config=custom_config,
    )

    assert config.tool_results_take_images is expected
