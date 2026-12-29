"""Build chat instructions, reminders, and prompts from conversation history."""

import json
from collections.abc import Callable, Mapping, Sequence
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from onyx.chat.citation_utils import result_cites_documents
from onyx.chat.context_snapshot import StepContext, change_reminders
from onyx.chat.models import (
    ChatPrompt,
    ChatReminderContext,
    ContextDocument,
    ContextDocuments,
    PersonaPromptConfig,
    PromptMetadata,
    SearchPassages,
    StepReplay,
)
from onyx.chat.prompt_formatting import (
    count_message_tokens,
    prepare_model_messages,
    prompt_metadata,
)
from onyx.chat.tool_results import tool_result_parts
from onyx.configs import app_configs
from onyx.context.models import UserMemoryContext
from onyx.context.search.models import SearchDocsResponse
from onyx.db.enums import SUPPORTED_LANGUAGE_ENGLISH_NAMES, SupportedLanguage
from onyx.db.persona import get_default_behavior_persona
from onyx.db.user_file import calculate_user_files_token_count
from onyx.file_store.models import (
    ExtractedContextFiles,
    FileDescriptor,
    FileToolMetadata,
)
from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import (
    AssistantMessage,
    Message,
    SystemMessage,
    ThinkingContent,
    ToolResultMessage,
    UserMessage,
)
from onyx.prompts.chat_prompts import (
    ANSWER_COMPLETENESS_REMINDER,
    ANSWER_COVERAGE_GUIDANCE,
    DEFAULT_SYSTEM_PROMPT,
    IMAGE_GEN_REMINDER,
    LAST_CYCLE_CITATION_REMINDER,
    OPEN_URL_REMINDER,
    REQUIRE_CITATION_GUIDANCE,
    TOOL_PREFERENCE_GUIDANCE,
    TOOL_PREFERENCE_LAST_STEP_GUIDANCE,
    TOOL_PREFERENCE_REMINDER,
)
from onyx.prompts.prompt_utils import (
    apply_prompt_placeholders,
    get_company_context,
    substitute_user_placeholders,
)
from onyx.prompts.sandbox_tools import (
    CODE_FILE_GUIDANCE,
    CODE_FILE_LIBRARY_GUIDANCE,
    CODE_MODE_VM_GUIDANCE,
    ENVIRONMENT_SECTION,
    FILE_EDIT_GUIDANCE,
    FILE_EDIT_SHELL_USE,
    SHELL_FILE_WRITE_GUIDANCE,
    SHELL_SEPARATOR_GUIDANCE,
)
from onyx.prompts.tool_prompts import (
    CODE_MODE_GUIDANCE,
    DOCUMENTS_GUIDANCE,
    LIBRARY_DOCUMENTS_ONLY_GUIDANCE,
    LIBRARY_WITHOUT_TOOLS_GUIDANCE,
    OPEN_URL_AFTER_WEB_SEARCH_GUIDANCE,
    TOOL_DESCRIPTION_SEARCH_GUIDANCE,
    TOOL_SECTION_HEADER,
)
from onyx.prompts.user_info import (
    BASIC_INFORMATION_PROMPT,
    ORGANIZATION_PROFILE_PROMPT,
    QUERY_LANGUAGE_PROMPT,
    TEAM_INFORMATION_PROMPT,
    USER_FULL_NAME_PROMPT,
    USER_INFORMATION_FRAMING,
    USER_INFORMATION_HEADER,
    USER_LANGUAGE_PROMPT,
    USER_MEMORY_FILES_PROMPT,
    USER_MEMORY_PROMPT,
    USER_PREFERENCES_PROMPT,
    USER_ROLE_PROMPT,
)
from onyx.server.features.sandbox.harness_base import CHAT_FILES_DIR
from onyx.server.features.sandbox.models import session_workspace
from onyx.tools.constants import (
    FILE_READER_TOOL_NAME,
)
from onyx.tools.interface import Tool
from onyx.tools.models import DIRECT_CALL, ToolPreference
from onyx.tools.ordering import ToolRank, tool_order
from onyx.tools.tool_implementations.code_mode.prompt import deferred_namespaces_text
from onyx.tools.tool_implementations.code_mode.sandbox import TOOLS_NAMESPACE
from onyx.tools.tool_implementations.code_mode.shapes import CODE_MODE_SHAPES
from onyx.tools.tool_implementations.images.image_generation_tool import (
    ImageGenerationTool,
)
from onyx.tools.tool_implementations.images.models import FinalImageGenerationResponse
from onyx.tools.tool_implementations.memory.bio_tool import MEMORY_TOOLS
from onyx.tools.tool_implementations.memory.memory_tool import (
    MemoryReadTool,
)
from onyx.tools.tool_implementations.memory.past_chat_tools import PAST_CHAT_TOOLS
from onyx.tools.tool_implementations.open_url.open_url_tool import (
    OPEN_URL_SHAPES,
    OpenURLTool,
)
from onyx.tools.tool_implementations.postgres.postgres_tool import PostgresTool
from onyx.tools.tool_implementations.sandbox.browser_tools import browser_tools_for
from onyx.tools.tool_implementations.sandbox.models import BrowserTarget
from onyx.tools.tool_implementations.sandbox.sandbox_tools import (
    DOCUMENT_TOOLS,
    SANDBOX_TOOLS,
    ArtifactTool,
    ExecCommandTool,
    LibraryCreateLibraryFileTool,
    LibraryWriteTool,
    SandboxTool,
)
from onyx.tools.tool_implementations.sandbox.shapes import SHELL_TOOL_NAMES
from onyx.tools.tool_implementations.search.search_tool import SearchTool
from onyx.tools.tool_implementations.web_search.web_search_tool import WebSearchTool
from onyx.tools.tool_implementations.widgets.shapes import (
    WIDGET_GUIDE_DESCRIPTION,
    WIDGET_SHAPES,
)
from onyx.utils.logger import setup_logger
from onyx.utils.timing import log_function_time

logger = setup_logger()


def callable_tools(tools: Sequence[Tool]) -> list[Tool]:
    """The offered tools, then the tools that run inside their calls."""
    return [*tools, *(inner for tool in tools for inner in tool.inner_tools)]


def memory_read_name(
    tools: Sequence[Tool], called_name: Callable[[str], str]
) -> str | None:
    """The name the model calls the memory read function by; None when the
    turn has none."""
    return next(
        (
            called_name(tool.name)
            for tool in callable_tools(tools)
            if isinstance(tool, MemoryReadTool)
        ),
        None,
    )


def build_chat_reminder(
    context: ChatReminderContext,
    results: Sequence[ToolResultMessage],
    previous_results: Sequence[ToolResultMessage],
    *,
    enabled: bool,
    has_history_citations: bool = False,
) -> str | None:
    """`results` are this turn's tool results; `previous_results` the last step's."""
    if not enabled:
        return context.persona_task_prompt
    reminder_text = context.persona_task_prompt
    parts = [part for result in results for part in tool_result_parts(result)]
    # Only suggest opening URLs when this agent has the tool.
    if (
        not any(part.tool_name == ImageGenerationTool.NAME for part in parts)
        and context.open_url_reminder is not None
        and not context.out_of_cycles
        and any(
            part.tool_name == WebSearchTool.NAME
            and isinstance(part.details, SearchDocsResponse)
            and part.details.search_docs
            for result in previous_results
            for part in tool_result_parts(result)
        )
    ):
        reminder_text = context.open_url_reminder
    return build_reminder_message(
        reminder_text=reminder_text,
        include_citation_reminder=any(
            result_cites_documents(result) for result in results
        )
        or context.has_context_documents
        or has_history_citations,
        include_image_reminder=any(
            isinstance(part.details, FinalImageGenerationResponse)
            and part.details.generated_images
            for part in parts
        ),
        is_last_cycle=context.out_of_cycles,
    )


def combine_chat_instructions(
    project_instructions: str | None,
    agent_instructions: str | None,
    replace_base_system_prompt: bool,
) -> str | None:
    if replace_base_system_prompt:
        return project_instructions or None
    if project_instructions and agent_instructions:
        return (
            f"Project instructions:\n{project_instructions}\n\n"
            f"Agent instructions:\n{agent_instructions}\n\n"
            "If these instructions conflict, follow the agent instructions."
        )
    return agent_instructions or project_instructions or None


def prompt_has_user_info(persona: PersonaPromptConfig | None, base_prompt: str) -> bool:
    """Whether the chat prompt holds the user-information message, the only
    place that shows the user's details and MEMORY.md. An agent that
    replaces the base system prompt, or an empty base prompt, leaves it out."""
    return bool(base_prompt) and not (persona and persona.replace_base_system_prompt)


def build_chat_prompt(
    *,
    tools: list[Tool],
    persona: PersonaPromptConfig | None,
    custom_prompt: str | None,
    base_prompt: str,
    files: ExtractedContextFiles,
    memory: UserMemoryContext | None,
    memory_reader: str | None,
    inject_memories: bool,
    reminders_enabled: bool,
    results: Sequence[ToolResultMessage],
    previous_results: Sequence[ToolResultMessage],
    is_last_step: bool,
    has_history_citations: bool = False,
    preferred_tool: ToolPreference | None = None,
    called_name: Callable[[str], str] = str,
    code_mode_run_name: str | None = None,
    renders_diagrams: bool = False,
    timezone: str = "UTC",
    library_without_sandbox: bool = False,
) -> ChatPrompt:
    """Select instructions and reminders before assembling conversation history.
    `called_name` gives the name that the model calls a tool by (in code
    mode, its program function), and `code_mode_run_name` names the code
    mode run tool when code mode applies. `library_without_sandbox`: see
    build_system_prompt. `renders_diagrams`: the turn's client renders
    Mermaid code blocks. The date is on the clock of `timezone`, the user's.
    `memory_reader` is the name of the memory read function that the
    prompt's memory section names, as the chat context snapshot recorded it
    (`memory_read_name`). The user details and memory are a system message
    for every model: Anthropic joins consecutive user messages into one turn,
    so as a user message they joined the user's first message, and Claude
    read that message as the end of the memory."""
    values = memory.user_info.placeholder_values if memory else {}

    def substitute(text: str | None) -> str | None:
        return substitute_user_placeholders(text, values) if text else None

    custom_prompt = substitute(custom_prompt)
    persona_system = substitute(persona.system_prompt if persona else None)
    persona_task = substitute(persona.task_prompt if persona else None)
    context_documents = bool(files.use_as_search_filter or files.file_texts)
    cite = (
        reminders_enabled
        and (
            has_history_citations
            or any(result_cites_documents(result) for result in results)
        )
    ) or context_documents
    datetime_aware = persona.datetime_aware if persona else True

    def render(
        text: str | None, append_datetime: bool = False, *, citations: bool = False
    ) -> str | None:
        if not text:
            return None
        rendered, _ = apply_prompt_placeholders(
            text,
            datetime_aware=datetime_aware,
            append_datetime_if_aware=append_datetime,
            should_cite_documents=citations,
            append_citation_if_missing=False,
            renders_diagrams=renders_diagrams,
            timezone=timezone,
        )
        return rendered

    custom = render(custom_prompt)
    user_info = None
    if prompt_has_user_info(persona, base_prompt):
        memory = (
            memory if inject_memories else memory.without_memories() if memory else None
        )
        system = build_system_prompt(
            base_system_prompt=base_prompt,
            datetime_aware=datetime_aware,
            tools=tools,
            include_user_info=False,
            called_name=called_name,
            code_mode_run_name=code_mode_run_name,
            renders_diagrams=renders_diagrams,
            timezone=timezone,
            library_without_sandbox=library_without_sandbox,
        )
        user_info = build_user_information_prompt(
            memory, memory_read_name=memory_reader
        ).strip()
    elif persona and persona.replace_base_system_prompt:
        system = render(persona_system, True)
    else:
        system = render(custom_prompt, True)
        custom = None
    open_url_tool = next(
        (tool for tool in callable_tools(tools) if isinstance(tool, OpenURLTool)),
        None,
    )
    reminder = build_chat_reminder(
        ChatReminderContext(
            open_url_reminder=None
            if open_url_tool is None
            else OPEN_URL_REMINDER.format(
                web_search=called_name(WebSearchTool.NAME),
                open_url=called_name(open_url_tool.name),
            ),
            out_of_cycles=is_last_step,
            persona_task_prompt=render(persona_task, citations=cite),
            has_context_documents=context_documents,
        ),
        results,
        previous_results,
        enabled=reminders_enabled,
        has_history_citations=has_history_citations,
    )
    if preferred_tool is not None:
        preferred_names = [
            name for tool in tools for name in tool.operation_names(preferred_tool)
        ]
        if not preferred_names:
            raise ValueError(f"Preferred {preferred_tool} is not available")
        preference = TOOL_PREFERENCE_REMINDER.format(
            operations=", ".join(preferred_names),
            guidance=TOOL_PREFERENCE_LAST_STEP_GUIDANCE
            if is_last_step
            else TOOL_PREFERENCE_GUIDANCE,
        )
        reminder = "\n\n".join(part for part in (reminder, preference) if part)
    return ChatPrompt(
        system_prompt=SystemMessage(content=system) if system else None,
        user_info_prompt=SystemMessage(content=user_info) if user_info else None,
        custom_prompt=UserMessage(content=custom) if custom else None,
        reminder=UserMessage(
            content=reminder, metadata=PromptMetadata(is_reminder=True)
        )
        if reminder
        else None,
    )


def get_default_base_system_prompt(db_session: Session) -> str:
    default_persona = get_default_behavior_persona(db_session)
    return (
        default_persona.system_prompt
        if default_persona and default_persona.system_prompt is not None
        else DEFAULT_SYSTEM_PROMPT
    )


@log_function_time()
def calculate_reserved_tokens(
    db_session: Session,
    persona_system_prompt: str,
    base_system_prompt: str,
    token_counter: Callable[[str], int],
    tool_family: ToolFamily,
    sandbox_tools: bool,
    browser_target: BrowserTarget | None,
    files: list[FileDescriptor] | None = None,
    user_memory_context: UserMemoryContext | None = None,
    library_coedit: bool = False,
) -> int:
    """
    Calculate reserved token count for system prompt and user files.

    This is used for token estimation purposes to reserve space for:
    - The system prompt (base + custom agent prompt + all guidance)
    - The descriptions of the built-in tools and, with `sandbox_tools`, the
      family's sandbox tools and, with `browser_target`, the browser tools,
      which carry their usage guidance
    - User files attached to the message

    Args:
        db_session: Database session
        persona_system_prompt: Custom agent system prompt (can be empty string)
        token_counter: Function that counts tokens in text
        tool_family: The tool family whose tool names the estimate uses
        sandbox_tools: Whether the turn gets the family's sandbox tools
        browser_target: The browser that the turn's browser tools drive, if any
        library_coedit: Without `sandbox_tools`, whether the turn gets the
            document tools
        files: List of file descriptors from the chat message (optional)
        user_memory_context: User memory context (optional)

    Returns:
        Total reserved token count
    """
    fake_system_prompt = build_system_prompt(
        base_system_prompt=base_system_prompt,
        datetime_aware=True,
        user_memory_context=user_memory_context,
        tools=None,
        should_cite_documents=True,
        all_guidance_family=tool_family,
        all_guidance_sandbox=sandbox_tools,
    )

    custom_agent_prompt = persona_system_prompt or ""

    # The built-in tools and the family's sandbox tools carry their usage
    # guidance in their descriptions, so the estimate counts the longest
    # description of each.
    sandbox = SANDBOX_TOOLS[tool_family]
    guided_tool_descriptions = (
        SearchTool.DESCRIPTION,
        WebSearchTool.DESCRIPTION_NO_SITE_FILTER,
        OpenURLTool.DESCRIPTION_NO_WEB_FETCH,
        PostgresTool.DESCRIPTION,
        ImageGenerationTool.DESCRIPTION,
        *(tool.DESCRIPTION for tool in MEMORY_TOOLS[tool_family]),
        *(tool.DESCRIPTION for tool in PAST_CHAT_TOOLS[tool_family]),
        WIDGET_GUIDE_DESCRIPTION,
        WIDGET_SHAPES[tool_family].show_description,
        *(
            tool.describe_in(sandbox.shell, DIRECT_CALL)
            for tool in (
                sandbox.turn_tools
                if sandbox_tools
                else DOCUMENT_TOOLS
                if library_coedit
                else ()
            )
        ),
        *(
            ()
            if browser_target is None
            else (
                tool.describe_for(browser_target)
                for tool in browser_tools_for(browser_target)
            )
        ),
    )
    reserved_token_count = token_counter(
        " ".join([custom_agent_prompt, fake_system_prompt, *guided_tool_descriptions])
    )

    file_token_count = 0
    if files:
        user_file_ids: list[UUID] = []
        for file in files:
            uid = file.get("user_file_id")
            if not uid:
                continue
            try:
                user_file_ids.append(UUID(uid))
            except (TypeError, ValueError, AttributeError):
                continue
        if user_file_ids:
            file_token_count = calculate_user_files_token_count(
                user_file_ids, db_session
            )

    reserved_token_count += file_token_count

    return reserved_token_count


def build_reminder_message(
    reminder_text: str | None,
    include_citation_reminder: bool,
    include_image_reminder: bool,
    is_last_cycle: bool,
) -> str | None:
    reminder = reminder_text.strip() if reminder_text else ""
    if is_last_cycle:
        reminder += "\n\n" + LAST_CYCLE_CITATION_REMINDER
    if include_citation_reminder:
        # Keep citation guidance here so the system prompt stays stable across steps.
        # reminder_text may already carry the guidance when the task prompt
        # authored a {{CITATION_GUIDANCE}} tag — don't emit it twice. The tag
        # only injects REQUIRE_CITATION_GUIDANCE, so COVERAGE is appended
        # unconditionally.
        if REQUIRE_CITATION_GUIDANCE.strip() not in reminder:
            reminder += "\n\n" + REQUIRE_CITATION_GUIDANCE
        reminder += "\n\n" + ANSWER_COVERAGE_GUIDANCE
        reminder += "\n\n" + ANSWER_COMPLETENESS_REMINDER
    if include_image_reminder:
        reminder += "\n\n" + IMAGE_GEN_REMINDER
    reminder = reminder.strip()
    return reminder or None


def build_language_section(language: SupportedLanguage | None) -> str:
    """The branch is decided here so the model never has to notice whether a
    language was given. English is the column default and counts as no choice."""
    if language is None or language is SupportedLanguage.EN:
        return QUERY_LANGUAGE_PROMPT
    return USER_LANGUAGE_PROMPT.format(
        language=SUPPORTED_LANGUAGE_ENGLISH_NAMES[language]
    )


def _build_shared_user_information_section(company_context: str | None) -> str:
    """Org-wide part of '# User Information': the framing for the per-user block
    and the company context. Identical for every user, so it lives in the system
    prompt and shares its cache entry."""
    section = USER_INFORMATION_HEADER + USER_INFORMATION_FRAMING
    if company_context:
        section += "\n" + TEAM_INFORMATION_PROMPT.format(
            team_information=company_context.strip()
        )
    return section


def build_user_information_prompt(
    user_memory_context: UserMemoryContext | None, *, memory_read_name: str | None
) -> str:
    """Per-user sub-sections, in order: Basic Info → Organization Profile →
    Language → Preferences → Memories. `memory_read_name` is the name the
    model calls the memory read function by; without one the model cannot
    read memory files, so the section lists none."""
    sections: list[str] = []

    if user_memory_context:
        ctx = user_memory_context
        has_basic_info = ctx.user_info.name or ctx.user_info.email or ctx.user_info.role

        if has_basic_info:
            role_line = (
                USER_ROLE_PROMPT.format(user_role=ctx.user_info.role).strip()
                if ctx.user_info.role
                else ""
            )
            if role_line:
                role_line = "\n" + role_line
            full_name = ctx.user_info.full_name
            full_name_line = (
                "\n" + USER_FULL_NAME_PROMPT.format(user_full_name=full_name).strip()
                if full_name and full_name != ctx.user_info.name
                else ""
            )
            sections.append(
                BASIC_INFORMATION_PROMPT.format(
                    user_name=ctx.user_info.name or "",
                    user_full_name=full_name_line,
                    user_email=ctx.user_info.email or "",
                    user_role=role_line,
                )
            )

        if ctx.user_info.organization_profile:
            formatted_profile = "\n".join(
                f"- {label}: {value}"
                for label, value in ctx.user_info.organization_profile.items()
            )
            sections.append(
                ORGANIZATION_PROFILE_PROMPT.format(
                    organization_profile=formatted_profile
                )
            )

    # Language sits before Preferences so an explicit preference wins over the hint.
    # Every prompt carries one line, so the model never infers whether a language was set.
    sections.append(
        build_language_section(
            user_memory_context.user_info.language if user_memory_context else None
        )
    )

    if user_memory_context:
        ctx = user_memory_context

        if ctx.user_preferences:
            sections.append(
                USER_PREFERENCES_PROMPT.format(user_preferences=ctx.user_preferences)
            )

        if ctx.memory_index is not None:
            sections.append(
                USER_MEMORY_PROMPT.format(
                    memory_index=ctx.memory_index or "(MEMORY.md is empty.)"
                )
            )
        if ctx.memory_files and memory_read_name is not None:
            sections.append(
                USER_MEMORY_FILES_PROMPT.format(
                    memory_read=memory_read_name,
                    memory_files=", ".join(ctx.memory_files),
                )
            )

    return "\n".join(sections)


def build_system_prompt(
    base_system_prompt: str,
    datetime_aware: bool = False,
    user_memory_context: UserMemoryContext | None = None,
    tools: Sequence[Tool] | None = None,
    should_cite_documents: bool = False,
    include_user_info: bool = True,
    all_guidance_family: ToolFamily | None = None,
    all_guidance_sandbox: bool = False,
    called_name: Callable[[str], str] = str,
    code_mode_run_name: str | None = None,
    renders_diagrams: bool = False,
    timezone: str = "UTC",
    library_without_sandbox: bool = False,
) -> str:
    """Should only be called with the default behavior system prompt.
    If the user has replaced the default behavior prompt with their custom agent prompt, do not call this function.

    `tools` are the offered tools. The tools section has the guidance that
    spans tools; each tool's own guidance is in its description. Tools that
    run inside their calls, such as code mode functions, count too, and the
    prompt names each tool as `called_name` gives it (in code mode, its
    program function); `code_mode_run_name` names the code mode run tool when
    code mode applies. With `all_guidance_family`, the prompt is a token
    estimate: it has every piece of that guidance, with tools named as that
    tool family names them, and with `all_guidance_sandbox` the family's
    environment section and sandbox tools' lines. `library_without_sandbox`:
    the Library is on and the turn has no sandbox tools, so the prompt says
    that no Library file can be saved; the estimate has that line without
    `all_guidance_sandbox`. `renders_diagrams`: the turn's client renders
    Mermaid code blocks (the estimate counts that guidance too).

    With include_user_info=False the per-user block is left out so the result is
    byte-identical across users of one time zone (the date is on the clock of
    `timezone`); emit it separately via build_user_information_prompt.
    The org-wide framing (and company context) for that block stays here.
    """
    system_prompt, should_append_citation_guidance = apply_prompt_placeholders(
        base_system_prompt,
        datetime_aware=datetime_aware,
        append_datetime_if_aware=True,
        should_cite_documents=should_cite_documents,
        include_all_guidance=all_guidance_family is not None,
        append_citation_if_missing=True,
        renders_diagrams=renders_diagrams,
        timezone=timezone,
    )

    system_prompt += _build_shared_user_information_section(get_company_context())
    if include_user_info:
        system_prompt += "\n" + build_user_information_prompt(
            user_memory_context,
            memory_read_name=MemoryReadTool.NAME
            if all_guidance_family is ToolFamily.CLAUDE
            else memory_read_name(tools or (), called_name),
        )

    # Append citation guidance after company context if placeholder was not present
    if should_append_citation_guidance:
        system_prompt += REQUIRE_CITATION_GUIDANCE
        system_prompt += ANSWER_COVERAGE_GUIDANCE

    # Guidance that spans tools; each tool's own guidance is in its
    # description. The search guidance covers every search tool, so it has no
    # heading and opens the tools section, followed by URL reading after a web
    # search, the sandbox tools' lines and the code mode section. The
    # environment section, the only text that names one chat, ends the prompt.
    leading: list[str] = []
    # The sandbox tools' names as the prompt calls them: the file tools, in
    # the tool order, and the command tool; and the chat's working directory.
    edit_names: list[str] = []
    shell_name: str | None = None
    write_name: str | None = None
    publish_name: str | None = None
    workdir: str | None = None
    if all_guidance_family is not None:
        code_mode_run_name = CODE_MODE_SHAPES[all_guidance_family].run_name
        leading = [
            TOOL_DESCRIPTION_SEARCH_GUIDANCE,
            OPEN_URL_AFTER_WEB_SEARCH_GUIDANCE.format(
                name=OPEN_URL_SHAPES[all_guidance_family].name
            ),
        ]
        if all_guidance_sandbox:
            sandbox = SANDBOX_TOOLS[all_guidance_family]
            edit_names = [
                f"`{TOOLS_NAMESPACE}.{tool.tool_name(sandbox.shell)}`"
                for tool in sandbox.tools
                if tool.rank is ToolRank.FILE_EDIT
            ]
            shell_name = f"`{TOOLS_NAMESPACE}.{sandbox.shell.name}`"
            publish_name = next(
                f"`{TOOLS_NAMESPACE}.{tool.tool_name(sandbox.shell)}`"
                for tool in sandbox.tools
                if issubclass(tool, (LibraryCreateLibraryFileTool, ArtifactTool))
            )
            workdir = session_workspace(UUID(int=0))
        # The estimate counts the document tools' section with or without
        # the sandbox tools.
        if app_configs.LIBRARY_ENABLED:
            write_name = f"`{LibraryWriteTool.NAME}`"
    elif tools:
        tools = callable_tools(tools)
        if any(isinstance(tool, (SearchTool, WebSearchTool)) for tool in tools):
            leading.append(TOOL_DESCRIPTION_SEARCH_GUIDANCE)
        open_url_tool = next((t for t in tools if isinstance(t, OpenURLTool)), None)
        if open_url_tool is not None and any(
            isinstance(tool, WebSearchTool) for tool in tools
        ):
            leading.append(
                OPEN_URL_AFTER_WEB_SEARCH_GUIDANCE.format(
                    name=called_name(open_url_tool.name)
                )
            )
        library_tools = [tool for tool in tools if isinstance(tool, SandboxTool)]
        write_name = next(
            (
                f"`{called_name(tool.name)}`"
                for tool in library_tools
                if isinstance(tool, LibraryWriteTool)
            ),
            None,
        )
        # The document tools of a turn with no VM are not sandbox tools here.
        sandbox_tools = sorted(
            (tool for tool in library_tools if tool.turn.vm), key=tool_order
        )
        edit_names = [
            f"`{called_name(tool.name)}`"
            for tool in sandbox_tools
            if tool.rank is ToolRank.FILE_EDIT
        ]
        shell_name = next(
            (
                f"`{called_name(tool.name)}`"
                for tool in sandbox_tools
                if isinstance(tool, ExecCommandTool)
            ),
            None,
        )
        publish_name = next(
            (
                f"`{called_name(tool.name)}`"
                for tool in library_tools
                if isinstance(tool, (LibraryCreateLibraryFileTool, ArtifactTool))
            ),
            None,
        )
        if sandbox_tools:
            workdir = sandbox_tools[0].turn.workdir
    if edit_names:
        leading.append(
            FILE_EDIT_GUIDANCE.format(edit_tools=" and ".join(edit_names))
            + (
                ""
                if shell_name is None
                else FILE_EDIT_SHELL_USE.format(shell=shell_name)
            )
            + "\n"
        )
    if shell_name is not None:
        leading.append(SHELL_SEPARATOR_GUIDANCE + "\n")
        leading.append(SHELL_FILE_WRITE_GUIDANCE + "\n")
        if publish_name is not None:
            leading.append(
                CODE_FILE_GUIDANCE.format(shell=shell_name, publish=publish_name)
                + (CODE_FILE_LIBRARY_GUIDANCE if app_configs.LIBRARY_ENABLED else "")
                + "\n"
            )
    if code_mode_run_name is not None:
        leading.append(CODE_MODE_GUIDANCE.format(name=code_mode_run_name))
        if shell_name is not None:
            leading.append(
                CODE_MODE_VM_GUIDANCE.format(shell=shell_name, name=code_mode_run_name)
            )
    if write_name is not None:
        leading.append(DOCUMENTS_GUIDANCE.format(write=write_name))
    if library_without_sandbox or (
        all_guidance_family is not None
        and not all_guidance_sandbox
        and app_configs.LIBRARY_ENABLED
    ):
        leading.append(
            LIBRARY_WITHOUT_TOOLS_GUIDANCE
            if write_name is None
            else LIBRARY_DOCUMENTS_ONLY_GUIDANCE
        )

    if leading:
        system_prompt += TOOL_SECTION_HEADER + "\n".join(leading)
    if workdir is not None:
        system_prompt = (
            f"{system_prompt.rstrip()}\n\n"
            f"{ENVIRONMENT_SECTION.format(workdir=workdir)}\n"
        )
    return system_prompt


# The contents of one step's search results after deduplication, by the
# tool call ID and content of each of those results.
SearchPassageCache = dict[tuple[tuple[str, str], ...], tuple[str, ...]]


def _deduplicated_contents(results: list[ToolResultMessage]) -> tuple[str, ...]:
    """The contents of one step's search results, with exact repeats of a
    passage replaced by a reference to its first occurrence."""
    seen: dict[tuple[str, str], str] = {}
    contents: list[str] = []
    for message in results:
        contents.append(message.content)
        if not isinstance(message.details, SearchDocsResponse):
            continue
        try:
            passages = SearchPassages.model_validate_json(message.content)
        except ValidationError:
            logger.debug(
                "Search result has no structured passages: %s", message.tool_call_id
            )
            continue
        changed = False
        for passage in passages.results:
            document_id = message.details.citation_mapping[passage.document]
            key = (document_id, passage.content)
            reference = seen.get(key)
            if reference is not None:
                if len(reference) < len(passage.content):
                    passage.content = reference
                    changed = True
                continue
            seen[key] = (
                f"Same passage as document {passage.document} in tool result "
                f"{message.tool_call_id}; use that result's content."
            )
        if changed:
            contents[-1] = passages.model_dump_json()
    return tuple(contents)


def _deduplicate_search_passages(
    messages: list[Message], cache: SearchPassageCache
) -> None:
    """Shorten exact repeats within a step in caller-owned prompt messages.
    `cache` keeps each step's contents, so that a later request does not
    parse the step's results again."""
    steps: list[list[ToolResultMessage]] = [[]]
    for message in messages:
        if isinstance(message, (AssistantMessage, UserMessage)):
            steps.append([])
        elif (
            isinstance(message, ToolResultMessage)
            and not message.is_error
            and isinstance(message.details, SearchDocsResponse)
            and message.details.citation_mapping
        ):
            steps[-1].append(message)
    for results in steps:
        if not results:
            continue
        key = tuple((message.tool_call_id, message.content) for message in results)
        contents = cache.get(key)
        if contents is None:
            contents = cache[key] = _deduplicated_contents(results)
        for message, content in zip(results, contents, strict=True):
            message.content = content


def build_step_context(
    history: Sequence[Message],
    *,
    reminder_message: Message | None,
    context_files: ExtractedContextFiles | None,
    token_counter: Callable[[str], int],
    request_context_message: Message | None = None,
    all_injected_file_metadata: dict[str, FileToolMetadata] | None = None,
    available_tool_names: set[str] | None = None,
) -> list[Message]:
    """The messages after the history that one step sends: request context,
    file notices and the reminder. They change between steps, so they stay
    outside the cacheable prefix."""
    context: list[Message] = []
    if request_context_message is not None:
        context.append(
            request_context_message.model_copy(
                update={
                    "cacheable": False,
                    "metadata": prompt_metadata(request_context_message).model_copy(
                        update={"should_cache": False}
                    ),
                }
            )
        )
    if context_files and context_files.file_metadata_for_tool:
        context.append(
            _create_file_tool_metadata_message(
                context_files.file_metadata_for_tool,
                token_counter,
                available_tool_names,
            )
        )
    present_files = {prompt_metadata(message).file_id for message in history}
    omitted_files = [
        metadata
        for file_id, metadata in (all_injected_file_metadata or {}).items()
        if file_id not in present_files
    ]
    if omitted_files:
        context.append(
            _create_file_tool_metadata_message(
                omitted_files, token_counter, available_tool_names
            )
        )
    if reminder_message is not None:
        context.append(reminder_message.model_copy())
    return context


def _without_thinking(message: AssistantMessage) -> AssistantMessage:
    return message.model_copy(
        update={
            "content": [
                part
                for part in message.content
                if not isinstance(part, ThinkingContent)
            ]
        }
    )


def _cacheable(message: Message) -> Message:
    return message.model_copy(
        update={
            "cacheable": True,
            "metadata": prompt_metadata(message).model_copy(
                update={"should_cache": True}
            ),
        }
    )


def prepare_prompt(
    messages: Sequence[Message],
    *,
    system_prompt: Message | None,
    custom_agent_prompt: Message | None,
    reminder_message: Message | None,
    context_files: ExtractedContextFiles | None,
    token_counter: Callable[[str], int],
    search_passage_cache: SearchPassageCache,
    user_info_prompt: Message | None = None,
    context: StepContext | None = None,
    session_files_message: Message | None = None,
    request_context_message: Message | None = None,
    agent_instructions: str | None = None,
    all_injected_file_metadata: dict[str, FileToolMetadata] | None = None,
    llm_config: LLMConfig | None = None,
    available_tool_names: set[str] | None = None,
    context_file_citations: Mapping[str, int] | None = None,
    step_replay: StepReplay | None = None,
) -> list[Message]:
    """Assemble prompt messages without changing the input messages. Pass the
    agent's `search_passage_cache` so that each step's search results are
    deduplicated once.

    `context` is the step's chat context (chat/context_snapshot.py): the
    skills catalog and the deferred namespaces of its base snapshot follow
    the user information, and a reminder tells of each later change."""
    replay = (
        step_replay
        if step_replay is not None and len(messages) == step_replay.history_length
        else None
    )
    kept_thinking = replay.thinking_ids if replay is not None else frozenset()
    # Each message is a shallow copy; nested payloads stay shared and read-only.
    history = [
        _without_thinking(message)
        if isinstance(message, AssistantMessage)
        and step_replay is not None
        and message.id not in kept_thinking
        and message.thinking_blocks
        else message.model_copy()
        for message in messages
    ]
    context_reminders = (
        change_reminders(messages, context, token_counter) if context else {}
    )
    _deduplicate_search_passages(history, search_passage_cache)
    for message in history:
        metadata = prompt_metadata(message).model_copy()
        message.metadata = metadata
        metadata.token_count = count_message_tokens(message, token_counter)
        metadata.should_cache = not metadata.is_reminder
    # Before each message: the change reminder of the step that was first
    # told of it, then that step's replayed context, as that step sent them.
    history = [
        *(
            replayed
            for index, message in enumerate(history)
            for replayed in (
                *([context_reminders[index]] if index in context_reminders else []),
                *(
                    _cacheable(step_message)
                    for step_message in (
                        replay.earlier_context.get(message.id, ())
                        if replay is not None
                        and isinstance(message, AssistantMessage)
                        and message.id
                        else ()
                    )
                ),
                message,
            )
        ),
        *(
            [context_reminders[len(history)]]
            if len(history) in context_reminders
            else []
        ),
    ]
    result: list[Message] = []
    if system_prompt is not None:
        result.append(system_prompt.model_copy())
    if user_info_prompt is not None:
        result.append(user_info_prompt.model_copy())
    if context is not None:
        # The base snapshot's skills catalog and deferred namespaces; the
        # user information holds its MEMORY.md.
        result.extend(
            SystemMessage(content=text)
            for text in (
                context.base.skills.text if context.base.skills else None,
                deferred_namespaces_text(context.base.namespaces, context.shape)
                if context.shape is not None
                else None,
            )
            if text
        )
    if custom_agent_prompt is not None:
        result.append(custom_agent_prompt.model_copy())
    if agent_instructions is not None:
        # Keep shared instructions ahead of the fixed agent-role block for prefix caching.
        result.append(SystemMessage(content=agent_instructions))
    if session_files_message is not None:
        # After the instructions, so a new file leaves their cache prefix intact.
        result.append(session_files_message.model_copy())
    if context_files and (context_files.file_texts or context_files.image_files):
        result.append(
            _create_context_files_message(context_files, context_file_citations)
        )
    for message in result:
        message.metadata = prompt_metadata(message).model_copy(
            update={"should_cache": True}
        )
    result.extend(history)
    result.extend(
        replay.context
        if replay is not None
        else build_step_context(
            messages,
            reminder_message=reminder_message,
            context_files=context_files,
            token_counter=token_counter,
            request_context_message=request_context_message,
            all_injected_file_metadata=all_injected_file_metadata,
            available_tool_names=available_tool_names,
        )
    )
    return (
        prepare_model_messages(result, llm_config, token_counter=token_counter)
        if llm_config
        else result
    )


def _create_file_tool_metadata_message(
    file_metadata: list[FileToolMetadata],
    token_counter: Callable[[str], int],
    available_tool_names: set[str] | None = None,
) -> Message:
    """Build a lightweight metadata-only message listing files not held in context.

    Name only a tool this step actually received. FileReaderTool is attached
    only when the vector DB is disabled, and internal search can be absent even
    when it is enabled (persona, the tool options, or a disabled search
    usage setting). Naming a tool the model was never given makes it invent
    workarounds — it searches the web for the document or guesses the contents.

    Preference order is read_file, then internal search, then the sandbox
    shell. read_file pages through a file directly; search retrieves from the
    indexed copy; a sandbox chat has the files in its VM. Other files go
    under the no-reader header.

    An unreported tool set names no tool. Steps that offer none are common (a
    deep-research final report runs with no tools), and under-promising is the
    safe direction to fail in.
    """
    offered: set[str] = available_tool_names or set()
    if FILE_READER_TOOL_NAME in offered:
        lines: list[str] = [
            "You have access to the following files. Use the read_file tool to "
            "read sections of any file. You MUST pass the file_id UUID (not the "
            "filename) to read_file:"
        ]
        # The UUID is only meaningful to read_file, so it is listed only here.
        lines.extend(
            f'- file_id="{meta.file_id}" filename="{meta.filename}" (~{meta.approx_char_count:,} chars)'
            for meta in file_metadata
        )
        return _finalize_file_metadata_message(lines, token_counter)

    def _entries(metas: list[FileToolMetadata]) -> list[str]:
        return [
            f'- filename="{meta.filename}" (~{meta.approx_char_count:,} chars)'
            for meta in metas
        ]

    lines = []
    remaining = file_metadata
    if SearchTool.NAME in offered:
        # Only indexed files can be found by search; the rest fall through.
        searchable = [meta for meta in file_metadata if meta.indexed]
        remaining = [meta for meta in file_metadata if not meta.indexed]
        if searchable:
            lines.append(
                "These files are attached but too large to include in full. Their "
                "contents are indexed — use internal search to find the relevant "
                "passages. Do not guess them or search the web for them:"
            )
            lines.extend(_entries(searchable))

    if remaining and offered & SHELL_TOOL_NAMES:
        lines.append(
            "These files are attached but too large to include in full. They "
            f"are in the sandbox under {CHAT_FILES_DIR}/ (the file name has a "
            "short prefix); find them there and read them with shell commands. "
            "Do not guess their contents or search the web for them:"
        )
        lines.extend(_entries(remaining))
        remaining = []
    unreadable = remaining
    if unreadable:
        lines.append(
            "These files are attached but too large to include in full, and no "
            "tool here can read them. Do not guess their contents or search the "
            "web for them — say they are too large to read in this conversation:"
        )
        lines.extend(_entries(unreadable))
    return _finalize_file_metadata_message(lines, token_counter)


def _finalize_file_metadata_message(
    lines: list[str],
    token_counter: Callable[[str], int],
) -> Message:
    message_content = "\n".join(lines)
    return UserMessage(
        content=message_content,
        metadata=PromptMetadata(token_count=token_counter(message_content)),
    )


def _create_context_files_message(
    context_files: ExtractedContextFiles,
    citation_numbers: Mapping[str, int] | None = None,
) -> Message:
    """Build a user message with numbered document text and titles."""
    documents: list[ContextDocument] = []
    for idx, file_text in enumerate(context_files.file_texts, start=1):
        metadata = (
            context_files.file_metadata[idx - 1]
            if idx - 1 < len(context_files.file_metadata)
            else None
        )
        documents.append(
            ContextDocument(
                document=citation_numbers[metadata.file_id]
                if citation_numbers is not None and metadata is not None
                else idx,
                title=metadata.filename or None if metadata is not None else None,
                contents=file_text,
            )
        )

    documents_json = json.dumps(
        ContextDocuments(documents=documents).model_dump(exclude_none=True), indent=2
    )
    message_content = (
        f"Here are some documents provided for context, they may not all be relevant:\n{documents_json}"
        if documents
        else "Here are images provided for context."
    )

    return UserMessage(
        content=message_content,
        metadata=PromptMetadata(
            token_count=context_files.total_token_count,
            image_files=context_files.image_files or None,
            image_token_count=sum(
                image.token_count for image in context_files.image_files
            ),
        ),
    )
