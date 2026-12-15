"""Exercise main-chat assembly with local, synthetic turn inputs."""

import base64
import json
from collections.abc import Mapping
from functools import partial
from typing import NamedTuple
from unittest.mock import Mock, patch
from uuid import UUID

from pydantic import BaseModel, JsonValue
from scripts.prompt_visualizer.release_desk import SAMPLE_RELEASE, sample_release_desk

from onyx.agents.compaction import messages_after_compaction
from onyx.agents.models import AgentCompletion, InputSource, RunStatus
from onyx.chat.agent import ChatFeature
from onyx.chat.citation_utils import remap_received_citations
from onyx.chat.context_snapshot import StepContext
from onyx.chat.files import build_file_context, extract_context_files
from onyx.chat.models import (
    ChatMessageMetadata,
    ContextSnapshot,
    PersonaPromptConfig,
    PromptMetadata,
    accepted_input_messages,
)
from onyx.chat.prompt_utils import (
    build_chat_prompt,
    callable_tools,
    combine_chat_instructions,
    memory_read_name,
    prepare_prompt,
)
from onyx.chat.run_store import agent_result_message
from onyx.configs.constants import DocumentSource
from onyx.context.models import UserInfo, UserMemoryContext
from onyx.context.search.models import SearchDoc, SearchDocsResponse
from onyx.db.enums import SupportedLanguage, UserFileStatus
from onyx.file_store.models import (
    ChatFileType,
    ExtractedContextFiles,
    FileToolMetadata,
    InMemoryChatFile,
    UserFileMetadata,
)
from onyx.integrations.models import CallCredentials
from onyx.llm.interfaces import LLM, LLMConfig
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.model_request import estimate_text_tokens
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    GenerationRequest,
    ImageContentPart,
    ImageUrlDetail,
    Message,
    TextContent,
    TextContentPart,
    ToolCall,
    ToolChoiceOptions,
    ToolResult,
    ToolResultMessage,
    UserMessage,
)
from onyx.llm.multi_llm import prepare_request_messages
from onyx.prompts.chat_prompts import (
    ADDITIONAL_CONTEXT_PROMPT,
    DEFAULT_SYSTEM_PROMPT,
)
from onyx.prompts.skill_prompts import MENTIONED_SKILL_PROMPT
from onyx.server.features.sandbox.harness_base import (
    CHAT_FILES_DIR,
    chat_file_name,
    session_workspace,
)
from onyx.server.settings.models import Settings
from onyx.skills.models import ChatSkill
from onyx.skills.naming import skill_folder
from onyx.tools.constants import DEFAULT_MAX_OUTPUT_CHARS
from onyx.tools.interface import Tool
from onyx.tools.models import (
    CapabilityEntry,
    CustomToolCallSummary,
    GeneratedImage,
    SearchResult,
    SearchResults,
)
from onyx.tools.tool_implementations.api_app.openapi_parsing import MethodSpec
from onyx.tools.tool_implementations.api_app.rest_tool import RestTool
from onyx.tools.tool_implementations.code_mode.code_mode_tool import (
    CodeModeTool,
)
from onyx.tools.tool_implementations.code_mode.models import (
    CellWindow,
    CodeModeCall,
    CodeModeExecutionResult,
)
from onyx.tools.tool_implementations.code_mode.prompt import (
    format_content,
    observation_heading,
)
from onyx.tools.tool_implementations.code_mode.stubs import (
    build_tool_stubs,
    program_value,
)
from onyx.tools.tool_implementations.file_reader.file_reader_tool import FileReaderTool
from onyx.tools.tool_implementations.images.image_generation_tool import (
    ImageGenerationTool,
)
from onyx.tools.tool_implementations.images.models import FinalImageGenerationResponse
from onyx.tools.tool_implementations.memory.bio_tool import BioTool
from onyx.tools.tool_implementations.memory.memory_tool import (
    CLAUDE_MEMORY_TOOLS,
    MemoryTool,
)
from onyx.tools.tool_implementations.open_url.open_url_tool import (
    OPEN_URL_SHAPES,
    OpenURLTool,
)
from onyx.tools.tool_implementations.postgres.postgres_tool import PostgresTool
from onyx.tools.tool_implementations.question.question_tool import QuestionTool
from onyx.tools.tool_implementations.sandbox.browser_tools import (
    SandboxBrowser,
    build_browser_tools,
)
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    SANDBOX_TOOLS,
    LoadSkillTool,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.tools.tool_implementations.skills.skill_tools import (
    SKILL_READ_SHAPES,
    SkillsListTool,
    SkillsReadTool,
)
from onyx.tools.tool_implementations.web_search.web_search_tool import WebSearchTool
from shared_configs.enums import WebSearchProviderType

MCP_LOOKUP = "MCP release lookup"
WEB_THEN_IMAGE = "Web search → generated image"


# The first option supplies the default for a new walkthrough.
STAGES = (
    (
        "Instructions",
        "Choose the base prompt and the guidance for configured tools.",
        {
            "Code mode": ("On", "Off"),
            "Firecracker VMs": ("On", "Off"),
            "Agent": ("Default", "Custom", "Replace base", "Empty base"),
            "Project instructions": ("Off", "On"),
            "Date awareness": ("On", "Off"),
            "Company context": ("Off", "On"),
            "Tools": (
                "Connected workspace",
                "New workspace",
                "All tools",
                "None",
                "Internal search",
                "Web search",
                "Web without site filter",
                "Open URL · indexed only",
                "File reader",
                "Memory",
                "Images",
                "Postgres",
                "OpenAPI action",
            ),
            "MCP server": ("Off", "Release desk"),
        },
    ),
    (
        "Fixed context",
        "Inspect the messages that precede conversation history.",
        {
            "Personalization": (
                "Profile and memories",
                "Profile and memories · French",
                "Language default",
                "Profile only",
            ),
            "Skills": ("Workspace default", "None", "Catalog", "Mentioned skill"),
            "Agent role": (
                "Root with delegation",
                "Root",
                "Delegated",
                "Delegated at depth limit",
            ),
            "Project files": (
                "None",
                "Inline document",
                "Inline image",
                "Indexed overflow",
                "Unindexed overflow",
            ),
        },
    ),
    (
        "Conversation",
        "Replay a sample branch through the current user message.",
        {
            "History": ("First turn", "Follow-up", "Compacted", "Compacted attachment"),
            "Attachment": (
                "None",
                "Image",
                "51 images",
                "Text file",
                "Pending text",
                "Unavailable text",
                "Table",
            ),
        },
    ),
    (
        "Model step",
        "Inspect the tool exchange, file notices and trailing instructions.",
        {
            "Previous step": (
                "No tool call",
                "Internal search",
                "Web search",
                MCP_LOOKUP,
                WEB_THEN_IMAGE,
                "Repeated passages",
                "Generated image",
            ),
            "Cycle": ("Normal", "Last allowed"),
            "Reminders": ("Enabled", "Disabled"),
            "Between-step input": (
                "None",
                "User follow-up",
                "Child result with citation",
            ),
            "Task prompt": ("None", "Custom task"),
            "Request context": ("None", "Additional context"),
            "Preferred tool": ("None", "Web search"),
            "Earlier citations": ("None", "Available"),
        },
    ),
    (
        "Model input",
        "Apply model capabilities, serialize messages and inspect the provider cache boundaries.",
        {
            "Provider": ("OpenAI", "Anthropic", "Azure with image cap"),
            "Vision": ("Enabled", "Disabled"),
        },
    ),
)

FILE_TEXT = "The release owner checks the canary for 30 minutes before rollout."
COMPANY_NAME = "Example Labs"
FILE_NAME = "release-checklist.md"
FILE_ID = "00000000-0000-0000-0000-000000000001"


GuidedTool = type[
    WebSearchTool | SearchTool | ImageGenerationTool | MemoryTool | PostgresTool
]


class SampleStep(NamedTuple):
    assistant: AssistantMessage
    results: list[ToolResultMessage]
    tool_types: list[GuidedTool]


def sample_exchange(choice: str, call_number: int = 1) -> SampleStep:
    details: BaseModel | None = None
    tool: GuidedTool
    arguments: dict[str, JsonValue]
    if choice == "Web search":
        tool = WebSearchTool
        arguments = {"queries": ["canary release checklist"]}
        content = "Release guide [1]: observe the canary before rollout."
        doc = SearchDoc(
            document_id="https://example.org/guide",
            chunk_ind=0,
            semantic_identifier="Release guide",
            blurb=content,
            source_type=DocumentSource.WEB,
            boost=0,
            hidden=False,
            metadata={},
            match_highlights=[],
        )
        details = SearchDocsResponse(
            search_docs=[doc], citation_mapping={1: doc.document_id}
        )
        content = SearchResults(
            results=[
                SearchResult(
                    document=1,
                    title=doc.semantic_identifier,
                    url=doc.document_id,
                    content=content,
                )
            ]
        ).model_dump_json()
    elif choice == "Generated image":
        tool = ImageGenerationTool
        arguments = {"prompt": "A release timeline"}
        content = json.dumps(
            [{"file_id": FILE_ID, "revised_prompt": "A release timeline"}]
        )
        details = FinalImageGenerationResponse(
            generated_images=[
                GeneratedImage(
                    file_id=FILE_ID,
                    url="release-timeline.png",
                    revised_prompt="A release timeline",
                )
            ]
        )
    else:
        tool = SearchTool
        arguments = {"queries": ["release checklist"]}
        content = SearchResults(
            results=[SearchResult(document=1, title=FILE_NAME, content=FILE_TEXT)]
        ).model_dump_json()
    call = ToolCall(id=f"call_{call_number}", name=tool.NAME, arguments=arguments)
    result = ToolResultMessage(
        tool_call_id=call.id, tool_name=tool.NAME, content=content, details=details
    )
    if choice == "Repeated passages":
        passage = FILE_TEXT * 10
        repeated = [
            result.model_copy(
                update={
                    "tool_call_id": f"call_{n}",
                    "content": json.dumps(
                        {
                            "results": [
                                {"document": n, "title": FILE_NAME, "content": passage}
                            ]
                        }
                    ),
                    "details": SearchDocsResponse(
                        search_docs=[], citation_mapping={n: FILE_ID}
                    ),
                }
            )
            for n in (1, 2)
        ]
        return SampleStep(
            AssistantMessage(
                content=[
                    call.model_copy(update={"id": r.tool_call_id}) for r in repeated
                ]
            ),
            repeated,
            [tool],
        )
    return SampleStep(AssistantMessage(content=[call]), [result], [tool])


def has_sample_skills(choices: Mapping[str, str]) -> bool:
    if choices["Skills"] == "Workspace default":
        return choices["Tools"] == "All tools"
    return choices["Skills"] != "None"


def sample_tools(
    choices: Mapping[str, str],
    family: ToolFamily,
    result_tools: list[GuidedTool],
    llm: LLM,
) -> list[Tool]:
    configured = choices["Tools"]
    all_tools = configured == "All tools"
    profiles = {
        "Internal search": SearchTool,
        "Web search": WebSearchTool,
        "Web without site filter": WebSearchTool,
        "Memory": MemoryTool,
        "Images": ImageGenerationTool,
        "Postgres": PostgresTool,
    }
    selected = set(result_tools)
    if all_tools:
        selected.update(profiles.values())
    elif configured in ("New workspace", "Connected workspace"):
        selected.add(MemoryTool)
        if configured == "Connected workspace":
            selected.update((SearchTool, PostgresTool, WebSearchTool))
    elif configured in profiles:
        selected.add(profiles[configured])
    if choices["Preferred tool"] == "Web search":
        selected.add(WebSearchTool)
    session_id = UUID(FILE_ID)
    tools: list[Tool] = []
    if all_tools or configured == "OpenAPI action":
        tools.append(
            RestTool(
                integration_id=43,
                integration_name="Release desk",
                headers={},
                approval=None,
                action_id=1,
                action_key="get_change",
                credentials=CallCredentials(
                    integration_id=43,
                    auth_method=None,
                    connection_id=None,
                    connection_user_id=None,
                    headers={},
                ),
                base_url="https://release-desk.invalid",
                method_spec=MethodSpec(
                    name="get_change",
                    raw_name="get_change",
                    summary="Look up a release change by ID.",
                    method="get",
                    path="/changes/{change_id}",
                    spec={
                        "parameters": [
                            {
                                "in": "path",
                                "name": "change_id",
                                "required": True,
                                "schema": {"type": "string"},
                            }
                        ]
                    },
                ),
            )
        )
    if SearchTool in selected:
        tools.append(SearchTool(2, Mock(), Mock(), llm, Mock(), None, None))
    indexed_only = configured == "Open URL · indexed only"
    if WebSearchTool in selected and not indexed_only:
        owner = "onyx.tools.tool_implementations.web_search.web_search_tool"
        with (
            patch(f"{owner}.get_session_with_current_tenant"),
            patch(
                f"{owner}.fetch_active_web_search_provider",
                return_value=Mock(
                    provider_type=WebSearchProviderType.SEARXNG, api_key=None, config={}
                ),
            ),
            patch(
                f"{owner}.build_search_provider_from_config",
                return_value=Mock(
                    supports_site_filter=configured != "Web without site filter"
                ),
            ),
        ):
            tools.append(WebSearchTool(3))
    if configured == "New workspace" or WebSearchTool in selected or indexed_only:
        tools.append(
            OpenURLTool(
                4,
                Mock(),
                Mock(),
                content_provider=None if indexed_only else Mock(),
                web_fetch_disabled=indexed_only,
                shape=OPEN_URL_SHAPES[family],
            )
        )
    if MemoryTool in selected:
        if family is ToolFamily.CLAUDE:
            tools.extend(
                tool(5, UUID(int=1), session_id, "ask", True)
                for tool in CLAUDE_MEMORY_TOOLS
            )
        else:
            tools.append(BioTool(5, UUID(int=1), session_id, "ask", True, llm))
    if ImageGenerationTool in selected:
        with patch(
            "onyx.tools.tool_implementations.images.image_generation_tool.get_image_generation_provider"
        ):
            tools.append(ImageGenerationTool(Mock(), 6, session_id))
    if PostgresTool in selected:
        tools.append(PostgresTool(Mock(), Mock()))
    if all_tools or configured == "File reader":
        tools.append(FileReaderTool(7, [session_id], []))
    skills_available = has_sample_skills(choices)
    sandbox = choices["Firecracker VMs"] == "On"
    if sandbox:
        toolset = SANDBOX_TOOLS[family]
        # Only the tool schemas are rendered. A live turn reserves a cache generation.
        turn = Mock(
            spec=SandboxTurn, shell=toolset.shell, workdir=session_workspace(session_id)
        )
        tools.extend(tool(turn) for tool in toolset.tools)
        tools.extend(build_browser_tools(SandboxBrowser(turn)))
        if skills_available:
            tools.append(LoadSkillTool(turn))
    if skills_available:
        tools.extend(
            kind(Mock(), SKILL_READ_SHAPES[family], with_sandbox=sandbox)
            for kind in (SkillsListTool, SkillsReadTool)
        )
    return tools


def program_cell(
    code_tool: CodeModeTool,
    cell_id: int,
    code: str,
    output: str,
    calls: list[CodeModeCall],
) -> tuple[AssistantMessage, ToolResultMessage]:
    cell = CodeModeExecutionResult(
        cell_id=cell_id,
        code=code,
        status="completed",
        tool_call_count=len(calls),
        stdout=output,
        calls=calls,
    )
    content = format_content(
        CellWindow(stdout=output, calls=calls, tool_call_count=len(calls)),
        heading=observation_heading(cell),
        status=cell.status,
        cell_id=cell_id,
        wait_name=code_tool.shape.wait_name,
        cell_calls=calls,
        max_chars=DEFAULT_MAX_OUTPUT_CHARS,
        end=None,
        discarded=None,
        elided_chars=0,
    )
    outer = ToolCall(
        id=f"call_{cell_id}", name=code_tool.name, arguments={"code": code}
    )
    return AssistantMessage(content=[outer]), ToolResultMessage(
        tool_call_id=outer.id, tool_name=outer.name, content=content.text, details=cell
    )


def program_exchange(
    calls: list[ToolCall],
    results: list[ToolResultMessage],
    code_tool: CodeModeTool,
    first_cell_id: int,
) -> tuple[list[Message], list[ToolResultMessage]]:
    stubs = build_tool_stubs(code_tool.shape, code_tool.inner_tools)
    exchange: list[Message] = []
    observations: list[ToolResultMessage] = []
    if any(isinstance(r.details, CustomToolCallSummary) for r in results):
        query = "release rollout stage owner"
        limit = code_tool.shape.search_limit_argument
        search = f"print(await {code_tool.shape.search_name}({query!r}, {limit}=1))"
        matches = stubs.tool_index.matches(query, 1, limit)
        assistant, observation = program_cell(
            code_tool, first_cell_id, search, str(matches), []
        )
        exchange.extend((assistant, observation))
        observations.append(observation)
    cell_id = first_cell_id + len(observations)
    inner = []
    lines = []
    output = []
    for index, (call, result) in enumerate(zip(calls, results, strict=True)):
        name = code_tool.called_name(call.name)
        args = ", ".join(f"{key}={value!r}" for key, value in call.arguments.items())
        lines.append(f"print(await {name}({args}))")
        details = result.details
        function = stubs.functions[name.removeprefix("tools.")]
        value = program_value(
            function, ToolResult(content=result.content, details=details)
        )
        output.append(str(value))
        inner.append(
            CodeModeCall(
                index=index,
                id=f"call_{cell_id}:{index}",
                tool_name=call.name,
                tool_id=function.tool.id,
                display_name=function.tool.display_name,
                function_name=function.function_name,
                arguments=call.arguments,
                content=result.content,
                state="ok",
                details=details
                if isinstance(
                    details,
                    (
                        SearchDocsResponse,
                        FinalImageGenerationResponse,
                        CustomToolCallSummary,
                    ),
                )
                else None,
            )
        )
    assistant, observation = program_cell(
        code_tool, cell_id, "\n".join(lines), "\n".join(output), inner
    )
    exchange.extend((assistant, observation))
    observations.append(observation)
    return exchange, observations


def sample_history(choices: Mapping[str, str]) -> tuple[list[Message], list[ChatSkill]]:
    pick = choices.__getitem__
    history: list[Message] = []
    if pick("History") != "First turn":
        history.extend(
            [
                UserMessage(content="What should we check before rollout?"),
                AssistantMessage(
                    content=[
                        TextContent(
                            text="Start with the release checklist and confirm the canary is healthy."
                        )
                    ]
                ),
            ]
        )
    forgotten = pick("History") == "Compacted attachment"
    if forgotten:
        history.insert(
            0,
            UserMessage(
                content="Earlier attachment: incident.md",
                metadata=PromptMetadata(file_id="old"),
            ),
        )
    question = (
        "Draft a rollout checklist." if not history else "Who owns the canary check?"
    )
    if pick("MCP server") == "Release desk" or pick("Previous step") == MCP_LOOKUP:
        question = f"What stage is release {SAMPLE_RELEASE} in, and who owns it?"
    attachment = pick("Attachment")
    if attachment in ("Text file", "Pending text", "Unavailable text", "Table"):
        name = "checks.csv" if attachment == "Table" else FILE_NAME
        history.append(
            build_file_context(
                tool_file_id=FILE_ID,
                filename=name,
                file_type=ChatFileType.TABULAR
                if attachment == "Table"
                else ChatFileType.PLAIN_TEXT,
                content_text=FILE_TEXT if attachment == "Text file" else None,
                content_pending=attachment == "Pending text",
                vm_path=f"{CHAT_FILES_DIR}/{chat_file_name(FILE_ID, name)}"
                if pick("Firecracker VMs") == "On"
                else None,
            ).message
        )
    history.append(
        UserMessage(
            content=[
                TextContentPart(text=question),
                *[
                    ImageContentPart(
                        image_url=ImageUrlDetail(
                            url=f"https://example.org/canary-{n}.png"
                        )
                    )
                    for n in range(51 if pick("Attachment") == "51 images" else 1)
                ],
            ]
            if pick("Attachment") in ("Image", "51 images")
            else question
        )
    )
    skill = ChatSkill(
        name="release-review",
        folder=skill_folder("release-review"),
        description="Review rollout readiness.",
        version_id=UUID(FILE_ID),
    )

    if pick("Skills") == "Mentioned skill":
        history.append(
            UserMessage(
                content=MENTIONED_SKILL_PROMPT.format(
                    name=skill.name, instructions="List each check and its owner."
                ),
                metadata=PromptMetadata(is_input_context=True),
            )
        )
    if pick("History") in ("Compacted", "Compacted attachment"):
        history = messages_after_compaction(
            history,
            3 if forgotten else 2,
            summary="The user is preparing a rollout and needs a canary checklist.",
        )

    return history, [skill] if has_sample_skills(choices) else []


def sample_project_files(mode: str, *, file_reader: bool) -> ExtractedContextFiles:
    image = mode == "Inline image"
    metadata = UserFileMetadata(
        id=UUID(FILE_ID),
        file_id=FILE_ID,
        name="canary.png" if image else FILE_NAME,
        file_type="image/png" if image else "text/plain",
        token_count=128000 if mode.endswith("overflow") else 16,
        status=UserFileStatus.SKIPPED
        if mode == "Unindexed overflow"
        else UserFileStatus.COMPLETED,
    )
    loaded = InMemoryChatFile(
        file_id=FILE_ID,
        filename=metadata.name,
        file_type=ChatFileType.IMAGE if image else ChatFileType.PLAIN_TEXT,
        content=base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aN1sAAAAASUVORK5CYII="
        )
        if image
        else FILE_TEXT.encode(),
    )
    with (
        patch("onyx.chat.files.load_in_memory_chat_files", return_value=[loaded]),
        patch("onyx.chat.files.DISABLE_VECTOR_DB", file_reader),
    ):
        return extract_context_files(
            [metadata] if mode != "None" else [],
            llm_max_context_window=128000,
            reserved_token_count=0,
        )


def preview(
    stage: int, choices: Mapping[str, str]
) -> tuple[list[BaseModel], list[Tool], LLMConfig, GenerationOptions]:
    pick = choices.__getitem__
    configured = pick("Tools")
    azure = pick("Provider") == "Azure with image cap"
    config = LLMConfig(
        model_provider="azure" if azure else pick("Provider").lower(),
        model_name="claude-haiku-4-5" if pick("Provider") == "Anthropic" else "gpt-4.1",
        supports_images=pick("Vision") == "Enabled",
        max_input_tokens=128000,
        temperature=0,
    )
    prior = pick("Previous step")
    release_desk = (
        sample_release_desk()
        if pick("MCP server") == "Release desk" or prior == MCP_LOOKUP
        else None
    )
    if prior == MCP_LOOKUP and release_desk is not None:
        steps = [
            SampleStep(
                AssistantMessage(content=[release_desk.call]), [release_desk.result], []
            )
        ]
    elif prior == WEB_THEN_IMAGE:
        steps = [
            sample_exchange("Web search"),
            sample_exchange("Generated image", call_number=2),
        ]
    elif prior == "No tool call":
        steps = []
    else:
        steps = [sample_exchange(prior)]
    tool_types = [kind for step in steps for kind in step.tool_types]
    llm = Mock(spec=LLM, config=config)
    configured_tools = sample_tools(choices, config.tool_family, tool_types, llm)
    if release_desk is not None:
        configured_tools.extend(release_desk.tools)
    personalization = pick("Personalization")
    memory = (
        UserMemoryContext(
            user_info=UserInfo(
                name="Alex",
                role="Release engineer",
                language=None
                if personalization == "Profile and memories"
                else SupportedLanguage.FR,
                organization_profile={"Department": "Engineering"},
                placeholder_values={"department": "Engineering"},
            ),
            user_preferences="Use short checklists.",
            memory_index="- I maintain the release checklist.",
        )
        if personalization != "Language default"
        else None
    )
    agent = pick("Agent")
    instructions = (
        "Name the person or team responsible for each release check."
        if agent != "Default"
        else None
    )
    persona = PersonaPromptConfig(
        system_prompt=instructions,
        task_prompt="End with the next check. {{CITATION_GUIDANCE}}"
        if pick("Task prompt") == "Custom task"
        else None,
        datetime_aware=pick("Date awareness") == "On",
        replace_base_system_prompt=agent == "Replace base",
    )
    custom = combine_chat_instructions(
        "Use the release checklist." if pick("Project instructions") == "On" else None,
        instructions,
        persona.replace_base_system_prompt,
    )
    files = sample_project_files(
        pick("Project files"),
        file_reader=configured in ("File reader", "All tools"),
    )
    history, skills = sample_history(choices)
    role = pick("Agent role")
    skill_store = "onyx.tools.tool_implementations.skills.skill_tools"
    with (
        patch(f"{skill_store}.get_session_with_current_tenant"),
        patch(f"{skill_store}.list_chat_skills", return_value=skills),
        patch(f"{skill_store}.unavailable_need_names", return_value=[]),
    ):
        chat = ChatFeature(
            messages=history,
            tools=configured_tools,
            custom_agent_prompt=custom,
            base_system_prompt=DEFAULT_SYSTEM_PROMPT,
            context_files=files,
            persona=persona,
            user_memory_context=memory,
            llm=llm,
            code_mode=pick("Code mode") == "On",
            is_subagent=role in ("Delegated", "Delegated at depth limit"),
            create_subagent=Mock() if role != "Root" else None,
            can_spawn=role != "Delegated at depth limit",
            question_tool=partial(
                QuestionTool,
                tenant_id="preview",
                chat_session_id=UUID(FILE_ID),
                response_id=1,
            )
            if role == "Root with delegation"
            else None,
        )
    tools = chat.application_tools
    code_tool = next((tool for tool in tools if isinstance(tool, CodeModeTool)), None)
    exchange: list[Message] = []
    results: list[ToolResultMessage] = []
    previous_results: list[ToolResultMessage] = []
    next_cell = 1
    for step in steps:
        if code_tool and all(
            any(tool.name == r.tool_name for tool in code_tool.inner_tools)
            for r in step.results
        ):
            messages, observations = program_exchange(
                step.assistant.tool_calls, step.results, code_tool, next_cell
            )
            exchange.extend(messages)
            results.extend(observations)
            previous_results = observations[-1:]
            next_cell += len(observations)
        else:
            exchange.extend([step.assistant, *step.results])
            results.extend(step.results)
            previous_results = step.results
    chat._update_tool_context(results)
    if pick("Between-step input") == "Child result with citation":
        doc = SearchDoc(
            document_id="release-notes",
            chunk_ind=0,
            semantic_identifier="Release notes",
            blurb="The canary check passed.",
            source_type=DocumentSource.FILE,
            boost=0,
            hidden=False,
            metadata={},
            match_highlights=[],
        )
        child = agent_result_message(
            AgentCompletion(
                run_id="release-review",
                agent_path="/root/release-review",
                status=RunStatus.COMPLETE,
                output=AssistantMessage(
                    content=[TextContent(text="The canary check passed [7].")],
                    metadata=ChatMessageMetadata(sources={7: doc}),
                ),
            ),
            still_running=[],
        )
        received = remap_received_citations(
            [child], chat.citation_processor.citation_to_doc
        )
        exchange.extend(received.messages)
        chat.citation_processor.update_citation_mapping(received.new_citations)
    last = pick("Cycle") == "Last allowed"
    with patch(
        "onyx.prompts.prompt_utils.load_settings",
        return_value=Settings(
            company_name=COMPANY_NAME if pick("Company context") == "On" else None
        ),
    ):
        prompt = build_chat_prompt(
            tools=tools,
            called_name=chat.called_name,
            code_mode_run_name=chat.code_mode_run_name,
            persona=persona,
            custom_prompt=custom,
            base_prompt="" if agent == "Empty base" else DEFAULT_SYSTEM_PROMPT,
            files=files,
            memory=memory,
            memory_reader=memory_read_name(tools, chat.called_name),
            inject_memories=personalization
            in ("Profile and memories", "Profile and memories · French"),
            reminders_enabled=pick("Reminders") == "Enabled",
            results=results,
            previous_results=previous_results,
            is_last_step=last,
            has_history_citations=bool(chat.citation_processor.citation_to_doc)
            or pick("Earlier citations") == "Available",
            preferred_tool=CapabilityEntry(tool_id=3)
            if pick("Preferred tool") == "Web search"
            else None,
        )

    if pick("Between-step input") == "User follow-up":
        exchange.extend(
            accepted_input_messages(
                message_id="input-1",
                content="Also include a rollback check.",
                source=InputSource.HUMAN,
                source_run_id=None,
                mentions=[],
                skill_messages=[],
            )
        )
    fixed_files = (
        files if stage >= 3 else files.model_copy(update={"file_metadata_for_tool": []})
    )
    request_context = ADDITIONAL_CONTEXT_PROMPT.format(
        additional_context="The release window closes at 16:00 UTC."
    )
    # A first turn: the prompt prefix holds the current context.
    snapshot = ContextSnapshot(
        namespaces=()
        if code_tool is None
        else code_tool.functions.stubs.deferred_namespaces,
        skills=chat.skills_catalog,
    )
    with patch("onyx.chat.prompt_formatting.ENABLE_AZURE_IMAGE_CAP", azure):
        messages = prepare_prompt(
            (history if stage >= 2 else []) + (exchange if stage >= 3 else []),
            system_prompt=prompt.system_prompt,
            custom_agent_prompt=prompt.custom_prompt,
            search_passage_cache=chat.search_passage_cache,
            user_info_prompt=prompt.user_info_prompt if stage >= 1 else None,
            context=StepContext(
                change=None,
                snapshot=snapshot,
                base=snapshot,
                base_message_id=None,
                told={},
                shape=None if code_tool is None else code_tool.shape,
            )
            if stage >= 1
            else None,
            agent_instructions=chat.agent_instructions if stage >= 1 else None,
            context_files=fixed_files if stage >= 1 else None,
            context_file_citations={
                doc.document_id: number
                for number, doc in chat.initial_citations.items()
            },
            token_counter=estimate_text_tokens,
            reminder_message=prompt.reminder if stage >= 3 else None,
            request_context_message=UserMessage(
                content=request_context, metadata=PromptMetadata(is_reminder=True)
            )
            if stage >= 3 and pick("Request context") == "Additional context"
            else None,
            all_injected_file_metadata={
                "old": FileToolMetadata(
                    file_id="old",
                    filename="incident.md",
                    approx_char_count=240,
                )
            }
            if pick("History") == "Compacted attachment" and stage >= 3
            else None,
            available_tool_names=set()
            if last
            else {t.name for t in callable_tools(tools)},
            llm_config=config if stage == 4 else None,
        )
    options = GenerationOptions(
        tool_choice=ToolChoiceOptions.NONE if last else ToolChoiceOptions.AUTO,
        reasoning_effort=chat.reasoning_effort,
    )
    if stage == 4:
        serialized, _ = prepare_request_messages(
            GenerationRequest(messages=messages, options=options), config
        )
        return list(serialized), tools, config, options
    return list(messages), tools, config, options
