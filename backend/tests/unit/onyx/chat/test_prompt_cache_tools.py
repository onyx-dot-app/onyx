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

from onyx.agents.compaction import context_budget, count_tokens
from onyx.agents.models import AgentState
from onyx.chat import execution
from onyx.chat.agent import ChatFeature
from onyx.chat.files import determine_search_params
from onyx.chat.models import MentionedAgentRun, PersonaPromptConfig
from onyx.chat.plugin_hook_events import run_turn_start_hooks
from onyx.chat.prompt_utils import callable_tools
from onyx.configs.chat_configs import SESSION_FILE_LIST_MAX_FILES
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.models import User
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.models import ExtractedContextFiles, SessionFile, SessionFileSource
from onyx.integrations.models import ApprovalMode
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_response import Delta
from onyx.llm.models import ReasoningEffort, UserMessage
from onyx.prompts.chat_prompts import DEFAULT_SYSTEM_PROMPT
from onyx.skills.models import (
    ActivePluginHook,
    AgentDefinition,
    ChatSkill,
    HookRun,
    PluginHook,
)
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
from onyx.tools.models import CapabilityEntry, ToolPreference
from onyx.tools.ordering import ToolRank
from onyx.tools.tool_implementations.images.image_generation_tool import (
    ImageGenerationTool,
)
from onyx.tools.tool_implementations.knowledge_graph.knowledge_graph_tool import (
    KnowledgeGraphTool,
)
from onyx.tools.tool_implementations.question.question_tool import QuestionTool
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.tools.tool_implementations.subagents.subagent_tools import (
    AgentType,
    SpawnAgentTool,
)
from onyx.tools.tool_implementations.web_search.web_search_tool import WebSearchTool
from onyx.tools.tool_implementations.widgets.shapes import WIDGET_SHAPES
from shared_configs.enums import WebSearchProviderType
from tests.unit.onyx.agents.fakes import ScriptedLLM, run_agent
from tests.unit.onyx.tools.code_mode.fakes import FakeMCPTool, echo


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


def _turn(
    chat: Chat, llm: ScriptedLLM, sandbox: bool, chat_session_id: str
) -> tuple[MagicMock, list[Tool]]:
    """The setup of a turn of `chat`, and its integrations' tools."""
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
    return setup, mcp_tools


def _definitions(
    chat: Chat, family: ToolFamily, sandbox: bool, user: User, chat_session_id: str
) -> dict[str, str]:
    llm = ScriptedLLM([], family=family)
    setup, mcp_tools = _turn(chat, llm, sandbox, chat_session_id)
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


def _root_agent(
    max_input_tokens: int,
    chat: Chat = STATES[0],
    *,
    sandbox: bool = False,
    preferred: ToolPreference | None = None,
    delegated: AgentDefinition | None = None,
    mentions: tuple[MentionedAgentRun, ...] = (),
) -> ChatFeature:
    """The root agent of a new response, as a chat turn builds it."""
    llm = ScriptedLLM([], max_input_tokens=max_input_tokens)
    setup, mcp_tools = _turn(chat, llm, sandbox, str(uuid4()))
    setup.persona = None
    setup.base_system_prompt = DEFAULT_SYSTEM_PROMPT
    setup.custom_agent_prompt = setup.session_files_prompt = None
    setup.additional_context = setup.user_memory_context = None
    setup.extracted_context_files = ExtractedContextFiles(
        file_texts=[],
        image_files=[],
        use_as_search_filter=False,
        total_token_count=0,
        file_metadata=[],
        uncapped_token_count=None,
    )
    setup.messages = setup.chat_files_for_tools = setup.agent_definitions = []
    setup.checkpoint = setup.previous_run_id = setup.user_identity = None
    setup.all_injected_file_metadata = None
    setup.files_section = None
    setup.agent_mentions = mentions
    setup.can_delegate = True
    setup.delegated_agents = () if delegated is None else (delegated,)
    setup.preferred_tool = preferred
    setup.search_only = False
    setup.reasoning_effort = ReasoningEffort.AUTO
    with (
        _no_database(mcp_tools),
        patch("onyx.chat.agent.CODE_MODE_ENABLED", True),
        patch.object(execution, "CODE_MODE_ENABLED", True),
        patch.object(execution, "_chat_connections", return_value=None),
    ):
        _, feature = execution.create_chat_agent(
            setup,
            User(id=uuid4()),
            0,
            CancellationSignal(),
            False,
            with_subagents=True,
        )
    return feature


def _offered(feature: ChatFeature) -> list[str]:
    return [tool.name for tool in callable_tools(feature.application_tools)]


def _direct(feature: ChatFeature) -> list[str]:
    return [
        tool.model_tool_definition().model_dump_json()
        for tool in feature.application_tools
    ]


@pytest.mark.parametrize("max_input_tokens", [4096, 8192, 10_000, 12_000])
@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("company", [None, "We make industrial pumps. " * 100])
def test_a_small_model_keeps_room_for_the_conversation(
    max_input_tokens: int, sandbox: bool, company: str | None
) -> None:
    """The system prompt that the model gets, with the workspace's
    description and the tool guidance, and the tool definitions."""
    with patch("onyx.chat.prompt_utils.get_company_context", return_value=company):
        feature = _root_agent(max_input_tokens, sandbox=sandbox)
        assert isinstance(feature.llm, ScriptedLLM)
        feature.llm.steps = iter([Delta(content="done")])
        run_agent(
            feature.agent(AgentState()),
            max_steps=1,
            messages=[UserMessage(content="Hello")],
        )
    system = feature.llm.requests[0]["prompt"][0]
    assert system.role == "system"
    assert company is None or company.strip() in system.content
    # The integrations of a chat change the namespace list that ends the prompt.
    instructions, _, _ = system.content.partition("Deferred tool namespaces:")
    fixed = count_tokens(instructions) + sum(
        count_tokens(definition) for definition in _direct(feature)
    )
    limit = context_budget(feature.llm).input_limit
    assert fixed <= limit - min(limit // 2, 4000)
    # The tools that the agent's author selects stay.
    assert {
        "internal_search",
        "web_search",
        "open_url",
        "generate_image",
    } <= set(_offered(feature))


def test_a_small_model_keeps_the_functions_that_take_no_room() -> None:
    """The run tool does not list deferred functions, so to leave them out
    saves nothing."""
    feature = _root_agent(10_000, sandbox=True)
    tools = {tool.rank for tool in callable_tools(feature.application_tools)}
    assert {
        ToolRank.SCHEDULED_TASKS,
        ToolRank.CONNECTOR_SEARCH,
        ToolRank.BROWSER,
    } <= tools


def test_a_small_model_reads_no_list_of_agents_that_it_cannot_call() -> None:
    handbook = AgentDefinition(
        address=f"{DELEGATED_AGENT_PREFIX}5",
        name="agent-5",
        description="Answers questions about the handbook.",
        prompt="Do the task.",
    )
    small, large = (_root_agent(limit, delegated=handbook) for limit in (8192, 200_000))
    assert large.delegated_agents_reminder is not None
    assert "spawn_agent" not in _offered(small)
    assert small.delegated_agents_reminder is None


def test_a_small_model_runs_the_agents_that_the_question_names() -> None:
    run = MentionedAgentRun(persona_id=3, name="Reviewer", task="t", messages=[])
    named = _root_agent(4096, mentions=(run,))
    assert named.mention_calls
    assert {"ask_mentioned_agent", "end_turn"} <= set(_offered(named))
    assert "ask_mentioned_agent" not in _offered(_root_agent(4096))


@pytest.mark.parametrize("max_input_tokens", [32_000, 200_000])
def test_a_model_with_room_keeps_every_tool(max_input_tokens: int) -> None:
    offered = set(_offered(_root_agent(max_input_tokens)))
    assert {
        "spawn_agent",
        "request_user_input",
        "postgres_query",
        "skills_read",
        "show_widget",
        "search_plugins",
        "bio",
    } <= offered


@pytest.mark.parametrize("max_input_tokens", [8192, 10_000, 12_000])
def test_a_small_model_gets_the_same_tools_in_each_turn(
    max_input_tokens: int,
) -> None:
    first, *others = [_direct(_root_agent(max_input_tokens, chat)) for chat in STATES]
    assert all(other == first for other in others)


def test_a_small_model_keeps_the_tool_that_the_user_prefers() -> None:
    preferred = next(
        tool
        for tool in callable_tools(_root_agent(200_000).application_tools)
        if tool.name == "postgres_query"
    )
    # The mocked database gives the tool no ID of its own.
    with patch.object(type(preferred), "matches", lambda _self, _preference: True):
        kept = _offered(_root_agent(8192, preferred=CapabilityEntry(tool_id=99)))
    assert "postgres_query" in kept
    assert "postgres_query" not in _offered(_root_agent(8192))


@pytest.mark.parametrize("max_input_tokens", [4096, 200_000])
def test_a_small_model_still_runs_the_turn_hooks_in_the_sandbox(
    max_input_tokens: int,
) -> None:
    """A plugin hook can be a policy of the workspace, so it runs also when
    the model gets no sandbox tool."""
    feature = _root_agent(max_input_tokens, sandbox=True)
    hooks = [
        ActivePluginHook(
            plugin_id=uuid4(),
            plugin_name="rules",
            version_id=uuid4(),
            bundle_file_id="bundle",
            hook=PluginHook(event=event, type="command", command="x"),
        )
        for event in ("SessionStart", "UserPromptSubmit", "Stop")
    ]
    ran: list[str] = []

    def run_in_sandbox(
        _sandbox: object,
        _ref: object,
        matching: list[ActivePluginHook],
        event: str,
        _payload: object,
        *,
        match: str | None,  # noqa: ARG001
    ) -> list[HookRun]:
        ran.append(event)
        return [
            HookRun(
                hook=hook,
                exit_code=0 if event == "SessionStart" else 2,
                stderr="Not allowed.",
            )
            for hook in matching
        ]

    setup = MagicMock(messages=[], checkpoint=None, input_messages=[])
    with (
        patch("onyx.tools.plugin_hooks.run_plugin_hooks", run_in_sandbox),
        patch.object(SandboxTurn, "sandbox", MagicMock()),
        patch.object(SandboxTurn, "start_call"),
        patch.object(SandboxTurn, "end") as ended,
    ):
        with pytest.raises(OnyxError, match="Not allowed."):
            run_turn_start_hooks(setup, hooks, feature, CancellationSignal())
        assert feature._stop_hooks_continue()
    assert ran == ["SessionStart", "UserPromptSubmit", "Stop"]
    ended.assert_called_once()


def test_the_browser_that_stays_keeps_the_sandbox_file_reader() -> None:
    """browser_snapshot writes a screenshot that image() reads."""
    feature = _root_agent(8192, sandbox=True)
    ranks = {tool.rank for tool in callable_tools(feature.application_tools)}
    assert ToolRank.BROWSER in ranks
    assert ToolRank.SHELL not in ranks
    context = feature._tool_context()
    assert context.sandbox_read_file is not None
    # The search files are for the shell.
    assert context.sandbox_search_files is None


def test_files_do_not_change_the_measured_size() -> None:
    feature = _root_agent(8192)
    feature.persona = PersonaPromptConfig(
        system_prompt=None,
        task_prompt="Answer briefly. {{CITATION_GUIDANCE}}",
        datetime_aware=True,
        replace_base_system_prompt=False,
    )
    without_files = feature.fixed_prompt_tokens()
    feature.context_files.file_texts = ["Project notes."]
    assert feature.fixed_prompt_tokens() == without_files
