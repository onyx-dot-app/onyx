import time
from collections.abc import Callable, Mapping
from functools import partial

from pydantic import JsonValue

from onyx.agents.models import (
    AgentState,
    CompactionCheckpoint,
    PreparedStep,
    StepInput,
    StepResult,
    ToolCallContext,
)
from onyx.agents.runtime import Agent, RestorableFeature
from onyx.chat.citation_processor import DynamicCitationProcessor
from onyx.chat.citation_utils import (
    build_context_file_citation_mapping,
    message_citation_sources,
)
from onyx.chat.errors import build_empty_llm_response_error
from onyx.chat.files import build_python_chat_files_from_search_docs
from onyx.chat.models import (
    ChatFeatureState,
    ChatMessageMetadata,
    CitationMode,
    PersonaPromptConfig,
    PromptMetadata,
    StagedChatFiles,
    StepReplay,
)
from onyx.chat.prompt_utils import (
    build_chat_prompt,
    build_step_context,
    prepare_prompt,
)
from onyx.chat.tool_results import staged_result_details, tool_result_sources
from onyx.configs.chat_configs import MAX_LLM_CYCLES
from onyx.context.models import UserMemoryContext
from onyx.file_store.models import ExtractedContextFiles, FileToolMetadata
from onyx.llm.interfaces import LLM, GenerationContext, LLMUserIdentity
from onyx.llm.model_capabilities import (
    anthropic_identity_binds_thinking_to_conversation,
    model_identity_names,
)
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    Message,
    NamedToolChoice,
    ReasoningEffort,
    ToolChoiceOptions,
    ToolResult,
    ToolResultMessage,
    UserMessage,
)
from onyx.prompts.chat_prompts import ADDITIONAL_CONTEXT_PROMPT
from onyx.tools.constants import PYTHON_TOOL_NAME
from onyx.tools.file_snapshot import SavedChatFile, SavedContextFiles
from onyx.tools.interface import Tool
from onyx.tools.models import ChatFile, ToolContext
from onyx.tools.tool_implementations.search.models import SearchContext
from onyx.tools.tool_implementations.search.search_tool import (
    SearchTool,
    update_search_context,
)
from onyx.tools.tool_implementations.web_search.utils import extract_url_snippet_map
from onyx.tracing.flows import LLMFlow


def _step_index(message_id: str) -> int | None:
    _, _, index = message_id.rpartition(":")
    return int(index) if index.isdigit() else None


class ChatAgent(Agent, RestorableFeature):
    """Chat step preparation and result handling for the shared runtime."""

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
        token_counter: Callable[[str], int],
        preferred_tool_id: int | None = None,
        user_identity: LLMUserIdentity | None = None,
        chat_files: list[ChatFile] | None = None,
        reasoning_effort: ReasoningEffort = ReasoningEffort.AUTO,
        include_citations: bool = True,
        all_injected_file_metadata: dict[str, FileToolMetadata] | None = None,
        inject_memories_in_prompt: bool = True,
        reminders_enabled: bool = True,
        checkpoint: CompactionCheckpoint | None = None,
        previous_run_id: str | None = None,
        agent_id: str | None = None,
        additional_context: str | None = None,
    ) -> None:
        self.max_steps = MAX_LLM_CYCLES
        self.custom_agent_prompt = custom_agent_prompt
        self.additional_context = additional_context
        self.context_files = context_files.model_copy(deep=True)
        self.token_counter = token_counter
        self.file_metadata = all_injected_file_metadata
        self.application_tools = list(tools)
        self.stages_files = any(tool.name == PYTHON_TOOL_NAME for tool in tools)
        self.include_citations = include_citations
        self.reasoning_effort = reasoning_effort
        self.memory = user_memory_context
        self.inject_memories = inject_memories_in_prompt
        self.search_context = SearchContext()
        self.started = time.monotonic()
        self.preferred_tool_id = preferred_tool_id
        self.chat_files = list(chat_files or [])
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
        self.gathered_documents = list(self.initial_citations.values())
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
            )
        )
        self._step_contexts: dict[int, list[Message]] = {}

        super().__init__(
            llm,
            tools=[tool.bind(self._tool_context) for tool in self.application_tools],
            agent_id=agent_id,
            previous_run_id=previous_run_id,
            state=AgentState(
                messages=messages,
                checkpoint=checkpoint,
            ),
            restoration=self,
            prepare_step=self._prepare_step,
            after_step=self._after_step,
            generation_context=GenerationContext(
                flow=LLMFlow.CHAT_RESPONSE, user_identity=user_identity
            ),
            after_tool_call=self._finalize_tool,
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
            preferred_tool_id=self.preferred_tool_id,
            base_prompt=self.base_system_prompt,
            custom_prompt=self.custom_agent_prompt,
            request_context=self.additional_context,
            reminders_enabled=self.reminders_enabled,
            elapsed_seconds=max(0.0, time.monotonic() - self.started),
            citation_sources=self.citation_processor.citation_to_doc,
            citation_mapping=self.citation_mapping,
            gathered_documents=self.gathered_documents,
            chat_files=[SavedChatFile.capture(file) for file in self.chat_files],
            has_called_search_tool=self.has_called_search_tool,
            search_context=self.search_context,
        )

    def restore_state(self, state: Mapping[str, JsonValue]) -> None:
        saved = ChatFeatureState.model_validate(state)
        if (
            saved.persona != self.persona
            or saved.context_files != SavedContextFiles.capture(self.context_files)
            or saved.file_metadata != self.file_metadata
            or saved.memory != self.memory
            or saved.reasoning_effort != self.reasoning_effort
            or saved.include_citations != self.include_citations
            or saved.inject_memories != self.inject_memories
            or saved.preferred_tool_id != self.preferred_tool_id
            or saved.base_prompt != self.base_system_prompt
            or saved.custom_prompt != self.custom_agent_prompt
            or saved.request_context != self.additional_context
            or saved.reminders_enabled != self.reminders_enabled
        ):
            raise ValueError("Chat restoration configuration does not match")
        self.search_context = saved.search_context
        self.started = time.monotonic() - saved.elapsed_seconds
        self.citation_processor.citation_to_doc = saved.citation_sources
        self.citation_mapping = saved.citation_mapping
        self.gathered_documents = saved.gathered_documents
        self.chat_files = [file.restore() for file in saved.chat_files]
        self.has_called_search_tool = saved.has_called_search_tool

    def _update_tool_context(self, responses: list[ToolResultMessage]) -> None:
        """Apply accepted tool results to the next request's context policy."""
        for response in responses:
            data = response.details
            if response.tool_name == SearchTool.NAME:
                self.has_called_search_tool = True
            sources = tool_result_sources(data)
            if sources is not None:
                self.gathered_documents.extend(sources.documents)
            if isinstance(data, StagedChatFiles):
                existing = {file.filename for file in self.chat_files}
                self.chat_files.extend(
                    file for file in data.staged_files if file.filename not in existing
                )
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
            url_snippet_map=extract_url_snippet_map(self.gathered_documents),
            inject_memories_in_prompt=self.inject_memories,
        )

    def _prepare_step(self, state: StepInput) -> PreparedStep:
        previous = state.previous
        if previous is None:
            self.search_context = SearchContext()
            self.started = time.monotonic()
            self.gathered_documents = list(self.initial_citations.values())
            assistant = None
            for message in state.history:
                if isinstance(message, AssistantMessage):
                    assistant = message
                elif isinstance(message, ToolResultMessage) and assistant is not None:
                    self._update_tool_context([message])
            # Query expansion applies to the current turn only.
            self.has_called_search_tool = False
            self._step_contexts = {}
        results = [
            message
            for message in state.messages
            if isinstance(message, ToolResultMessage)
        ]
        allowed_tool_names: frozenset[str] | None = None
        tool_choice = ToolChoiceOptions.AUTO
        available_tool_names = {tool.name for tool in self.application_tools}
        if state.step.is_last:
            tool_choice = ToolChoiceOptions.NONE
            allowed_tool_names = frozenset()
            available_tool_names = set()
        prompt = build_chat_prompt(
            tools=self.application_tools,
            persona=self.persona,
            custom_prompt=self.custom_agent_prompt,
            base_prompt=self.base_system_prompt,
            files=self.context_files,
            memory=self.memory,
            inject_memories=self.inject_memories,
            reminders_enabled=self.reminders_enabled,
            results=results,
            previous_results=previous.tool_results if previous else [],
            is_last_step=state.step.is_last,
            has_history_citations=bool(self.citation_processor.citation_to_doc),
            preferred_tool_id=self.preferred_tool_id,
        )
        request_context_message = (
            UserMessage(
                content=ADDITIONAL_CONTEXT_PROMPT.format(
                    additional_context=self.additional_context
                ),
                metadata=PromptMetadata(is_reminder=True),
            )
            if self.additional_context
            else None
        )
        all_injected_file_metadata = (
            dict(self.file_metadata) if self.file_metadata else None
        )
        step_replay: StepReplay | None = None
        if self.replays_step_context:
            history = [*state.history, *state.input_messages, *state.messages]
            context = build_step_context(
                history,
                reminder_message=prompt.reminder,
                context_files=self.context_files,
                token_counter=self.token_counter,
                request_context_message=request_context_message,
                all_injected_file_metadata=all_injected_file_metadata,
                available_tool_names=available_tool_names,
            )
            self._step_contexts[state.step.index] = context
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
                context=context,
                earlier_context=earlier_context,
                thinking_ids=frozenset(run_steps)
                if len(earlier_context) == len(run_steps)
                else frozenset(),
            )
        return PreparedStep(
            allowed_tool_names=allowed_tool_names,
            options=GenerationOptions(
                tool_choice=tool_choice, reasoning_effort=self.reasoning_effort
            ),
            output_metadata=ChatMessageMetadata(
                sources=dict(self.citation_processor.citation_to_doc),
                documents=list(self.gathered_documents),
                include_citations=self.include_citations,
                elapsed_seconds=time.monotonic() - self.started,
            ),
            assemble_messages=partial(
                prepare_prompt,
                system_prompt=prompt.system_prompt,
                user_info_prompt=prompt.user_info_prompt,
                custom_agent_prompt=prompt.custom_prompt,
                reminder_message=prompt.reminder,
                request_context_message=request_context_message,
                context_files=self.context_files,
                context_file_citations={
                    doc.document_id: number
                    for number, doc in self.initial_citations.items()
                },
                token_counter=self.token_counter,
                all_injected_file_metadata=all_injected_file_metadata,
                llm_config=self.llm.config,
                available_tool_names=available_tool_names,
                step_replay=step_replay,
            ),
        )

    def _after_step(self, result: StepResult) -> bool:
        self.search_context = update_search_context(
            self.search_context, result.tool_results
        )
        self._update_tool_context(result.tool_results)
        if not result.message.tool_calls or result.step.is_last:
            self._validate_answer(result)
        return bool(result.message.tool_calls) and not (
            result.tool_results and all(item.terminate for item in result.tool_results)
        )

    def _finalize_tool(
        self, _context: ToolCallContext, result: ToolResult
    ) -> ToolResult:
        if not self.stages_files:
            return result
        known = {file.file_id for file in self.chat_files if file.file_id is not None}
        result.details = staged_result_details(
            result.details, known, build_python_chat_files_from_search_docs
        )
        return result

    def _validate_answer(self, result: StepResult) -> None:
        if not result.message.text and not result.message.tool_calls:
            raise build_empty_llm_response_error(
                llm=self.llm,
                message=result.message,
                tool_choice=(
                    ToolChoiceOptions.REQUIRED
                    if isinstance(result.options.tool_choice, NamedToolChoice)
                    else result.options.tool_choice
                ),
            )
        if not result.message.text:
            raise RuntimeError(
                "The model did not return a final answer after tool execution."
            )
        return None
