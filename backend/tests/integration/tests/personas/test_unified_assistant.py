"""Integration tests for the unified assistant."""

from tests.integration.common_utils.managers.persona import PersonaManager
from tests.integration.common_utils.test_models import DATestUser


def test_unified_assistant(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """Combined test verifying unified assistant existence, tools, and starter messages."""
    personas = PersonaManager.get_all(admin_user)

    unified_assistant = None
    for persona in personas:
        if persona.id == 0:
            unified_assistant = persona
            break

    assert len(personas) == 1, (
        f"Expected only the unified assistant, found {len(personas)} personas"
    )

    assert unified_assistant is not None, "Unified assistant (ID 0) not found"

    assert unified_assistant.name == "Assistant"
    assert (
        "search, web browsing, and image generation"
        in unified_assistant.description.lower()
    )
    assert unified_assistant.installation_policy == "DEFAULT"
    assert unified_assistant.is_listed is True

    tools = unified_assistant.tools
    tool_names = [tool.name for tool in tools]
    assert "internal_search" in tool_names, "SearchTool not found in unified assistant"
    assert "generate_image" in tool_names, (
        "ImageGenerationTool not found in unified assistant"
    )
    assert "web_search" in tool_names, "WebSearchTool not found in unified assistant"

    starter_messages = unified_assistant.starter_messages or []
    assert len(starter_messages) == 0, "Starter messages found"
