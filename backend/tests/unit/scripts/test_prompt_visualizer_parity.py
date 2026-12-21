from unittest.mock import Mock, patch

import pytest
from scripts.prompt_visualizer.preview import (
    STAGES,
    preview,
    program_exchange,
    sample_exchange,
    sample_history,
    sample_project_files,
    sample_tools,
)
from scripts.prompt_visualizer.release_desk import sample_release_desk

from onyx.agents.models import AgentStep, StepInput, StepResult
from onyx.chat.agent import ChatFeature
from onyx.chat.models import PersonaPromptConfig
from onyx.chat.prompt_utils import callable_tools
from onyx.llm.interfaces import LLM, LLMConfig
from onyx.llm.model_request import serialize_tools
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    Message,
    ToolChoiceOptions,
)
from onyx.llm.multi_llm import prepare_request_messages
from onyx.prompts.chat_prompts import (
    DEFAULT_SYSTEM_PROMPT,
)
from onyx.server.settings.models import Settings
from onyx.tools.tool_implementations.code_mode.code_mode_tool import CodeModeTool
from onyx.tools.tool_implementations.sandbox.sandbox_tools import SANDBOX_TOOLS
from onyx.tools.tool_implementations.web_search.web_search_tool import WebSearchTool


@pytest.mark.parametrize(
    "code_mode", [False, True], ids=["openai-direct", "anthropic-code-mode"]
)
def test_final_preview_matches_chat_agent_request(code_mode: bool) -> None:
    choices = {
        key: values[0] for _, _, group in STAGES for key, values in group.items()
    }
    choices.update(
        {
            "Tools": "Connected workspace",
            "Firecracker VMs": "On",
            "MCP server": "Release desk",
            "Code mode": "On" if code_mode else "Off",
            "Agent role": "Root",
            "Provider": "Anthropic" if code_mode else "OpenAI",
            "Previous step": "Web search",
            "History": "First turn",
            "Date awareness": "Off",
            "Personalization": "Language default",
        }
    )
    config = LLMConfig(
        model_provider="anthropic" if code_mode else "openai",
        model_name="claude-haiku-4-5" if code_mode else "gpt-6-luna",
        supports_images=True,
        max_input_tokens=128000,
        temperature=0,
    )
    llm = Mock(spec=LLM, config=config)
    current, _ = sample_history(choices)
    step = sample_exchange("Web search")
    release_desk = sample_release_desk()
    agent = ChatFeature(
        messages=[],
        tools=sample_tools(
            choices,
            config.tool_family,
            [WebSearchTool],
            llm,
        )
        + list(release_desk.tools),
        custom_agent_prompt=None,
        base_system_prompt=DEFAULT_SYSTEM_PROMPT,
        context_files=sample_project_files("None", file_reader=False),
        persona=PersonaPromptConfig(
            datetime_aware=False,
            system_prompt=None,
            task_prompt=None,
            replace_base_system_prompt=False,
        ),
        user_memory_context=None,
        llm=llm,
        code_mode=code_mode,
    )
    turn: list[Message] = []
    limit = 3
    with patch("onyx.prompts.prompt_utils.load_settings", return_value=Settings()):
        assistant = step.assistant
        results = step.results
        if code_mode:
            runner = next(
                tool
                for tool in agent.application_tools
                if isinstance(tool, CodeModeTool)
            )
            history, results = program_exchange(
                assistant.tool_calls, results, runner, 1
            )
            assert isinstance(history[0], AssistantMessage)
            assistant = history[0]
        previous_result = StepResult(
            step=AgentStep(index=0, limit=limit),
            message=assistant,
            tool_results=results,
            options=GenerationOptions(),
        )
        agent._after_step(previous_result)
        turn.extend([assistant, *results])
        prepared = agent._prepare_step(
            StepInput(
                history=[],
                input_messages=current,
                messages=turn,
                previous=previous_result,
                step=AgentStep(index=1, limit=limit),
            )
        )
        expected = prepared.generation_request(
            [*current, *turn], tools=[tool.definition for tool in agent.bind().tools]
        )
    expected_messages, _ = prepare_request_messages(expected, config)
    preview_messages, preview_tools, _, options = preview(4, choices)
    assert [m.model_dump(mode="json") for m in preview_messages] == [
        m.model_dump(mode="json") for m in expected_messages
    ]
    assert serialize_tools(
        [tool.tool_definition() for tool in preview_tools]
    ) == serialize_tools(expected.tools)
    assert options.tool_choice == expected.options.tool_choice == ToolChoiceOptions.AUTO
    names = {tool.name for tool in callable_tools(preview_tools)}
    assert {tool.name for tool in release_desk.tools} <= names
    sandbox = SANDBOX_TOOLS[config.tool_family]
    assert {tool.tool_name(sandbox.shell) for tool in sandbox.tools} <= names


@pytest.mark.parametrize("code_mode", ["Off", "On"])
def test_catalog_selection_lists_the_sample_skill(code_mode: str) -> None:
    choices = {
        key: values[0] for _, _, group in STAGES for key, values in group.items()
    }
    choices.update({"Skills": "Catalog", "Code mode": code_mode})
    with patch("onyx.prompts.prompt_utils.load_settings", return_value=Settings()):
        messages, _, _, _ = preview(4, choices)
    assert "release-review" in "".join(m.model_dump_json() for m in messages)
