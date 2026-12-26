"""Tool definitions open the cached prompt (backend/AGENTS.md, "Tool exposure
and the prompt cache"): what can change during a chat changes only the
deferred functions, never the direct tool definitions or the run tool's
description."""

import json
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import NamedTuple
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.chat import execution
from onyx.chat.agent import ChatFeature
from onyx.chat.files import determine_search_params
from onyx.configs.chat_configs import SESSION_FILE_LIST_MAX_FILES
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.models import User
from onyx.file_store.models import ExtractedContextFiles, SessionFile, SessionFileSource
from onyx.integrations.models import ApprovalMode
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.skills.models import AgentDefinition, ChatSkill
from onyx.skills.naming import DELEGATED_AGENT_PREFIX
from onyx.tools.constants import (
    EXECUTE_CODE_TOOL_NAME,
    IMAGE_GENERATION_TOOL_ID,
    OPEN_URL_TOOL_ID,
    SEARCH_TOOL_ID,
    SHOW_WIDGET_TOOL_NAME,
    WEB_SEARCH_TOOL_ID,
)
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.images.image_generation_tool import (
    ImageGenerationTool,
)
from onyx.tools.tool_implementations.knowledge_graph.knowledge_graph_tool import (
    KnowledgeGraphTool,
)
from onyx.tools.tool_implementations.question.question_tool import QuestionTool
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.tools.tool_implementations.subagents.subagent_tools import (
    AgentType,
    SpawnAgentTool,
)
from onyx.tools.tool_implementations.web_search.web_search_tool import WebSearchTool
from onyx.tools.tool_implementations.widgets.shapes import WIDGET_SHAPES
from shared_configs.enums import WebSearchProviderType
from tests.unit.onyx.agents.fakes import ScriptedLLM
from tests.unit.onyx.tools.code_mode.fakes import FakeMCPTool, echo

pytestmark = pytest.mark.usefixtures("no_session_slots")


class Chat(NamedTuple):
    """What can change during a chat."""

    integrations: dict[str, list[str]]
    # The chat has tool files, so it gets read_file.
    tool_files: bool
    # The chat has more files than its prompt lists, so it gets list_files.
    many_files: bool
    chrome_connected: bool
    skills: list[ChatSkill]
    # The project's files fit in the prompt.
    project_files_fit: bool


STATES = [
    Chat({}, False, False, False, [], True),
    Chat({"acme": ["list-tickets"]}, False, False, True, [], False),
    Chat(
        {"acme": ["list-tickets", "get-ticket"], "beta": ["search"]},
        True,
        True,
        False,
        [
            ChatSkill(
                name="notes", folder="notes", description="Notes.", version_id=uuid4()
            )
        ],
        True,
    ),
    Chat({"beta": ["search"]}, True, False, True, [], False),
]
# The agent's built-in tools, by in-code tool ID.
BUILT_IN_TOOL_IDS = [
    SEARCH_TOOL_ID,
    WEB_SEARCH_TOOL_ID,
    OPEN_URL_TOOL_ID,
    IMAGE_GENERATION_TOOL_ID,
    KnowledgeGraphTool.__name__,
]


@contextmanager
def _no_database(mcp_tools: list[Tool]) -> Iterator[None]:
    """The turn's tools without a database: the integrations' tools are
    `mcp_tools`."""
    with ExitStack() as stack:
        for patcher in (
            patch(
                "onyx.tools.tool_constructor.get_session_with_current_tenant_if_none"
            ),
            patch("onyx.tools.tool_constructor.get_current_search_settings"),
            patch("onyx.tools.tool_constructor.get_default_document_index"),
            patch("onyx.tools.tool_constructor.integration_chat_request"),
            patch("onyx.tools.tool_constructor.get_builtin_tool"),
            patch(
                "onyx.tools.tool_constructor.build_integration_chat_tools",
                return_value=mcp_tools,
            ),
            patch.object(execution, "_plugin_hook_attacher", return_value=None),
            patch.object(SearchTool, "is_available", return_value=True),
            patch.object(WebSearchTool, "is_available", return_value=True),
            patch.object(ImageGenerationTool, "is_available", return_value=True),
            patch.object(KnowledgeGraphTool, "is_available", return_value=True),
            patch(
                "onyx.tools.tool_implementations.web_search.web_search_tool.get_session_with_current_tenant"
            ),
            patch(
                "onyx.tools.tool_implementations.web_search.web_search_tool.fetch_active_web_search_provider",
                return_value=MagicMock(
                    provider_type=WebSearchProviderType.EXA.value,
                    api_key=None,
                    config={},
                ),
            ),
            patch(
                "onyx.tools.tool_implementations.web_search.web_search_tool.provider_requires_api_key",
                return_value=False,
            ),
            patch(
                "onyx.tools.tool_implementations.web_search.web_search_tool.build_search_provider_from_config"
            ),
            patch(
                "onyx.tools.tool_implementations.open_url.open_url_tool.get_default_content_provider"
            ),
            patch("onyx.tools.tool_constructor.fetch_default_image_model"),
            patch(
                "onyx.tools.tool_constructor.can_user_generate_images",
                return_value=True,
            ),
            patch(
                "onyx.tools.tool_constructor.resolve_image_model",
                return_value=MagicMock(provider_name="openai", model="gpt-image-1"),
            ),
            patch(
                "onyx.tools.tool_implementations.images.image_generation_tool.get_image_generation_provider"
            ),
            patch(
                "onyx.tools.tool_implementations.skills.skill_tools.get_session_with_current_tenant"
            ),
            patch(
                "onyx.tools.tool_implementations.skills.skill_tools.unavailable_need_names",
                return_value=[],
            ),
            patch("onyx.tools.tool_implementations.sandbox.turn.get_cache_backend"),
        ):
            stack.enter_context(patcher)
        yield


def _definitions(
    chat: Chat, family: ToolFamily, sandbox: bool, user: User, chat_session_id: str
) -> dict[str, str]:
    llm = ScriptedLLM([], family=family)
    setup = MagicMock()
    setup.responses[0].llm = llm
    setup.responses[0].message_id = 1
    setup.tool_configuration.tools = [
        MagicMock(id=index, in_code_tool_id=tool_id, enabled=True)
        for index, tool_id in enumerate(BUILT_IN_TOOL_IDS, start=1)
    ]
    setup.tool_configuration.persona_id = DEFAULT_PERSONA_ID
    setup.tool_configuration.search = None
    setup.enable_memory_tool = True
    setup.use_memories = True
    setup.new_msg_req.internal_search_filters = None
    setup.new_msg_req.tool_options = None
    setup.new_msg_req.timezone = "UTC"
    # A default-agent project chat; the project's files fit or not.
    setup.search_params = determine_search_params(
        DEFAULT_PERSONA_ID,
        7,
        ExtractedContextFiles(
            file_texts=["Project notes."] if chat.project_files_fit else [],
            image_files=[],
            use_as_search_filter=not chat.project_files_fit,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=100 if chat.project_files_fit else 900_000,
        ),
        code_mode=True,
    )
    setup.slack_context = None
    setup.persona_id = DEFAULT_PERSONA_ID
    setup.chat_session_id = chat_session_id
    setup.user_message_id = 1
    setup.custom_tool_additional_headers = {}
    setup.mcp_headers = {}
    setup.argument_headers = {}
    setup.available_files.user_file_ids = []
    setup.available_files.chat_file_ids = []
    setup.available_files.chat_has_tool_files = chat.tool_files
    setup.session_files = [
        SessionFile(
            file_id=str(index), filename=f"{index}.txt", source=SessionFileSource.CHAT
        )
        for index in range(SESSION_FILE_LIST_MAX_FILES + 1 if chat.many_files else 1)
    ]
    setup.approval_mode = ApprovalMode.INTERACTIVE
    setup.connector_tools = True
    # The client renders the visualizer tools' widgets.
    setup.renders_rich_answers = True
    setup.search_past_chats = True
    setup.search_only = False
    setup.chat_skills = chat.skills
    setup.skill_authoring = True
    setup.sandbox_tools = sandbox
    setup.files_section = None
    setup.vm_chat_files = []
    setup.copy_vm_chat_files = False
    setup.request_rebuild = False
    setup.browser_target = (
        BrowserTarget.CHROME
        if chat.chrome_connected
        else BrowserTarget.SANDBOX
        if sandbox
        else None
    )
    mcp_tools: list[Tool] = [
        FakeMCPTool(
            action,
            echo,
            {"type": "object"},
            server=server,
            server_description=f"The {server} app.",
            integration_id=integration_id,
            action_id=integration_id * 100 + action_id,
        )
        for integration_id, (server, actions) in enumerate(
            chat.integrations.items(), start=1
        )
        for action_id, action in enumerate(actions)
    ]
    with _no_database(mcp_tools):
        tools, _, _ = execution.construct_chat_tools(
            setup, user, 0, CancellationSignal(), False
        )
        feature = ChatFeature(
            messages=[],
            tools=tools,
            code_mode=True,
            custom_agent_prompt=None,
            base_system_prompt="",
            context_files=ExtractedContextFiles(
                file_texts=[],
                image_files=[],
                use_as_search_filter=False,
                total_token_count=0,
                file_metadata=[],
                uncapped_token_count=None,
            ),
            persona=None,
            user_memory_context=None,
            llm=llm,
            create_subagent=lambda: pytest.fail("No agent starts"),
            question_tool=lambda shape: QuestionTool(
                shape, tenant_id="t", chat_session_id=uuid4(), response_id=1
            ),
            schedule_tools=execution._schedule_tools(setup, user),
            chat_skills=chat.skills,
        )
    return {
        tool.name: tool.model_tool_definition().model_dump_json()
        for tool in feature.application_tools
    }


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("family", list(ToolFamily))
def test_direct_tool_definitions_stay_the_same_while_the_chat_changes(
    family: ToolFamily, sandbox: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Integrations connect and disconnect, their actions change, the chat
    gets files, the project's files stop fitting the prompt, Chrome connects
    and disconnects, and the user gets a first skill: the direct tools and
    the run tool's description stay the same, byte for byte. The accepted
    exceptions (backend/AGENTS.md) stay fixed, and each sandbox setting is
    checked on its own."""
    monkeypatch.setattr(execution, "CODE_MODE_ENABLED", True)
    user = User(id=uuid4())
    chat_session_id = str(uuid4())

    first, *others = [
        _definitions(chat, family, sandbox, user, chat_session_id) for chat in STATES
    ]

    # The visualizer tools are direct tools of every state.
    shape = WIDGET_SHAPES[family]
    assert {shape.guide_name, SHOW_WIDGET_TOOL_NAME} <= set(first)
    # The agent's built-in tools are functions of every state's programs.
    run_description = json.loads(first[EXECUTE_CODE_TOOL_NAME])["description"]
    for function in ("internal_search", "postgres_query", "generate_image"):
        assert f"async def {function}(" in run_description, function
    for chat, other in zip(STATES[1:], others, strict=True):
        assert list(other) == list(first), chat
        assert [name for name in first if other[name] != first[name]] == [], chat


def _spawn_definition(family: ToolFamily, agent_types: list[AgentType]) -> str:
    feature = ChatFeature(
        messages=[],
        tools=[],
        code_mode=True,
        custom_agent_prompt=None,
        base_system_prompt="",
        context_files=ExtractedContextFiles(
            file_texts=[],
            image_files=[],
            use_as_search_filter=False,
            total_token_count=0,
            file_metadata=[],
            uncapped_token_count=None,
        ),
        persona=None,
        user_memory_context=None,
        llm=ScriptedLLM([], family=family),
        create_subagent=lambda: pytest.fail("No agent starts"),
        agent_types=agent_types,
        typed_spawn=True,
    )
    return next(
        tool.model_tool_definition().model_dump_json()
        for tool in feature.application_tools
        if isinstance(tool, SpawnAgentTool)
    )


@pytest.mark.parametrize("family", list(ToolFamily))
def test_the_spawn_tool_stays_the_same_when_onyx_gets_its_first_agent(
    family: ToolFamily,
) -> None:
    """An Onyx chat with no built-in agent type and no agent to call keeps
    the spawn tool that it has once an agent can be called: a reminder lists
    the agents (chat/delegation.py)."""
    delegated = AgentType(
        AgentDefinition(
            address=f"{DELEGATED_AGENT_PREFIX}5",
            name="agent-5",
            description="Answers questions about the handbook.",
            prompt="Do the task.",
        ),
        lambda: pytest.fail("No agent starts"),
    )
    assert _spawn_definition(family, []) == _spawn_definition(family, [delegated])
