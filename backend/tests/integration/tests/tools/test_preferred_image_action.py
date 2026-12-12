"""Integration test for requesting image generation with a preference through
the chat API. The request asks for an image and prefers the image Action."""

from sqlalchemy import select

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import Tool
from onyx.tools.models import CapabilityEntry, ToolOptions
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

_PREFERENCE = "The user selected these operations for this request: "


def test_preferred_image_action(
    basic_user: DATestUser,
    mock_llm: MockLLMScript,
    image_generation_config: DATestImageModel,  # noqa: ARG001
) -> None:
    with get_session_with_current_tenant() as db_session:
        image_generation_tool = db_session.execute(
            select(Tool).where(Tool.in_code_tool_id == "ImageGenerationTool")
        ).scalar_one_or_none()
        assert image_generation_tool is not None, "ImageGenerationTool must exist"
        image_generation_tool_id = image_generation_tool.id

    # The image call answers only a request that carries the preference.
    generate = ToolCall(
        id="call_image",
        name=ToolName.IMAGE_GENERATION.value,
        arguments={"prompt": "A small blue boat on a calm lake", "shape": "square"},
    )
    mock_llm.conversation(
        "chat",
        tool_call_reply(
            generate,
            conditions=RequestConditions(prompt_contains=[_PREFERENCE]),
        ),
        Reply(
            text="Here is your image.",
            conditions=RequestConditions(has_results_for=[generate.id]),
        ),
    )
    chat_session = ChatSessionManager.create(user_performing_action=basic_user)

    analyzed_response = ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message="Generate an image of a small blue boat on a calm lake.",
        user_performing_action=basic_user,
        tool_options=ToolOptions(
            preferred=CapabilityEntry(tool_id=image_generation_tool_id)
        ),
    )

    assert analyzed_response.error is None, "Chat response should not have an error"
    # Code mode names the operation as a program function, so the preference
    # contains the tool name in both modes.
    first_request = mock_llm.requests_in("chat")[0]
    preferred = first_request.prompt_text.split(_PREFERENCE, 1)[1].split(". ", 1)[0]
    assert ToolName.IMAGE_GENERATION.value in preferred
    assert any(
        tool.tool_name == ToolName.IMAGE_GENERATION and tool.images
        for tool in analyzed_response.used_tools
    ), "The image request should produce an image"
