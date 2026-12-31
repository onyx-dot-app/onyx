import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from pydantic import JsonValue

from onyx.agents.agent_coordination import MAX_CHILD_DEPTH
from onyx.agents.compaction import context_budget, count_tokens
from onyx.agents.models import (
    AgentState,
    InputMessageMetadata,
    InputSource,
    PreparedStep,
    RunHooks,
    StepInput,
    StepResult,
    ToolResultAmendment,
    ToolResultContext,
)
from onyx.agents.runtime import Agent, AgentFeature
from onyx.chat.agent_mentions import mention_results_as_input
from onyx.chat.citation_processor import DynamicCitationProcessor
from onyx.chat.citation_utils import (
    build_context_file_citation_mapping,
    message_citation_sources,
    remap_received_citations,
)
from onyx.chat.connections import ChatConnections
from onyx.chat.context_snapshot import step_context
from onyx.chat.delegation import (
    MAX_DELEGATED_NAME_CHARS,
    DelegateBuilder,
    delegated_agents_reminder,
)
from onyx.chat.errors import EMPTY_LLM_RESPONSE_CODE, build_empty_llm_response_error
from onyx.chat.models import (
    ChatFeatureState,
    ChatMessageMetadata,
    ChatTurnSetup,
    CitationMode,
    ContextSnapshot,
    MemorySection,
    PersonaPromptConfig,
    PromptMetadata,
    StagedChatFiles,
    StepReplay,
)
from onyx.chat.prompt_utils import (
    SearchPassageCache,
    build_chat_prompt,
    build_step_context,
    callable_tools,
    memory_read_name,
    prepare_prompt,
    prompt_has_user_info,
)
from onyx.chat.tool_results import (
    merged_chat_files,
    tool_result_parts,
    tool_result_sources,
)
from onyx.configs.chat_configs import (
    CODE_MODE_ENABLED,
    MAX_LLM_CYCLES,
)
from onyx.context.models import UserMemoryContext
from onyx.context.search.models import SearchDoc, new_or_changed
from onyx.db.chat_connections import Connection
from onyx.file_store.models import ExtractedContextFiles, FileToolMetadata
from onyx.llm.interfaces import LLM, GenerationContext, LLMUserIdentity
from onyx.llm.model_capabilities import (
    anthropic_identity_binds_thinking_to_conversation,
    model_identity_names,
)
from onyx.llm.model_request import estimate_text_tokens
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    Message,
    NamedToolChoice,
    ReasoningEffort,
    ToolCall,
    ToolChoiceOptions,
    ToolResult,
    ToolResultMessage,
    UserMessage,
)
from onyx.prompts.chat_prompts import (
    ADDITIONAL_CONTEXT_PROMPT,
    MENTIONED_AGENT_ROLE,
    ROOT_AGENT_INSTRUCTIONS,
    SUBAGENT_INSTRUCTIONS,
    SUBAGENT_ROLE,
    SUBAGENT_TYPE_INSTRUCTIONS,
)
from onyx.prompts.connector_tools import (
    CONNECTED_FOR_AGENT_NOTICE,
    CONNECTED_FOR_NAMED_AGENT_NOTICE,
    CONNECTED_NOTICE,
)
from onyx.prompts.skill_prompts import SKILLS_CATALOG_PROMPT
from onyx.server.query_and_chat.models import MessageOrigin
from onyx.skills.built_in import built_in_agent_definition
from onyx.skills.models import AgentDefinition, ChatSkill
from onyx.skills.naming import MENTIONED_AGENT_PREFIX, mentioned_persona_id
from onyx.tools.constants import ASK_MENTIONED_AGENT_TOOL_NAME, END_TURN_TOOL_NAME
from onyx.tools.file_snapshot import SavedChatFile, SavedContextFiles
from onyx.tools.interface import Tool
from onyx.tools.models import (
    ChatFile,
    ConnectorAuthFailure,
    CustomToolCallSummary,
    ToolContext,
    ToolPreference,
)
from onyx.tools.ordering import ToolRank, tool_order
from onyx.tools.plugin_hooks import STOP, TurnPluginHooks, stop_hook_reason
from onyx.tools.tool_implementations.code_mode.code_mode_tool import (
    CodeModeTool,
    WaitCodeTool,
    require_deferred,
    with_code_mode,
)
from onyx.tools.tool_implementations.code_mode.models import CodeModeExecutionResult
from onyx.tools.tool_implementations.code_mode.prompt import (
    OTHER_OPERATION_MESSAGE,
    PROGRAM_FUNCTION_USE,
    RUN_USE,
    TOOL_USE,
    WAIT_USE,
)
from onyx.tools.tool_implementations.code_mode.shapes import (
    CODE_MODE_SHAPES,
    RUN_TOOL_NAMES,
    WAIT_TOOL_NAMES,
)
from onyx.tools.tool_implementations.connectors.connector_tools import (
    CONNECTOR_SHAPES,
    ConnectorTool,
)
from onyx.tools.tool_implementations.mcp.file_references import image_file
from onyx.tools.tool_implementations.mcp.results import MAX_MCP_IMAGE_BYTES
from onyx.tools.tool_implementations.open_url.open_url_tool import (
    OPEN_URL_TOOL_NAMES,
)
from onyx.tools.tool_implementations.question.question_tool import QuestionTool
from onyx.tools.tool_implementations.question.shapes import (
    QUESTION_SHAPES,
    QUESTION_TOOL_NAMES,
    QuestionShape,
)
from onyx.tools.tool_implementations.sandbox.browser_tools import BrowserTool
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.tools.tool_implementations.sandbox.sandbox_tools import SandboxTool
from onyx.tools.tool_implementations.sandbox.shapes import (
    SHELL_TOOL_NAMES,
)
from onyx.tools.tool_implementations.sandbox.spill import spill_large_result
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.tools.tool_implementations.scheduled_tasks.shapes import (
    SCHEDULE_CREATE_TOOL_NAMES,
    SCHEDULE_FIND_TOOL_NAMES,
    SCHEDULE_SHAPES,
    ScheduleShape,
)
from onyx.tools.tool_implementations.search.models import SearchContext
from onyx.tools.tool_implementations.search.search_tool import (
    SearchTool,
    update_search_context,
)
from onyx.tools.tool_implementations.skills.skill_tools import (
    SKILLS_READ_TOOL_NAMES,
    SkillsListTool,
    skills_catalog,
)
from onyx.tools.tool_implementations.subagents.mention_tools import (
    AskMentionedAgentTool,
    EndTurnTool,
)
from onyx.tools.tool_implementations.subagents.shapes import (
    AGENT_SHAPES,
    SPAWN_TOOL_NAMES,
    WAIT_AGENT_TOOL_NAMES,
)
from onyx.tools.tool_implementations.subagents.subagent_tools import (
    AgentType,
    InterruptAgentTool,
    ListAgentsTool,
    SendMessageTool,
    SpawnAgentTool,
    WaitAgentTool,
)
from onyx.tools.tool_implementations.web_search.utils import extract_url_snippet_map
from onyx.tools.tool_implementations.widgets.shapes import WIDGET_GUIDE_TOOL_NAMES
from onyx.tracing.flows import LLMFlow
from onyx.utils.logger import setup_logger
from onyx.utils.text_processing import shorten

# What the model reads when a Stop hook makes its turn go on.
STOP_HOOK_INPUT = (
    "A plugin hook asks you to keep going before you end your turn: {reason}"
)

logger = setup_logger()

_MENTION_PHASE = "mentions"
_TEXT_PHASE = "text"

# A model with more input than this always gets every tool.
SMALL_CONTEXT_TOKENS = 64_000
# The input that a small model keeps for the conversation, or half of its input
# when that is less.
CONVERSATION_ROOM_TOKENS = 4000

# A turn whose question names agents always keeps these.
MENTION_TOOL_RANKS = frozenset({ToolRank.ASK_MENTIONED_AGENT, ToolRank.END_TURN})

# The tools that Onyx adds whatever tools the agent's author selects, in the
# order in which a model with a small context goes without them. A restored run
# is given the first three groups only when it had them, so they come first: a
# run in code mode then goes without the same tools as before.
EXTRA_TOOL_RANKS: tuple[frozenset[ToolRank], ...] = (
    frozenset(
        {
            ToolRank.SPAWN_AGENT,
            ToolRank.LIST_AGENTS,
            ToolRank.INTERRUPT_AGENT,
            ToolRank.SEND_MESSAGE,
            ToolRank.WAIT_AGENT,
        }
    ),
    frozenset({ToolRank.QUESTION}),
    frozenset({ToolRank.SCHEDULED_TASKS}),
    frozenset({ToolRank.POSTGRES_QUERY}),
    frozenset(
        {
            ToolRank.SKILLS_LIST,
            ToolRank.SKILLS_READ,
            ToolRank.SKILLS_LOAD,
            ToolRank.SKILL_FILES,
            ToolRank.SKILL_FILE_EDIT,
        }
    ),
    frozenset({ToolRank.WIDGET_GUIDE, ToolRank.SHOW_WIDGET}),
    frozenset(
        {
            ToolRank.CONNECTOR_SEARCH,
            ToolRank.CONNECTOR_SUGGEST,
            ToolRank.CONNECTOR_AUTH,
        }
    ),
    frozenset(
        {
            ToolRank.MEMORY_LIST,
            ToolRank.MEMORY_READ,
            ToolRank.MEMORY_WRITE,
            ToolRank.MEMORY_STR_REPLACE,
            ToolRank.MEMORY_APPEND,
            ToolRank.MEMORY_DELETE,
            ToolRank.MEMORY,
        }
    ),
    frozenset({ToolRank.BROWSER}),
    frozenset(
        {
            ToolRank.SHELL,
            ToolRank.SHELL_INPUT,
            ToolRank.FILE_EDIT,
            ToolRank.PUBLISHED_FILES,
        }
    ),
    MENTION_TOOL_RANKS,
)


def _offered_preference(
    preference: ToolPreference | None, tools: list[Tool]
) -> ToolPreference | None:
    # A run saved before tool options can prefer an old MCP or custom tool id.
    if preference is None or not any(tool.matches(preference) for tool in tools):
        return None
    return preference


# Each tool that has a name per tool family, by its names.
_SHAPED_TOOL_NAMES: tuple[frozenset[str], ...] = (
    SHELL_TOOL_NAMES,
    SPAWN_TOOL_NAMES,
    WAIT_AGENT_TOOL_NAMES,
    SKILLS_READ_TOOL_NAMES,
    OPEN_URL_TOOL_NAMES,
    QUESTION_TOOL_NAMES,
    SCHEDULE_CREATE_TOOL_NAMES,
    SCHEDULE_FIND_TOOL_NAMES,
    WIDGET_GUIDE_TOOL_NAMES,
)


def _step_index(message_id: str) -> int | None:
    _, _, index = message_id.rpartition(":")
    return int(index) if index.isdigit() else None


def _names(tool_name: str) -> frozenset[str]:
    """The tool's names across the tool families."""
    return next(
        (names for names in _SHAPED_TOOL_NAMES if tool_name in names),
        frozenset({tool_name}),
    )


class ChatFeature(AgentFeature):
    """Chat step preparation and result handling for the shared runtime: an
    AgentFeature. `agent` builds the agent that runs it."""

    def __init__(
        self,
        messages: list[Message],
        tools: list[Tool],
        custom_agent_prompt: str | None,
        base_system_prompt: str,
        context_files: ExtractedContextFiles,
        persona: PersonaPromptConfig | None,
        user_memory_context: UserMemoryContext | None,
        llm: LLM,
        session_files_prompt: str | None = None,
        preferred_tool: ToolPreference | None = None,
        chat_files: list[ChatFile] | None = None,
        reasoning_effort: ReasoningEffort = ReasoningEffort.AUTO,
        include_citations: bool = True,
        all_injected_file_metadata: dict[str, FileToolMetadata] | None = None,
        inject_memories_in_prompt: bool = True,
        reminders_enabled: bool = True,
        additional_context: str | None = None,
        code_mode: bool = False,
        is_subagent: bool = False,
        create_subagent: Callable[[], Agent] | None = None,
        can_spawn: bool = True,
        question_tool: Callable[[QuestionShape], QuestionTool] | None = None,
        schedule_tools: Callable[[ScheduleShape, str], list[Tool]] | None = None,
        shows_command_approvals: bool = False,
        renders_diagrams: bool = False,
        files_section: str | None = None,
        timezone: str = "UTC",
        chat_skills: Sequence[ChatSkill] = (),
        attach_tool_hooks: Callable[[Sequence[Tool]], None] | None = None,
        agent_types: Sequence[AgentType] = (),
        definition: AgentDefinition | None = None,
        chat_session_id: UUID | None = None,
        connections: ChatConnections | None = None,
        has_unread_agent_result: Callable[[], bool] | None = None,
        mention_calls: list[ToolCall] | None = None,
        typed_spawn: bool = False,
        left_out: frozenset[ToolRank] = frozenset(),
    ) -> None:
        """`messages` is the history that the agent starts with. Only a root
        agent gets a question tool and the scheduled task tools:
        `question_tool` builds the one in the given shape, and
        `schedule_tools` the others in the given shape and time zone. The
        model's tool family (LLMConfig.tool_family) selects the shapes of the
        code mode tools, the agent tools, the question tool and the scheduled
        task tools. `shows_command_approvals`: a client streams this agent's
        progress (`ToolContext`). `renders_diagrams`: that client renders
        Mermaid code blocks, so the prompt says so. `files_section`: as
        `build_system_prompt` takes it. `timezone` is the user's IANA time zone,
        for the date in the prompt and for new tasks. `chat_skills`: the
        user's skills that the turn loaded, for the skills catalog. `agent_types`: the
        typed agents the spawn tool can start. `definition`: the agent's own
        type, which bounds its tools and steps and gives its prompt. Its
        children are not bounded by it. `chat_session_id`: the chat whose
        files code mode programs show with image(); None for a chat that keeps
        no files. `left_out`: the tools that the agent goes without
        (`fit_chat_feature`); a tool that the user prefers stays, and so do
        the tools for the agents that the question names."""
        self.llm = llm
        self.definition = definition
        if definition is not None:
            tools = [tool for tool in tools if definition.offers(_names(tool.name))]
        if is_subagent:
            tools = [tool for tool in tools if not tool.root_agent_only]
        # The model is not offered the left out tools; the configured tools keep
        # them, for the plugin hooks' sandbox and the restored children.
        offered_tools = [
            tool
            for tool in tools
            if tool.rank not in left_out
            or (mention_calls is not None and tool.rank in MENTION_TOOL_RANKS)
            or (preferred_tool is not None and tool.matches(preferred_tool))
        ]
        if left_out:
            if ToolRank.SPAWN_AGENT in left_out:
                create_subagent = None
            if ToolRank.QUESTION in left_out:
                question_tool = None
            if ToolRank.SCHEDULED_TASKS in left_out:
                schedule_tools = None
        if create_subagent is None:
            # The model reads no list of agents that it cannot start.
            agent_types = ()
        self.shows_command_approvals = shows_command_approvals
        self.renders_diagrams = renders_diagrams
        self.files_section = files_section
        self.timezone = timezone
        tool_family = llm.config.tool_family
        agent_shape = AGENT_SHAPES[tool_family]
        # The fixed system block for the agent's role: a subagent, or a root
        # that can start agents.
        self.agent_instructions: str | None = None
        # A typed subagent's own prompt, after the custom instructions.
        self.subagent_type_instructions: str | None = None
        if definition is not None:
            if mentioned_persona_id(definition.address) is not None:
                # The user reads a named agent's answer, so the format rules
                # for the user apply to it.
                self.agent_instructions = MENTIONED_AGENT_ROLE
                self.subagent_type_instructions = definition.prompt
            else:
                self.agent_instructions = SUBAGENT_ROLE
                self.subagent_type_instructions = SUBAGENT_TYPE_INSTRUCTIONS.format(
                    name=definition.name, prompt=definition.prompt
                )
        elif is_subagent:
            self.agent_instructions = SUBAGENT_INSTRUCTIONS
        elif create_subagent is not None:
            self.agent_instructions = ROOT_AGENT_INSTRUCTIONS.format(
                wait_line=agent_shape.wait_line
            )
        self.custom_agent_prompt = custom_agent_prompt
        self.session_files_prompt = session_files_prompt
        # A user message: it is data, and it follows the shared instructions
        # so that a new file leaves their cache prefix intact.
        self.session_files_message = (
            UserMessage(content=session_files_prompt) if session_files_prompt else None
        )
        self.additional_context = additional_context
        self.delegated_agents_reminder = delegated_agents_reminder(
            [agent_type.definition for agent_type in agent_types]
        )
        self.context_files = context_files.model_copy(deep=True)
        self.file_metadata = all_injected_file_metadata
        # The tools the chat is configured with; restored and child agents receive
        # them, and code mode applies per agent.
        self.configured_tools = list(tools)
        self.code_mode = code_mode
        # Only the root gets the scheduled task tools; code mode offers them
        # as it offers the configured tools.
        schedule = (
            schedule_tools(SCHEDULE_SHAPES[tool_family], self.timezone)
            if schedule_tools is not None and not is_subagent
            else []
        )
        self.has_schedule_tools = bool(schedule)
        # Before code mode builds the program stubs, which leave out the
        # arguments that the plugins' presets set.
        if attach_tool_hooks is not None:
            attach_tool_hooks(schedule)
        # Each agent instance has its own cells, so a restored run has none open;
        # a later run of this instance reopens them at its first step.
        self.application_tools, self.code_cells = (
            with_code_mode(
                [*offered_tools, *schedule],
                CODE_MODE_SHAPES[tool_family],
                None
                if chat_session_id is None
                else partial(image_file, chat_session_id, MAX_MCP_IMAGE_BYTES),
            )
            if code_mode
            else ([*offered_tools, *schedule], None)
        )
        code_tool = next(
            (t for t in self.application_tools if isinstance(t, CodeModeTool)), None
        )
        self.called_name: Callable[[str], str] = (
            str if code_tool is None else code_tool.called_name
        )
        self.skills_catalog = skills_catalog(
            offered_tools,
            chat_skills,
            llm.config.max_input_tokens,
            self.called_name,
        )
        # An integration's authentication failure names the ids that the
        # agent's connector functions take to show the user a connect card.
        self._connector_auth_note: Callable[[ConnectorAuthFailure], str] | None = (
            (
                lambda failure: CONNECTOR_SHAPES[tool_family].auth_note(
                    failure, self.called_name
                )
            )
            if any(isinstance(tool, ConnectorTool) for tool in offered_tools)
            else None
        )
        self.max_steps = MAX_LLM_CYCLES
        self.include_citations = include_citations
        self.reasoning_effort = reasoning_effort
        self.memory = user_memory_context
        self.inject_memories = inject_memories_in_prompt
        self.prompt_shows_memory = inject_memories_in_prompt and prompt_has_user_info(
            persona, base_system_prompt
        )
        self.search_context = SearchContext()
        self.started = time.monotonic()
        self.preferred_tool = _offered_preference(preferred_tool, self.configured_tools)
        self.chat_files = list(chat_files or [])
        # Restored agents and subagents receive the configured tools, so the
        # sandbox tools give each of them the chat's sandbox turn.
        self.sandbox_turn = next(
            (
                tool.turn
                for tool in self.configured_tools
                if isinstance(tool, SandboxTool)
            ),
            None,
        )
        # The sandbox of the model's own calls; None when it has no sandbox tool.
        self._tool_sandbox = (
            self.sandbox_turn
            if any(isinstance(tool, SandboxTool) for tool in offered_tools)
            else None
        )
        # The plugin hooks of a new root's turn (chat/plugin_hook_events.py),
        # for its Stop hooks. None for subagents and restored roots.
        self.plugin_hooks: TurnPluginHooks | None = None
        # A Stop hook made the turn go on; the next Stop run is told so.
        self._stop_hook_active = False
        # The reason a Stop hook gave, for the next step's input.
        self._stop_hook_reason: str | None = None
        # Whether an agent that the root's response started has a result that
        # no step has read. While one does, a reply with no text is a wait.
        self._has_unread_agent_result = has_unread_agent_result
        # The scripted first step of a root whose question names agents
        # (`AskMentionedAgentTool`); None for any other run.
        self.mention_calls = mention_calls
        self.search_passage_cache: SearchPassageCache = {}
        self.citation_processor = DynamicCitationProcessor(
            citation_mode=CitationMode.HYPERLINK
            if include_citations
            else CitationMode.REMOVE
        )
        # History owns existing numbers; adding or reordering project files must not reuse them.
        for message in messages:
            self.citation_processor.update_citation_mapping(
                message_citation_sources(message),
                update_duplicate_keys=isinstance(message, AssistantMessage),
            )
        self.initial_citations = build_context_file_citation_mapping(
            context_files.file_metadata, self.citation_processor.citation_to_doc
        )
        self.citation_processor.update_citation_mapping(
            self.initial_citations, update_duplicate_keys=True
        )
        # By document ID, in the order first gathered; a later copy of a
        # document replaces the earlier one.
        self.gathered_documents = {
            doc.document_id: doc for doc in self.initial_citations.values()
        }
        self.citation_mapping = {
            number: doc.document_id
            for number, doc in self.citation_processor.citation_to_doc.items()
        }
        self.has_called_search_tool = False
        self.persona = persona
        self.base_system_prompt = base_system_prompt
        self.reminders_enabled = reminders_enabled
        # These models invalidate a thinking block when anything before it
        # changes, so each step's context is resent ahead of that step's message.
        self.replays_step_context = anthropic_identity_binds_thinking_to_conversation(
            model_identity_names(
                llm.config.model_name,
                llm.config.deployment_name,
                llm.config.base_model,
            )
        )
        self._step_contexts: dict[int, list[Message]] = {}

        if create_subagent is not None:
            # A new list: code mode can return the configured tools themselves.
            # An agent at the nesting limit keeps the tools that reach existing agents.
            agent_tools: list[Tool] = [
                *(
                    [
                        SpawnAgentTool(
                            create_subagent,
                            agent_shape,
                            max_steps=self.max_steps,
                            agent_types=agent_types,
                            typed=typed_spawn,
                        )
                    ]
                    if can_spawn
                    else []
                ),
                ListAgentsTool(),
                InterruptAgentTool(),
                SendMessageTool(agent_shape, max_steps=self.max_steps),
                # Subagents wait for their children before they finish.
                *(
                    []
                    if is_subagent
                    else [
                        WaitAgentTool(
                            agent_shape,
                            open_cell_wait_name=lambda cells=self.code_cells: (
                                cells.shape.wait_name
                                if cells is not None and cells.has_open
                                else None
                            ),
                        )
                    ]
                ),
            ]
            self.application_tools = [
                *self.application_tools,
                *(
                    tool
                    for tool in agent_tools
                    if definition is None or definition.offers(_names(tool.name))
                ),
            ]
        if question_tool is not None and not is_subagent:
            self.application_tools = [
                *self.application_tools,
                question_tool(QUESTION_SHAPES[tool_family]),
            ]
        # The PreToolUse plugin hooks also cover the tools added here, and
        # the agents that this turn restores get them too.
        self.attach_tool_hooks = attach_tool_hooks
        # The integrations that the user connects from the chat's connect
        # cards; None for a turn without them.
        self._connections = connections
        if attach_tool_hooks is not None:
            attach_tool_hooks(self.application_tools)
        # A call of a tool that the agent does not offer can say what to call
        # instead (_unknown_tool_hint).
        self._code_tool = code_tool
        operation_uses: dict[str, str] = {}
        if code_tool is not None:
            code_shape = code_tool.shape
            operation_uses |= dict.fromkeys(
                RUN_TOOL_NAMES, RUN_USE.format(run=code_shape.run_name)
            )
            operation_uses |= dict.fromkeys(
                WAIT_TOOL_NAMES, WAIT_USE.format(wait=code_shape.wait_name)
            )
            operation_uses |= {
                function.name: PROGRAM_FUNCTION_USE.format(
                    function=use.name, arguments="...", run=code_shape.run_name
                )
                for shape in CODE_MODE_SHAPES.values()
                for function, use in (
                    (shape.search, code_shape.search),
                    (shape.describe, code_shape.describe or code_shape.search),
                )
                if function is not None
            }
        self._code_mode_operation_messages = {
            name: OTHER_OPERATION_MESSAGE.format(name=name, use=use)
            for name, use in operation_uses.items()
        }
        offered = {tool.name for tool in self.application_tools} | {
            tool.name for tool in (code_tool.inner_tools if code_tool else [])
        }
        self._own_names: dict[str, str] = {}
        for names in _SHAPED_TOOL_NAMES:
            own = next((name for name in names if name in offered), None)
            if own is not None:
                self._own_names |= dict.fromkeys(names - {own}, own)
        # The model reads the tools in tool order, whatever order the
        # configuration, code mode and the agent tools add them in.
        self.application_tools = sorted(self.application_tools, key=tool_order)
        # The root agent's sandbox, VM browser and code mode results end with
        # the file copy status line when it changed. Subagents and the calls
        # inside a code mode program never read it, so they cannot use it up.
        self._file_status_tools = (
            frozenset(
                tool.name
                for tool in self.application_tools
                if isinstance(tool, (SandboxTool, CodeModeTool, WaitCodeTool))
                or (
                    isinstance(tool, BrowserTool)
                    and tool.target is BrowserTarget.SANDBOX
                )
            )
            if self._tool_sandbox is not None and not is_subagent
            else frozenset()
        )

    def fixed_prompt_tokens(self) -> int:
        """The size of the instructions and tool definitions that every
        request of the chat repeats. Text that changes during a chat (the
        user's memory and skills, the files) is not in it, so each turn of a
        chat gets the same tools."""
        prompt = build_chat_prompt(
            tools=self.application_tools,
            persona=self.persona,
            custom_prompt=self.custom_agent_prompt,
            base_prompt=self.base_system_prompt,
            # As with files, which add citation guidance: a chat can get files.
            files=self.context_files.model_copy(update={"use_as_search_filter": True}),
            memory=self.memory,
            memory_reader=None,
            inject_memories=False,
            reminders_enabled=False,
            results=[],
            previous_results=[],
            is_last_step=False,
            called_name=self.called_name,
            code_mode_run_name=self.code_mode_run_name,
            renders_diagrams=self.renders_diagrams,
            files_section=self.files_section,
            timezone=self.timezone,
        )
        offers_skills = any(
            isinstance(tool, SkillsListTool)
            for tool in callable_tools(self.application_tools)
        )
        return sum(
            count_tokens(text)
            for text in (
                *(
                    message.text
                    for message in (
                        prompt.system_prompt,
                        prompt.user_info_prompt,
                        prompt.custom_prompt,
                        prompt.reminder,
                    )
                    if message is not None
                ),
                self.agent_instructions or "",
                self.subagent_type_instructions or "",
                # It changes only when an agent that Onyx can call does.
                self.delegated_agents_reminder or "",
                SKILLS_CATALOG_PROMPT if offers_skills else "",
                *(
                    tool.model_tool_definition().model_dump_json()
                    for tool in self.application_tools
                ),
            )
        )

    def agent(
        self,
        state: AgentState,
        *,
        agent_id: str | None = None,
        previous_run_id: str | None = None,
        user_identity: LLMUserIdentity | None = None,
        on_drained: Callable[[], None] | None = None,
    ) -> Agent:
        """The agent that runs this feature with the same model, from `state`,
        whose messages are the history this feature started with.
        `on_drained`: see RunConfig; a root agent's runs end per-run tool
        state there (subagents share the root's tools and pass none)."""
        return Agent(
            self.llm,
            feature=self,
            state=state,
            # A model with no tool calls reads no tool: the named agents run
            # from the scripted first step, then the root writes text.
            tool_phases={
                _MENTION_PHASE: [ASK_MENTIONED_AGENT_TOOL_NAME],
                _TEXT_PHASE: [],
            }
            if self._mentions_without_tools
            else None,
            agent_id=agent_id,
            previous_run_id=previous_run_id,
            generation_context=GenerationContext(
                flow=LLMFlow.CHAT_RESPONSE, user_identity=user_identity
            ),
            on_drained=on_drained,
        )

    @property
    def _mentions_without_tools(self) -> bool:
        """A turn that names agents on a model with no tool calls."""
        return self.mention_calls is not None and not self.llm.config.supports_tools

    def bind(self) -> RunHooks:
        return RunHooks(
            tools=tuple(
                tool.bind(self._tool_context) for tool in self.application_tools
            ),
            prepare_step=self._prepare_step,
            after_step=self._after_step,
            accepts_empty_answer=self._adds_nothing,
            prepare_tool_result=partial(
                self._prepare_sandbox_result, self._tool_sandbox
            )
            if self._tool_sandbox is not None
            else None,
            unknown_tool_hint=self._unknown_tool_hint,
            on_finish=None if self.code_cells is None else self._finished_cells,
            on_suspend=None if self.code_cells is None else self._suspended_cells,
            capture_state=self.capture_state,
            step_limit=None if self.definition is None else self.definition.max_turns,
        )

    def _adds_nothing(self, message: AssistantMessage) -> bool:
        """A root whose named agents answered may add nothing: the user sees
        their answers. Only a normal end counts as that; a refusal, a cut-off
        or a quota stop still fails, after their answers."""
        return self.mention_calls is not None and ended_normally(message)

    def _unknown_tool_hint(self, name: str) -> str | None:
        """What a call of `name`, a tool that the agent does not offer, says
        to call instead: a program function from a program, the agent's own
        name for another tool family's tool, or this shape's code mode
        operation."""
        own = self._own_names.get(name)
        if self._code_tool is not None:
            hint = self._code_tool.inner_call_hint(name, own)
            if hint is not None:
                return hint
        if own is not None:
            return OTHER_OPERATION_MESSAGE.format(
                name=name, use=TOOL_USE.format(name=own)
            )
        return self._code_mode_operation_messages.get(name)

    def _ends_quietly(self, messages: Sequence[Message]) -> bool:
        """After the answers of the agents that the question named, whether
        the root's own steps so far only read and none failed. Each tool says
        whether its calls only read (`Tool.read_only`); a program's calls
        count one by one."""
        if self.mention_calls is None:
            return False
        tools = {tool.name: tool for tool in self.application_tools}
        if self._code_tool is not None:
            tools |= {tool.name: tool for tool in self._code_tool.inner_tools}

        def reads_only(name: str) -> bool:
            tool = tools.get(name)
            return tool is not None and tool.read_only

        results = {
            message.tool_call_id: message
            for message in messages
            if isinstance(message, ToolResultMessage)
        }
        # A result shows a program at one moment; the latest status of each
        # cell counts.
        cell_status: dict[int, str] = {}
        for message in messages:
            if not isinstance(message, AssistantMessage):
                continue
            if message.text:
                return False
            for call in message.tool_calls:
                if call.name in (ASK_MENTIONED_AGENT_TOOL_NAME, END_TURN_TOOL_NAME):
                    continue
                result = results.get(call.id)
                if result is None or result.is_error:
                    return False
                if call.name in RUN_TOOL_NAMES or call.name in WAIT_TOOL_NAMES:
                    execution = result.details
                    if not isinstance(execution, CodeModeExecutionResult) or any(
                        inner.state != "ok" or not reads_only(inner.tool_name)
                        for inner in execution.all_calls()
                    ):
                        return False
                    cell_status[execution.cell_id] = (
                        execution.closing.status
                        if execution.closing is not None
                        else execution.status
                    )
                elif not reads_only(call.name):
                    return False
        # A program that still runs can still write; one that failed, timed
        # out or stopped is a failure that the user must see.
        return all(status == "completed" for status in cell_status.values())

    def add_deferred_tools(self, tools: Sequence[Tool]) -> bool:
        """Offer `tools` as DEFERRED code mode functions of this agent, for
        example the tools of an integration that the user connects during
        the turn. Each tool gets the turn's plugin hooks; programs that start
        later can call them, and the next step's prompt tells the model of
        the new functions. The tool definitions stay the same. Tools whose
        names this agent already has are skipped. False when this agent has
        no code mode run tool, so it cannot take tools during a run.

        Raises ValueError, and changes nothing, for a tool that is not
        DEFERRED or whose function name would rename one of this agent's
        functions (CodeModeTool.add_deferred_tools)."""
        if self._code_tool is None:
            return False
        require_deferred(tools)
        if self.attach_tool_hooks is not None:
            self.attach_tool_hooks(tools)
        self._code_tool.add_deferred_tools(tools)
        return True

    def _connection_notices(self, state: StepInput) -> list[UserMessage]:
        """The notices of the chat's Connect answers that this agent did not
        tell its model of yet, one per answer, for the integrations whose
        tools it has. The connected integrations that the chat uses and this
        agent's type allows join its tools first, as deferred code mode
        functions, when it lacks them. An agent without code mode gets the
        tools, and tells its model, in the chat's next turn. For a card of an
        agent that the user named or that Onyx called, the chat's agent gets
        that agent's notice once instead, also when it loads the app."""
        if self._connections is None:
            return []
        recent = self._connections.recent()
        if not recent:
            return []
        told = {
            message.id
            for message in (*state.history, *state.input_messages, *state.messages)
            if isinstance(message.metadata, InputMessageMetadata)
            and message.metadata.source is InputSource.CONNECTION
        }
        untold = [
            connection for connection in recent if connection.notice_id not in told
        ]
        if not untold:
            return []

        def loaded() -> dict[int, list[Tool]]:
            """This agent's tools by integration, each once: a code mode
            function is also a configured tool."""
            held: dict[int, list[Tool]] = {}
            for tool in dict.fromkeys(
                (
                    *self.configured_tools,
                    *(self._code_tool.inner_tools if self._code_tool else ()),
                )
            ):
                if tool.integration_action is not None:
                    held.setdefault(tool.integration_action.integration_id, []).append(
                        tool
                    )
            return held

        connected = {connection.integration_id for connection in untold}
        held = loaded()
        # A tool that the agent holds read the old sign-in, also one whose
        # call did not fail.
        for integration_id in connected & held.keys():
            for tool in held[integration_id]:
                tool.credentials_changed()
        missing = connected - held.keys()
        if missing and self._code_tool is not None:
            by_integration: dict[int, list[Tool]] = {}
            for tool in self._connections.tools(missing):
                if tool.integration_action is not None and (
                    self.definition is None or self.definition.offers(_names(tool.name))
                ):
                    by_integration.setdefault(
                        tool.integration_action.integration_id, []
                    ).append(tool)
            # Each integration on its own: a name collision of one leaves the
            # others usable.
            for integration_id, tools in by_integration.items():
                try:
                    self.add_deferred_tools(tools)
                except ValueError:
                    logger.exception(
                        "Could not add the tools of connected integration %s",
                        integration_id,
                    )
        usable = loaded().keys()
        # The card decides the notice: a card of an agent that the user named
        # or that Onyx called tells the chat's agent to have that agent go
        # on, also when the chat's agent can use the app itself; the task is
        # that agent's. Any other card gives the plain notice.
        called = self._connections.called_agents(untold)

        def content(connection: Connection) -> str | None:
            agent = called.get(connection.request_id)
            if agent is None:
                return (
                    CONNECTED_NOTICE.format(name=connection.name)
                    if connection.integration_id in usable
                    else None
                )
            # Users choose these names; the model reads the notice as an
            # instruction.
            app = shorten(connection.name, MAX_DELEGATED_NAME_CHARS, one_line=True)
            name = shorten(agent.name, MAX_DELEGATED_NAME_CHARS, one_line=True)
            if agent.path:
                return CONNECTED_FOR_NAMED_AGENT_NOTICE.format(
                    name=app, agent=name, path=agent.path
                )
            if agent.path is not None:
                return None
            return CONNECTED_FOR_AGENT_NOTICE.format(
                name=app,
                agent=name,
            )

        return [
            UserMessage(
                id=connection.notice_id,
                content=text,
                metadata=InputMessageMetadata(source=InputSource.CONNECTION),
            )
            for connection in untold
            if (text := content(connection)) is not None
        ]

    @property
    def code_mode_run_name(self) -> str | None:
        """The code mode run tool's name; None without code mode."""
        return None if self.code_cells is None else self.code_cells.shape.run_name

    def _prepare_sandbox_result(
        self, turn: SandboxTurn, context: ToolResultContext
    ) -> ToolResult:
        """Spill a large result, then add the file copy status line to a
        successful result that the root model gets. An amendment or a failed
        result gets no status line; the line waits for the next result."""
        result = spill_large_result(
            turn,
            context,
            shell_name=self.called_name(turn.shell.name),
            code_mode_run_name=self.code_mode_run_name,
        )
        if (
            context.amended
            or result.is_error
            or not any(call.name in self._file_status_tools for call in context.calls)
        ):
            return result
        line = None if turn.file_copies is None else turn.file_copies.status.line()
        if line is None:
            return result
        return result.model_copy(
            update={"content": f"{result.content}\n\n{line}", "estimated_tokens": None}
        )

    def capture_state(self) -> ChatFeatureState:
        return ChatFeatureState(
            persona=self.persona,
            context_files=SavedContextFiles.capture(self.context_files),
            file_metadata=self.file_metadata,
            memory=self.memory,
            reasoning_effort=self.reasoning_effort,
            include_citations=self.include_citations,
            inject_memories=self.inject_memories,
            preferred_tool=self.preferred_tool,
            code_mode=self.code_mode,
            base_prompt=self.base_system_prompt,
            custom_prompt=self.custom_agent_prompt,
            session_files_prompt=self.session_files_prompt,
            request_context=self.additional_context,
            reminders_enabled=self.reminders_enabled,
            renders_diagrams=self.renders_diagrams,
            files_section=self.files_section,
            timezone=self.timezone,
            schedule_tools=self.has_schedule_tools,
            elapsed_seconds=max(0.0, time.monotonic() - self.started),
            citation_sources=self.citation_processor.citation_to_doc,
            citation_mapping=self.citation_mapping,
            gathered_documents=list(self.gathered_documents.values()),
            chat_files=[SavedChatFile.capture(file) for file in self.chat_files],
            has_called_search_tool=self.has_called_search_tool,
            search_context=self.search_context,
            code_cells=self.code_cells.saved() if self.code_cells is not None else [],
            agent_type=None if self.definition is None else self.definition.address,
        )

    def restore_state(self, state: Mapping[str, JsonValue]) -> None:
        saved = ChatFeatureState.model_validate(state)
        self.search_context = saved.search_context
        self.started = time.monotonic() - saved.elapsed_seconds
        self.citation_processor.citation_to_doc = saved.citation_sources
        self.citation_mapping = saved.citation_mapping
        self.gathered_documents = {
            doc.document_id: doc for doc in saved.gathered_documents
        }
        self.chat_files = [file.restore() for file in saved.chat_files]
        self.has_called_search_tool = saved.has_called_search_tool
        if self.code_cells is not None:
            self.code_cells.restore(saved.code_cells)

    def _update_tool_context(self, responses: Sequence[ToolResultMessage]) -> None:
        """Apply accepted tool results to the next request's context policy."""
        for response in responses:
            data = response.details
            if any(
                part.tool_name == SearchTool.NAME
                for part in tool_result_parts(response)
            ):
                self.has_called_search_tool = True
            sources = tool_result_sources(data)
            if sources is not None:
                for document in sources.documents:
                    self.gathered_documents[document.document_id] = document
            if isinstance(data, StagedChatFiles):
                self.chat_files = merged_chat_files(self.chat_files, data.staged_files)
            if sources is None:
                continue
            self.citation_processor.update_citation_mapping(sources.citations)
            for number in sources.citations:
                if source := self.citation_processor.citation_to_doc.get(number):
                    self.citation_mapping[number] = source.document_id

    def _tool_context(self) -> ToolContext:
        """Read feature state that advances only after a completed step."""
        return ToolContext(
            search_context=self.search_context,
            user_memory_context=self.memory,
            citation_mapping=dict(self.citation_mapping),
            next_citation_num=self.citation_processor.get_next_citation_number(),
            skip_search_query_expansion=self.has_called_search_tool,
            chat_files=list(self.chat_files),
            url_snippet_map=extract_url_snippet_map(self.gathered_documents.values()),
            called_name=self.called_name,
            inject_memories_in_prompt=self.inject_memories,
            sandbox_search_files=self._tool_sandbox.search_files.offer
            if self._tool_sandbox is not None
            else None,
            # Browser functions can stay without the sandbox tools, and they
            # write screenshots there.
            sandbox_read_file=self.sandbox_turn.read_vm_file
            if self.sandbox_turn is not None
            else None,
            shows_command_approvals=self.shows_command_approvals,
            connector_auth_note=self._connector_auth_note,
        )

    def _prepare_step(self, state: StepInput) -> PreparedStep:
        previous = state.previous
        if previous is None:
            if self.code_cells is not None:
                self.code_cells.reopen()
            self.search_context = SearchContext()
            self.started = time.monotonic()
            self.gathered_documents = {
                doc.document_id: doc for doc in self.initial_citations.values()
            }
            assistant = None
            for message in state.history:
                if isinstance(message, AssistantMessage):
                    assistant = message
                elif isinstance(message, ToolResultMessage) and assistant is not None:
                    self._update_tool_context([message])
            # Query expansion applies to the current turn only.
            self.has_called_search_tool = False
            self._step_contexts = {}
        received = remap_received_citations(
            [*state.received_inputs, *self._connection_notices(state)],
            self.citation_processor.citation_to_doc,
        )
        if received.new_citations:
            self.citation_processor.update_citation_mapping(received.new_citations)
            for number, document in received.new_citations.items():
                self.citation_mapping[number] = document.document_id
                self.gathered_documents.setdefault(document.document_id, document)
        results = [
            message
            for message in state.messages
            if isinstance(message, ToolResultMessage)
        ]
        # Each step carries only the sources and documents that the run's
        # earlier steps lack, or a new copy of one; readers fold the steps
        # back with RunDocuments. Compare with what earlier steps recorded,
        # each citation number in its own copy, not with a display fold.
        attached_sources: dict[int, SearchDoc] = {}
        attached_documents: dict[str, SearchDoc] = {}
        for message in state.messages:
            if isinstance(message.metadata, ChatMessageMetadata):
                attached_sources.update(message.metadata.sources)
                attached_documents.update(
                    (doc.document_id, doc) for doc in message.metadata.documents
                )
        allowed_tool_names: frozenset[str] | None = None
        tool_choice = ToolChoiceOptions.AUTO
        available_tool_names = {
            tool.name for tool in callable_tools(self.application_tools)
        }
        # The scripted step runs its calls also as the last step.
        if state.step.is_last and not (
            self.mention_calls is not None and state.step.index == 0
        ):
            tool_choice = ToolChoiceOptions.NONE
            allowed_tool_names = frozenset()
            available_tool_names = set()
        scripted = (
            self.mention_calls
            if self.mention_calls is not None and state.step.index == 0
            else None
        )
        code_tool = self._code_tool
        memory_reader = memory_read_name(self.application_tools, self.called_name)
        memory_section = (
            MemorySection(
                index=self.memory.memory_index,
                reader=memory_reader,
                files=self.memory.memory_files if memory_reader is not None else (),
            )
            if self.prompt_shows_memory
            and self.memory is not None
            and self.memory.memory_index is not None
            else None
        )
        context = step_context(
            [*state.history, *state.input_messages, *state.messages],
            ContextSnapshot(
                namespaces=()
                if code_tool is None
                else code_tool.functions.stubs.deferred_namespaces,
                memory=memory_section,
                skills=self.skills_catalog,
            ),
            None if code_tool is None else code_tool.shape,
            first_step=previous is None,
            now=datetime.now(UTC),
            llm_config=self.llm.config,
            checkpoint=None
            if state.checkpoint is None
            else state.checkpoint.covered_through_message_id,
        )
        # The user information holds the MEMORY.md of the prompt's base.
        base_memory = context.base.memory
        prompt = build_chat_prompt(
            tools=self.application_tools,
            persona=self.persona,
            custom_prompt=self.custom_agent_prompt,
            base_prompt=self.base_system_prompt,
            files=self.context_files,
            memory=None
            if self.memory is None
            else self.memory.model_copy(
                update={
                    "memory_index": None if base_memory is None else base_memory.index,
                    "memory_files": () if base_memory is None else base_memory.files,
                }
            ),
            memory_reader=None if base_memory is None else base_memory.reader,
            inject_memories=self.inject_memories,
            reminders_enabled=self.reminders_enabled,
            results=results,
            previous_results=previous.tool_results if previous else [],
            is_last_step=state.step.is_last,
            has_history_citations=bool(self.citation_processor.citation_to_doc),
            preferred_tool=self.preferred_tool,
            called_name=self.called_name,
            code_mode_run_name=self.code_mode_run_name,
            renders_diagrams=self.renders_diagrams,
            files_section=self.files_section,
            timezone=self.timezone,
        )
        request_context = "\n\n".join(
            part
            for part in (
                ADDITIONAL_CONTEXT_PROMPT.format(
                    additional_context=self.additional_context
                )
                if self.additional_context
                else None,
                self.delegated_agents_reminder,
            )
            if part
        )
        request_context_message = (
            UserMessage(
                content=request_context,
                metadata=PromptMetadata(is_reminder=True),
            )
            if request_context
            else None
        )
        input_messages = list(received.messages)
        if self._stop_hook_reason is not None:
            input_messages.append(
                UserMessage(
                    content=STOP_HOOK_INPUT.format(reason=self._stop_hook_reason),
                    metadata=InputMessageMetadata(source=InputSource.AGENT),
                )
            )
            self._stop_hook_reason = None
        all_injected_file_metadata = (
            dict(self.file_metadata) if self.file_metadata else None
        )
        step_replay: StepReplay | None = None
        if self.replays_step_context:
            history = [*state.history, *state.input_messages, *state.messages]
            history.extend(input_messages)
            # The replay matches the messages that the model reads.
            if self.mention_calls is not None:
                history = mention_results_as_input(
                    history, token_counter=estimate_text_tokens
                )
            step_messages = build_step_context(
                history,
                reminder_message=prompt.reminder,
                context_files=self.context_files,
                token_counter=estimate_text_tokens,
                request_context_message=request_context_message,
                all_injected_file_metadata=all_injected_file_metadata,
                available_tool_names=available_tool_names,
            )
            self._step_contexts[state.step.index] = step_messages
            # The runtime names a step's message "<run id>:<step index>".
            run_steps = {
                message.id: _step_index(message.id)
                for message in state.messages
                if isinstance(message, AssistantMessage) and message.id
            }
            earlier_context = {
                message_id: self._step_contexts[index]
                for message_id, index in run_steps.items()
                if index in self._step_contexts
            }
            # Earlier turns' thinking, and a resumed run's, was sent with
            # context that this agent does not hold, so it is not replayed.
            step_replay = StepReplay(
                history_length=len(history),
                context=step_messages,
                earlier_context=earlier_context,
                thinking_ids=frozenset(run_steps)
                if len(earlier_context) == len(run_steps)
                else frozenset(),
            )
        prepare = partial(
            prepare_prompt,
            search_passage_cache=self.search_passage_cache,
            agent_instructions=self.agent_instructions,
            subagent_type_instructions=self.subagent_type_instructions,
            system_prompt=prompt.system_prompt,
            user_info_prompt=prompt.user_info_prompt,
            context=context,
            custom_agent_prompt=prompt.custom_prompt,
            session_files_message=self.session_files_message,
            reminder_message=prompt.reminder,
            request_context_message=request_context_message,
            context_files=self.context_files,
            context_file_citations={
                doc.document_id: number
                for number, doc in self.initial_citations.items()
            },
            token_counter=estimate_text_tokens,
            all_injected_file_metadata=all_injected_file_metadata,
            llm_config=self.llm.config,
            available_tool_names=available_tool_names,
            step_replay=step_replay,
        )
        return PreparedStep(
            input_messages=input_messages,
            allowed_tool_names=allowed_tool_names
            if scripted is None
            else frozenset({ASK_MENTIONED_AGENT_TOOL_NAME}),
            scripted_tool_calls=scripted,
            tool_phase=(_MENTION_PHASE if scripted is not None else _TEXT_PHASE)
            if self._mentions_without_tools
            else None,
            options=GenerationOptions(
                tool_choice=tool_choice, reasoning_effort=self.reasoning_effort
            ),
            output_metadata=ChatMessageMetadata(
                sources=new_or_changed(
                    self.citation_processor.citation_to_doc, attached_sources
                ),
                documents=list(
                    new_or_changed(self.gathered_documents, attached_documents).values()
                ),
                include_citations=self.include_citations,
                elapsed_seconds=time.monotonic() - self.started,
                context=context.change,
                ends_quietly=self._ends_quietly(state.messages),
            ),
            assemble_messages=prepare
            if self.mention_calls is None
            else lambda messages: prepare(
                mention_results_as_input(messages, token_counter=estimate_text_tokens)
            ),
        )

    def _after_step(self, result: StepResult) -> bool:
        self.search_context = update_search_context(
            self.search_context,
            [part for item in result.tool_results for part in tool_result_parts(item)],
        )
        self._update_tool_context(result.tool_results)
        tool_files = [
            file
            for response in result.tool_results
            for part in tool_result_parts(response)
            if isinstance(part.details, CustomToolCallSummary)
            for file in part.details.files or []
        ]
        if tool_files and self._tool_sandbox is not None:
            self._tool_sandbox.tool_files.offer(tool_files)
        if not result.message.tool_calls and not result.message.text:
            error = build_empty_llm_response_error(
                llm=self.llm,
                message=result.message,
                tool_choice=(
                    ToolChoiceOptions.REQUIRED
                    if isinstance(result.options.tool_choice, NamedToolChoice)
                    else result.options.tool_choice
                ),
            )
            # With no reason from the provider, an empty reply waits for the
            # response's agents: an unread result starts the next response.
            nothing_to_add = self._adds_nothing(result.message)
            if error.error_code != EMPTY_LLM_RESPONSE_CODE or not (
                nothing_to_add
                or (
                    self._has_unread_agent_result is not None
                    and self._has_unread_agent_result()
                )
            ):
                raise error
            return self._stop_hooks_continue()
        if result.message.tool_calls:
            return True
        return self._stop_hooks_continue()

    def _stop_hooks_continue(self) -> bool:
        """Run the turn's Stop hooks when the model ends its turn. A hook that
        blocks makes the turn go on with its reason, until the step limit."""
        if self.plugin_hooks is None:
            return False
        reason = stop_hook_reason(
            self.plugin_hooks.run(
                STOP, {"stop_hook_active": self._stop_hook_active}, match=None
            )
        )
        if reason is None:
            self._stop_hook_active = False
            return False
        self._stop_hook_active = True
        self._stop_hook_reason = reason
        return True

    def _finished_cells(
        self, results: list[ToolResultMessage]
    ) -> list[ToolResultAmendment]:
        """Stop the response's open cells and save their final records."""
        if self.code_cells is None:
            return []
        return self.code_cells.finish(results)

    def _suspended_cells(
        self, results: list[ToolResultMessage]
    ) -> list[ToolResultAmendment]:
        """Close the response's cells when the run pauses, and save their final
        records; see CodeCells.suspend."""
        if self.code_cells is None:
            return []
        return self.code_cells.suspend(results)


def fit_chat_feature(build: Callable[..., ChatFeature]) -> ChatFeature:
    """The feature that `build`, a partial of ChatFeature, makes. When its
    instructions and tools leave a small model no room for the conversation, it
    goes without the extra tools, group by group, until they do; a group that
    takes no room, such as deferred code mode functions, stays. The last step
    goes without all of them and the code mode tools, so the tools that stay
    are direct tools; it is taken only when it makes the prompt smaller."""
    feature = build()
    if feature.llm.config.max_input_tokens > SMALL_CONTEXT_TOKENS:
        return feature
    limit = context_budget(feature.llm).input_limit
    room = limit - min(limit // 2, CONVERSATION_ROOM_TOKENS)
    size = feature.fixed_prompt_tokens()
    left_out: frozenset[ToolRank] = frozenset()
    for ranks in EXTRA_TOOL_RANKS:
        if size <= room:
            return feature
        if not any(
            tool.rank in ranks for tool in callable_tools(feature.application_tools)
        ):
            continue
        smaller = build(left_out=left_out | ranks)
        if (smaller_size := smaller.fixed_prompt_tokens()) < size:
            feature, size, left_out = smaller, smaller_size, left_out | ranks
    if size > room and feature.code_mode:
        direct = build(left_out=frozenset().union(*EXTRA_TOOL_RANKS), code_mode=False)
        if direct.fixed_prompt_tokens() < size:
            return direct
    return feature


def build_chat_agent(
    state: AgentState,
    agent_id: str | None,
    previous_run_id: str | None,
    *,
    setup: ChatTurnSetup,
    llm: LLM,
    tools: list[Tool],
    inject_memories: bool,
    with_subagents: bool,
    preferred_tool: ToolPreference | None = None,
    additional_context: str | None = None,
    is_subagent: bool = False,
    depth: int = 0,
    on_drained: Callable[[], None] | None = None,
    question_tool: Callable[[QuestionShape], QuestionTool] | None = None,
    schedule_tools: Callable[[ScheduleShape, str], list[Tool]] | None = None,
    attach_tool_hooks: Callable[[Sequence[Tool]], None] | None = None,
    definition: AgentDefinition | None = None,
    connections: ChatConnections | None = None,
    has_unread_agent_result: Callable[[], bool] | None = None,
    delegate: DelegateBuilder | None = None,
    owned: tuple[DelegateBuilder, str] | None = None,
) -> tuple[Agent, ChatFeature]:
    """Build a chat conversation independently of the current root's feature.
    `definition`: as `ChatFeature` takes it. Only a root gets `delegate`.
    `owned`: the builder and address of the delegated agent that owns this
    agent, whose children it builds again (`owned_subagents`).

    `with_subagents` adds the agent tools. Only callers that deliver follow-up
    responses, such as the web chat, enable them. `depth` counts levels below
    the root; an agent at `MAX_CHILD_DEPTH` cannot start agents.
    """
    # These tools are added separately from the configured tools.
    if setup.search_only or not llm.config.supports_tools:
        with_subagents = False
        question_tool = None
        schedule_tools = None
    if owned is not None:
        create_subagent, agent_types = owned_subagents(
            *owned,
            setup.agent_definitions,
            inject_memories=inject_memories,
            depth=depth + 1,
        )
    else:
        create_subagent = chat_subagent_factory(
            setup=setup,
            llm=llm,
            tools=tools,
            inject_memories=inject_memories,
            depth=depth + 1,
            attach_tool_hooks=attach_tool_hooks,
            connections=connections,
        )
        agent_types = chat_agent_types(
            setup=setup,
            llm=llm,
            tools=tools,
            inject_memories=inject_memories,
            depth=depth + 1,
            attach_tool_hooks=attach_tool_hooks,
            connections=connections,
            delegate=delegate,
        )
    # A restricted key's chat offers only search, in every turn. A model with
    # no tool calls gets the tool only for the scripted step of a question
    # that names agents.
    mention_tool = (
        mentioned_agents_tool(setup, delegate, inject_memories=inject_memories)
        if delegate is not None
        and not is_subagent
        and not setup.search_only
        and (llm.config.supports_tools or bool(setup.agent_mentions))
        else None
    )
    if mention_tool is not None:
        tools = [
            *tools,
            mention_tool,
            EndTurnTool(names_agents=bool(setup.agent_mentions)),
        ]
    build = partial(
        ChatFeature,
        create_subagent=create_subagent if with_subagents else None,
        agent_types=agent_types if with_subagents else (),
        typed_spawn=delegate is not None and setup.can_delegate,
        definition=definition,
        chat_session_id=setup.chat_session_id,
        can_spawn=depth < MAX_CHILD_DEPTH,
        is_subagent=is_subagent,
        messages=state.messages,
        tools=tools,
        code_mode=CODE_MODE_ENABLED and llm.config.supports_tools,
        custom_agent_prompt=setup.custom_agent_prompt,
        session_files_prompt=setup.session_files_prompt,
        additional_context=additional_context,
        context_files=setup.extracted_context_files,
        persona=setup.persona,
        base_system_prompt=setup.base_system_prompt,
        user_memory_context=setup.user_memory_context,
        llm=llm,
        preferred_tool=preferred_tool,
        chat_files=setup.chat_files_for_tools,
        reasoning_effort=setup.reasoning_effort,
        include_citations=setup.new_msg_req.include_citations,
        all_injected_file_metadata=setup.all_injected_file_metadata,
        inject_memories_in_prompt=inject_memories,
        question_tool=question_tool,
        schedule_tools=schedule_tools,
        timezone=setup.new_msg_req.timezone,
        chat_skills=setup.chat_skills,
        attach_tool_hooks=attach_tool_hooks,
        # A background agent's progress reaches no client, a non-streaming
        # caller reads only the final response, and the desktop launcher
        # shows no approval card.
        shows_command_approvals=setup.new_msg_req.stream
        # A named agent streams inside its root's response, which shows its
        # cards.
        and (
            not is_subagent
            or (
                definition is not None
                and mentioned_persona_id(definition.address) is not None
            )
        )
        and setup.new_msg_req.origin is not MessageOrigin.DESKTOP,
        # A subagent's answer goes to its parent, not to a client.
        renders_diagrams=not is_subagent and setup.renders_rich_answers,
        files_section=setup.files_section,
        connections=connections,
        has_unread_agent_result=has_unread_agent_result,
        mention_calls=mention_tool.calls
        if mention_tool is not None and mention_tool.calls
        else None,
    )
    feature = fit_chat_feature(build)
    agent = feature.agent(
        state,
        agent_id=agent_id,
        previous_run_id=previous_run_id,
        user_identity=setup.user_identity,
        on_drained=on_drained,
    )
    return agent, feature


def ended_normally(message: AssistantMessage) -> bool:
    """The model ended its reply itself: a normal stop with no error, not a
    refusal, a cut-off at the token limit or a provider failure."""
    return message.stop_reason == "stop" and message.error_message is None


def mentioned_agents_tool(
    setup: ChatTurnSetup, delegate: DelegateBuilder, *, inject_memories: bool
) -> AskMentionedAgentTool:
    """The root's tool that runs the agents that the question names, in its
    first step. The root waits for them, so it works also for a caller that
    takes no follow-up responses. Every root has it, also for a question that
    names none: a DIRECT tool that came and went with mentions would change
    the cached prompt."""
    return AskMentionedAgentTool(
        setup.agent_mentions,
        lambda run: delegated_chat_agent(
            delegate,
            f"{MENTIONED_AGENT_PREFIX}{run.persona_id}",
            AgentState(messages=list(run.messages), checkpoint=setup.checkpoint),
            inject_memories=inject_memories,
            depth=1,
            role=f"{MENTIONED_AGENT_PREFIX}{run.persona_id}",
        ),
        max_steps=MAX_LLM_CYCLES,
        ends_turn=setup.mentions_only,
    )


def chat_subagent_factory(
    *,
    setup: ChatTurnSetup,
    llm: LLM,
    tools: list[Tool],
    inject_memories: bool,
    depth: int,
    attach_tool_hooks: Callable[[Sequence[Tool]], None] | None = None,
    definition: AgentDefinition | None = None,
    connections: ChatConnections | None = None,
) -> Callable[[], Agent]:
    """Build children at `depth` as saved children are restored; children can
    start children. `definition`: as `ChatFeature` takes it."""
    return lambda: build_chat_agent(
        AgentState(),
        None,
        None,
        setup=setup,
        llm=llm,
        tools=tools,
        inject_memories=inject_memories,
        with_subagents=True,
        is_subagent=True,
        depth=depth,
        attach_tool_hooks=attach_tool_hooks,
        definition=definition,
        connections=connections,
    )[0]


def chat_agent_types(
    *,
    setup: ChatTurnSetup,
    llm: LLM,
    tools: list[Tool],
    inject_memories: bool,
    depth: int,
    attach_tool_hooks: Callable[[Sequence[Tool]], None] | None = None,
    connections: ChatConnections | None = None,
    delegate: DelegateBuilder | None = None,
) -> tuple[AgentType, ...]:
    """The typed agents that an agent of the turn can start at `depth`."""
    built_in = tuple(
        AgentType(
            definition,
            chat_subagent_factory(
                setup=setup,
                llm=llm,
                tools=tools,
                inject_memories=inject_memories,
                depth=depth,
                attach_tool_hooks=attach_tool_hooks,
                definition=definition,
                connections=connections,
            ),
        )
        for definition in setup.agent_definitions
    )
    if delegate is None:
        return built_in
    return built_in + tuple(
        AgentType(
            definition,
            partial(
                delegated_chat_agent,
                delegate,
                definition.address,
                AgentState(),
                inject_memories=inject_memories,
                depth=depth,
                role=definition.address,
            ),
        )
        for definition in setup.delegated_agents
    )


def delegated_chat_agent(
    delegate: DelegateBuilder,
    owner: str | None,
    state: AgentState,
    agent_id: str | None = None,
    previous_run_id: str | None = None,
    *,
    inject_memories: bool,
    depth: int,
    role: str | None,
) -> Agent:
    """An agent with the resources of the delegated agent `owner`: that
    agent itself (`role` is `owner`), or its child of type `role`."""
    child = delegate(owner)
    definition = child.definition
    if role != owner:
        definition = None if role is None else built_in_agent_definition(role)
    return build_chat_agent(
        state,
        agent_id,
        previous_run_id,
        setup=child.setup,
        llm=child.llm,
        tools=child.tools,
        inject_memories=inject_memories,
        with_subagents=True,
        is_subagent=True,
        depth=depth,
        attach_tool_hooks=child.attach_tool_hooks,
        definition=definition,
        connections=child.connections,
        owned=(delegate, owner) if owner is not None else None,
    )[0]


def owned_subagents(
    delegate: DelegateBuilder,
    owner: str,
    definitions: Sequence[AgentDefinition],
    *,
    inject_memories: bool,
    depth: int,
) -> tuple[Callable[[], Agent], tuple[AgentType, ...]]:
    """The untyped and typed children at `depth` of an agent that the
    delegated agent `owner` owns. Each start builds the owner again, so it
    checks the user's access and reads the agent's current settings."""

    def child(role: str | None) -> Callable[[], Agent]:
        return partial(
            delegated_chat_agent,
            delegate,
            owner,
            AgentState(),
            inject_memories=inject_memories,
            depth=depth,
            role=role,
        )

    return child(None), tuple(
        AgentType(definition, child(definition.address)) for definition in definitions
    )
