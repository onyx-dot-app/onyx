"""How many tool images go into one request, and what happens when the
provider rejects image input for a model that Onyx thinks takes images."""

import json
from collections.abc import Callable, Iterator, Sequence
from io import BytesIO
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import litellm
import pytest
from PIL import Image

from onyx.agents.models import AgentState, PreparedStep, RunHooks
from onyx.agents.runtime import Agent
from onyx.agents.tools import AgentTool
from onyx.chat.prompt_formatting import prepare_model_messages
from onyx.chat.tool_images import PROVIDER_REJECTED, _prepared_image, capped_positions
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.exceptions import LLMImageInputError, rejects_image_input
from onyx.llm.factory import get_llm
from onyx.llm.interfaces import GenerationContext
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    ImageContentPart,
    Message,
    TextContent,
    ToolCall,
    ToolDefinition,
    ToolResult,
    ToolResultMessage,
    UserMessage,
)
from onyx.tools.models import CustomToolCallSummary, ToolResultFile
from onyx.tracing.flows import LLMFlow
from tests.unit.onyx.agents.fakes import FakeModelClient


@pytest.mark.parametrize(
    ("images", "sent"),
    [(1, 1), (10, 10), (11, 6), (15, 10), (16, 6), (20, 10), (21, 6)],
)
def test_the_cap_leaves_out_the_oldest_images_in_groups_of_five(
    images: int, sent: int
) -> None:
    shown = capped_positions([1] * images)

    # The newest images go in, and the oldest left out change only every
    # fifth new image.
    assert shown == {(group, 0) for group in range(images - sent, images)}


def test_the_cap_counts_images_across_results_in_order() -> None:
    shown = capped_positions([3, 0, 4, 5])

    # 12 images: two over the cap leave out the five oldest.
    assert shown == {(2, 2), (2, 3), *((3, n) for n in range(5))}


def _provider_error(
    error_type: Callable[..., Exception], status: int, message: str
) -> Exception:
    return error_type(
        message=message,
        model="model",
        llm_provider="openrouter",
        response=httpx.Response(
            status, request=httpx.Request("POST", "https://llm.example.test")
        ),
    )


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            _provider_error(
                litellm.NotFoundError,
                404,
                'OpenrouterException - {"error":{"message":"No endpoints found '
                'that support image input","code":404}}',
            ),
            True,
        ),
        (
            _provider_error(
                litellm.BadRequestError,
                400,
                "OpenAIException - Invalid content type. image_url is only "
                "supported by certain models.",
            ),
            True,
        ),
        (
            _provider_error(
                litellm.BadRequestError, 400, "Image input is not supported."
            ),
            True,
        ),
        (
            _provider_error(
                litellm.BadRequestError,
                400,
                'BedrockException - {"message":"This model doesn\'t support the '
                "image content block that you provided. Update the content block "
                'and try again."}',
            ),
            True,
        ),
        (
            _provider_error(
                litellm.BadRequestError,
                400,
                'BedrockException - {"message":"This model doesn\'t support the '
                'image field for user messages. Remove image and try again."}',
            ),
            True,
        ),
        (
            # A streamed Bedrock error quotes the body as bytes.
            _provider_error(
                litellm.BadRequestError,
                400,
                'litellm.BadRequestError: BedrockException - b\'{"message":"This '
                "model doesn\\'t support the image content block that you "
                "provided. Update the content block and try again.\"}'",
            ),
            True,
        ),
        (
            _provider_error(litellm.NotFoundError, 404, "The model does not exist."),
            False,
        ),
        (
            _provider_error(
                litellm.BadRequestError, 400, "The image_url field is too long."
            ),
            False,
        ),
        (
            _provider_error(
                litellm.InternalServerError, 500, "Cannot support image input now."
            ),
            False,
        ),
    ],
)
def test_only_a_provider_rejection_of_image_input_counts(
    error: Exception, expected: bool
) -> None:
    assert rejects_image_input(error) is expected
    wrapped = RuntimeError("stream failed")
    wrapped.__cause__ = error
    assert rejects_image_input(wrapped) is expected


def _png() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def file_store() -> Iterator[None]:
    data = _png()
    store = MagicMock()
    store.read_file_record.return_value = MagicMock(file_size=len(data))
    store.read_file.side_effect = lambda *_args, **_kwargs: BytesIO(data)
    _prepared_image.cache_clear()
    with patch("onyx.chat.tool_images.get_default_file_store", return_value=store):
        yield
    _prepared_image.cache_clear()


HISTORY: list[Message] = [
    UserMessage(content="Paint a square."),
    AssistantMessage(content=[ToolCall(id="c1", name="paint", arguments={})]),
    ToolResultMessage(
        tool_call_id="c1",
        tool_name="paint",
        content=json.dumps({"tool_result": "painted"}),
        details=CustomToolCallSummary(
            tool_name="paint",
            response_type="json",
            tool_result={},
            files=[
                ToolResultFile(file_id="red-id", name="red.png", mime_type="image/png")
            ],
        ),
    ),
    AssistantMessage(content=[TextContent(text="Done.")]),
]


def _has_images(request: GenerationRequest) -> bool:
    return any(
        isinstance(part, ImageContentPart)
        for message in request.messages
        for part in (
            message.model_parts or []
            if isinstance(message, ToolResultMessage)
            else message.content
            if isinstance(message, UserMessage) and not isinstance(message.content, str)
            else []
        )
    )


def _marker_sent(request: GenerationRequest) -> bool:
    return any(
        PROVIDER_REJECTED in part.text
        for message in request.messages
        if isinstance(message, ToolResultMessage)
        for part in message.model_parts or []
        if not isinstance(part, ImageContentPart)
    )


@pytest.mark.parametrize("provider", ["anthropic", "openrouter"])
def test_a_rejected_image_input_retries_with_markers_for_the_rest_of_the_run(
    provider: str,
) -> None:
    requests: list[GenerationRequest] = []

    def reply(
        request: GenerationRequest, _signal: CancellationSignal
    ) -> AssistantMessage:
        requests.append(request)
        if _has_images(request):
            raise LLMImageInputError(
                client_error_msg="No endpoints found that support image input",
                error_code="NOT_FOUND",
                is_retryable=False,
            )
        if len(requests) == 2:
            return AssistantMessage(
                content=[ToolCall(id="c2", name="lookup", arguments={})]
            )
        return AssistantMessage(content=[TextContent(text="It is red.")])

    client = FakeModelClient(reply)
    config = client.config.model_copy(
        update={"model_provider": provider, "supports_images": True}
    )

    def assemble(messages: Sequence[Message]) -> list[Message]:
        return prepare_model_messages(messages, config)

    agent = Agent(
        client,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(messages=HISTORY),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="lookup", description="Look up.", parameters={}
                ),
                execute=lambda _: ToolResult(content="ok"),
            )
        ],
        feature=RunHooks(
            prepare_step=lambda _: PreparedStep(assemble_messages=assemble)
        ),
    )

    with patch("onyx.agents.runtime.logger") as logger:
        run = agent.start(
            background=False,
            max_steps=3,
            messages=[UserMessage(content="What color is it?")],
        )
        run.result(5)
    assert run.wait_for_idle(2)

    # The first request had the image; its retry and the next step's request
    # sent the marker, and the provider was not asked with the image again.
    assert [_has_images(request) for request in requests] == [True, False, False]
    if provider == "anthropic":
        assert all(_marker_sent(request) for request in requests[1:])
    assert run.snapshot().steps[-1].message.text == "It is red."
    logger.warning.assert_called_once()
    # The history keeps the file reference only.
    assert all(
        message.model_parts is None
        for message in agent.state.messages
        if isinstance(message, ToolResultMessage)
    )


def test_the_llm_client_raises_an_image_input_error_for_the_provider_rejection() -> (
    None
):
    def send(
        _client: httpx.Client, request: httpx.Request, **_kwargs: Any
    ) -> httpx.Response:
        return httpx.Response(
            404,
            request=request,
            json={
                "error": {
                    "message": "No endpoints found that support image input",
                    "code": 404,
                }
            },
        )

    llm = get_llm(
        provider="openrouter",
        model="deepseek/deepseek-v4-flash",
        deployment_name=None,
        api_key="test-key",
        api_base="https://openrouter.example.test/api/v1",
        max_input_tokens=100_000,
        supports_images=True,
    )
    request = GenerationRequest(
        messages=prepare_model_messages([*HISTORY[:3]], llm.config)
    )
    with (
        patch.object(httpx.Client, "send", send),
        patch("onyx.llm.multi_llm._env_injection_enabled", return_value=False),
        pytest.raises(LLMImageInputError),
    ):
        llm.invoke(request)
