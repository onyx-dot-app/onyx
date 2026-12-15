"""Image generation streams tool results through the chat API."""

from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.mock_llm import (
    MockLLMScript,
    tool_call_reply,
)
from tests.integration.common_utils.test_models import (
    DATestImageModel,
    DATestUser,
    ToolName,
)
from tests.integration.mock_services.mock_llm_server.models import (
    Reply,
    RequestConditions,
    ToolCall,
)


def test_image_generation_streaming(
    basic_user: DATestUser,
    mock_llm: MockLLMScript,
    image_generation_config: DATestImageModel,  # noqa: ARG001
) -> None:
    generate = ToolCall(
        id="call_image",
        name=ToolName.IMAGE_GENERATION.value,
        arguments={"prompt": "A sunset over the ocean", "shape": "square"},
    )
    mock_llm.conversation(
        "chat",
        tool_call_reply(generate),
        Reply(
            text="Here is your image.",
            conditions=RequestConditions(has_results_for=[generate.id]),
        ),
    )
    chat_session = ChatSessionManager.create(user_performing_action=basic_user)

    analyzed_response = ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message="Please generate an image of a beautiful sunset over the ocean.",
        user_performing_action=basic_user,
    )

    assert analyzed_response.error is None, "Chat response should not have an error"
    image_tool_results = [
        tool
        for tool in analyzed_response.used_tools
        if tool.tool_name == ToolName.IMAGE_GENERATION
    ]
    assert len(image_tool_results) == 1, "Should have image generation tool results"
    assert len(image_tool_results[0].images) == 1, "Should have generated one image"
