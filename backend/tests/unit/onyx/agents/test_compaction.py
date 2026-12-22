"""Context pressure preserves the task, tool effects, and recorded history."""

import threading
from collections.abc import Callable, Generator, Sequence
from datetime import datetime, timezone
from functools import partial
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
import tiktoken
from pydantic import JsonValue

from onyx.agents.compaction import (
    IMAGE_TOKEN_ESTIMATE,
    MESSAGE_OVERHEAD_TOKENS,
    SUMMARY_TIMEOUT_SECONDS,
    CheckpointMismatchError,
    ContextLimitError,
    cached_summary_source_tokens,
    checkpoint_covers_any,
    compact_history,
    compacted_size,
    context_budget,
    count_tokens,
    history_boundaries,
    message_tokens,
    request_tokens,
    working_messages,
)
from onyx.agents.events import AgentEvent, AgentEventType
from onyx.agents.models import (
    AgentState,
    CompactionCheckpoint,
    CompactionMetadata,
    ContextBudget,
    ExecutionStatus,
    InputMessageMetadata,
    InputSource,
    PreparedStep,
    RunHooks,
    RunState,
    RunStatus,
    StepInput,
    ToolResultAmendment,
)
from onyx.agents.runtime import (
    Agent,
    Run,
    RunFailed,
    _compact_context,
    _truncate_context,
)
from onyx.agents.tools import (
    AgentTool,
    HumanToolAnswer,
    InputDecision,
    InputMode,
    PendingToolInput,
    ToolInvocation,
)
from onyx.chat.chat_utils import convert_chat_history
from onyx.chat.files import build_file_context
from onyx.chat.mention_models import PickedSkillMessage, RecordedSkillMention
from onyx.chat.models import (
    ChatHistoryMessage,
    CheckpointBinding,
    mention_messages,
)
from onyx.chat.prompt_formatting import prompt_metadata
from onyx.chat.prompt_utils import prepare_prompt
from onyx.configs.constants import MessageType
from onyx.configs.model_configs import GEN_AI_INPUT_TOKEN_SAFETY_MARGIN
from onyx.file_store.models import ChatFileType, ChatLoadedFile
from onyx.llm.cancellation import AgentCancelled, CancellationSignal
from onyx.llm.exceptions import LLMContextLimitError, LLMTimeoutError
from onyx.llm.factory import get_llm_token_counter
from onyx.llm.interfaces import LLM, GenerationContext, LLMConfig, LLMUserIdentity
from onyx.llm.local import message_events
from onyx.llm.models import (
    AssistantMessage,
    GenerationErrorEvent,
    GenerationEvent,
    GenerationOptions,
    GenerationRequest,
    ImageContentPart,
    Message,
    NamedToolChoice,
    ReasoningEffort,
    SentRequest,
    SystemMessage,
    TextContent,
    ThinkingBlock,
    ThinkingContent,
    ThinkingDeltaEvent,
    ToolCall,
    ToolChoice,
    ToolChoiceOptions,
    ToolDefinition,
    ToolResult,
    ToolResultMessage,
    Usage,
    UserMessage,
)
from onyx.llm.token_budget import TokenBudget, resolve_token_budget
from onyx.prompts.compression_prompts import AGENT_COMPACTION_PROMPT
from onyx.tracing.flows import LLMFlow
from onyx.tracing.framework.traces import TraceContentMode
from tests.unit.onyx.agents.checkpoint_storage import CheckpointStorage, SavedCheckpoint
from tests.unit.onyx.agents.fakes import FakeModelClient

TASK = "Compare the evidence and preserve citations."


class ContextModel(LLM):
    def __init__(
        self,
        *,
        tool_rounds: int = 0,
        reject_first: bool = False,
        max_input_tokens: int = 1200,
        model_provider: str = "openai",
        model_name: str = "test",
        summary_replies: Sequence[AssistantMessage | Exception] = (),
        long_context: bool = False,
    ) -> None:
        self.long_context = long_context
        self.model_provider = model_provider
        self.model_name = model_name
        self.tool_rounds = tool_rounds
        self.reject_first = reject_first
        self.max_input_tokens = max_input_tokens
        # Replies to the first summary requests; later ones get a default summary.
        self.summary_replies = list(summary_replies)
        self.generations: list[GenerationRequest] = []
        self.summaries: list[GenerationRequest] = []
        self.contexts: list[GenerationContext] = []
        self.threads: list[threading.Thread] = []

    @property
    def config(self) -> LLMConfig:
        return LLMConfig(
            model_provider=self.model_provider,
            model_name=self.model_name,
            max_input_tokens=self.max_input_tokens,
            temperature=0,
            long_context=self.long_context,
        )

    def redact_error(self, text: str) -> str:
        return text

    def invoke(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> AssistantMessage:
        self.threads.append(threading.current_thread())
        if context:
            self.contexts.append(context.model_copy())
        if context and context.cancellation:
            context.cancellation.check()
        if context and context.flow == LLMFlow.CHAT_HISTORY_SUMMARIZATION:
            self.summaries.append(request.model_copy(deep=True))
            assert request_tokens(request) <= context_budget(self).input_limit
            if self.summary_replies:
                reply = self.summary_replies.pop(0)
                if isinstance(reply, Exception):
                    raise reply
                return reply
            return AssistantMessage(
                content=[
                    TextContent(
                        text=f"Summary revision {len(self.summaries)}: Evidence from completed searches supports [1]. Continue comparing sources."
                    )
                ]
            )
        self.generations.append(request.model_copy(deep=True))
        if self.reject_first and len(self.generations) == 1:
            raise LLMContextLimitError("Too much context")
        index = len(self.generations)
        if index <= self.tool_rounds:
            return AssistantMessage(
                content=[ToolCall(id=f"call-{index}", name="lookup", arguments={})]
            )
        return AssistantMessage(
            content=[TextContent(text="Evidence supports the conclusion [1].")]
        )

    def stream(
        self, request: GenerationRequest, context: GenerationContext | None = None
    ) -> Generator[GenerationEvent, None, None]:
        try:
            message = self.invoke(request, context)
        except LLMContextLimitError:
            yield GenerationErrorEvent(error_message="Too much context")
            raise
        yield from message_events(message)


def test_rebuilt_prompts_reuse_counts_and_recount_changed_content() -> None:
    evidence = "Retrieved evidence from search. " * 20
    revised_evidence = evidence + "New information. " * 10
    system = "Use the evidence to answer." * 40
    tokenizer = tiktoken.get_encoding("cl100k_base")
    sdk_encoder = Mock(wraps=tokenizer)
    provider_inputs: list[str] = []

    def encode(text: str) -> list[int]:
        provider_inputs.append(text)
        return tokenizer.encode(text)

    with (
        patch("onyx.agents.compaction._encoder", return_value=sdk_encoder),
        patch(
            "onyx.llm.factory.get_llm_tokenizer_encode_func",
            return_value=encode,
        ),
    ):
        # Each run and model counter must own its cache independently.
        for _ in range(2):
            model = ContextModel(tool_rounds=2)
            token_counter = get_llm_token_counter(model)

            tool = AgentTool(
                definition=ToolDefinition(
                    name="lookup", description="Search", parameters={}
                ),
                execute=lambda _: ToolResult(content=evidence),
            )

            def prepare(
                state: StepInput,
                token_counter: Callable[[str], int] = token_counter,
                llm_config: LLMConfig = model.config,
            ) -> PreparedStep:
                def assemble(messages: Sequence[Message]) -> list[Message]:
                    updated_messages = [
                        message.model_copy(update={"content": revised_evidence})
                        if isinstance(message, ToolResultMessage)
                        and state.step.index == 2
                        else message
                        for message in messages
                    ]
                    return prepare_prompt(
                        updated_messages,
                        system_prompt=SystemMessage(content=system),
                        custom_agent_prompt=None,
                        reminder_message=None,
                        context_files=None,
                        token_counter=token_counter,
                        llm_config=llm_config,
                        search_passage_cache={},
                    )

                return PreparedStep(
                    assemble_messages=assemble,
                )

            agent = Agent(
                model,
                generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                state=AgentState(messages=[UserMessage(content=TASK)]),
                tools=[tool],
                feature=RunHooks(prepare_step=prepare),
            )
            run = agent.start(background=False, max_steps=3)
            assert run.result().output.text == "Evidence supports the conclusion [1]."
            assert run.wait_for_idle(timeout=5)
            assert len(model.generations) == 3
            assert not model.summaries
            # The run keeps the counts of its last request's texts only.
            assert revised_evidence in run.token_counts
            assert evidence not in run.token_counts
            assert [
                message.content
                for message in model.generations[-1].messages
                if isinstance(message, ToolResultMessage)
            ] == [revised_evidence, revised_evidence]
            assert [
                message.content
                for message in agent.state.messages
                if isinstance(message, ToolResultMessage)
            ] == [evidence, evidence]

    sdk_inputs = [call.args[0] for call in sdk_encoder.encode.call_args_list]
    for text in (TASK, system, evidence, revised_evidence):
        assert sdk_inputs.count(text) == 2
        assert provider_inputs.count(text) == 2
    for request in model.generations:
        assert sdk_inputs.count(request.tools[0].model_dump_json()) == 2


@pytest.mark.parametrize("text", ["small request", "短い質問🙂"])
def test_small_requests_skip_encoding_with_full_output_allowance(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    output = TokenBudget(max_output_tokens=200, context_tokens=1200, safety_tokens=64)
    monkeypatch.setattr("onyx.agents.runtime.resolve_token_budget", lambda _: output)
    run = Run(
        RunState(run_id="run", agent_id="agent", status=RunStatus.RUNNING),
        CancellationSignal(),
    )
    with patch(
        "onyx.agents.compaction._encoder", side_effect=AssertionError("encoded")
    ):
        request = _compact_context(
            run,
            ContextModel(),
            [UserMessage(content=text)],
            PreparedStep(),
            GenerationContext(),
        )
    assert request.options.max_tokens == 200
    assert request.messages[0].text == text


def test_long_requests_reuse_counts_and_release_removed_history() -> None:
    class LargeContextModel(ContextModel):
        @property
        def config(self) -> LLMConfig:
            return super().config.model_copy(update={"max_input_tokens": 64000})

    source: list[Message] = [UserMessage(content="Compare these sources.")]
    for index in range(350):
        source.extend(
            [
                AssistantMessage(
                    content=[
                        TextContent(text=f"Checking source {index}."),
                        ToolCall(
                            id=f"call-{index}",
                            name="search",
                            arguments={"query": f"source {index}"},
                        ),
                    ]
                ),
                ToolResultMessage(
                    tool_call_id=f"call-{index}",
                    tool_name="search",
                    content=f"Source {index} contains useful evidence.",
                ),
            ]
        )
    source.append(UserMessage(content=TASK))
    run = Run(
        RunState(run_id="run", agent_id="agent", status=RunStatus.RUNNING),
        CancellationSignal(),
    )
    model = LargeContextModel()
    encoder = Mock(wraps=tiktoken.get_encoding("cl100k_base"))
    with patch("onyx.agents.compaction._encoder", return_value=encoder):
        for _ in range(2):
            request = _compact_context(
                run,
                model,
                [message.model_copy(deep=True) for message in source],
                PreparedStep(),
                GenerationContext(),
            )
            assert len(request.messages) == len(source)
            assert len(run._token_counts) > 1024
            assert encoder.encode.call_count == len(run._token_counts)

        encoded = encoder.encode.call_count
        _compact_context(run, model, source[-3:], PreparedStep(), GenerationContext())
        assert encoder.encode.call_count == encoded
        last_message = source[-3]
        assert isinstance(last_message, AssistantMessage)
        assert set(run._token_counts) == {
            "",
            last_message.text,
            last_message.tool_calls[0].model_dump_json(),
            source[-2].text,
            TASK,
        }


def test_compaction_replaces_attachment_body_with_file_reference() -> None:
    model = ContextModel()
    body = "Attachment-only detail. " * 2000
    file = build_file_context(
        tool_file_id="attachment-id",
        filename="report.txt",
        file_type=ChatFileType.PLAIN_TEXT,
        content_text=body,
    )
    findings = "The report supports option A; the user chose option B."

    def assemble(messages: Sequence[Message]) -> list[Message]:
        return prepare_prompt(
            messages,
            system_prompt=None,
            custom_agent_prompt=None,
            reminder_message=None,
            context_files=None,
            token_counter=len,
            all_injected_file_metadata={"attachment-id": file.tool_metadata},
            available_tool_names=set(),
            search_passage_cache={},
        )

    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(
            messages=[
                file.message,
                UserMessage(content="Compare the options in the attachment."),
                AssistantMessage(content=[TextContent(text=findings)]),
            ]
        ),
        feature=RunHooks(
            prepare_step=lambda _: PreparedStep(assemble_messages=assemble)
        ),
    )
    run = agent.start(messages=[UserMessage(content="Continue. " * 160)], max_steps=1)
    run.result()
    assert run.wait_for_idle(2)

    assert len(model.summaries) == 1
    summary_input = model.summaries[0].messages[0].text
    assert "report.txt" in summary_input
    assert "attachment-id" in summary_input
    assert findings in summary_input
    assert "Attachment-only detail" not in summary_input
    generation_input = "\n".join(m.text for m in model.generations[0].messages)
    assert "report.txt" in generation_input
    assert "no tool here can read them" in generation_input
    assert "Attachment-only detail" not in generation_input
    assert body in file.message.text
    assert body in agent.state.messages[0].text


@pytest.mark.parametrize("long_question", [False, True])
def test_summary_cutoff_survives_next_user_turn(long_question: bool) -> None:
    model = ContextModel()
    old_answer = ChatHistoryMessage(
        skill_messages=[],
        id=1,
        message_type=MessageType.ASSISTANT,
        message="Old findings. " * 600,
        token_count=1800,
        files=[],
        is_clarification=False,
        response_messages=[
            AssistantMessage(
                id="old-answer", content=[TextContent(text="Old findings. " * 600)]
            )
        ],
    )
    question = ChatHistoryMessage(
        skill_messages=[],
        id=2,
        message_type=MessageType.USER,
        message="Current question. " * (160 if long_question else 1),
        token_count=0,
        files=[],
        is_clarification=False,
        response_messages=[],
    )
    source = convert_chat_history(
        [old_answer, question],
        files=[],
        vm_paths={},
    ).messages
    checkpoint = compact_history(model, source, None, GenerationContext())
    assert checkpoint.covered_through_message_id == "old-answer"

    next_question = question.model_copy(update={"id": 3, "message": "Next question"})
    reloaded = convert_chat_history(
        [old_answer, question, next_question],
        files=[],
        vm_paths={},
    ).messages
    restored_checkpoint = CompactionCheckpoint.model_validate_json(
        checkpoint.model_dump_json()
    )
    remaining = working_messages(reloaded, restored_checkpoint)
    assert remaining[0].text == f"Conversation summary:\n{checkpoint.summary}"
    assert remaining[-1].text == "Next question"
    assert [message.id for message in remaining[1:]] == ["chat:2", "chat:3"]


def test_compaction_rejects_missing_cutoff_identity_before_model_work() -> None:
    model = ContextModel()
    history: list[Message] = [
        AssistantMessage(content=[TextContent(text="Old evidence. " * 600)]),
        UserMessage(id="question", content="Continue"),
    ]

    with pytest.raises(ContextLimitError, match="source message has no identity"):
        compact_history(model, history, None, GenerationContext())

    assert model.summaries == []
    assert model.generations == []


def test_compaction_uses_configured_input_safety_margin() -> None:
    model = ContextModel()
    with (
        patch("onyx.agents.compaction.GEN_AI_INPUT_TOKEN_SAFETY_MARGIN", 0.25),
        patch("onyx.llm.token_budget.GEN_AI_INPUT_TOKEN_SAFETY_MARGIN", 0.25),
    ):
        budget = context_budget(model)
        output_budget = resolve_token_budget(model)
    assert budget.input_limit == 900
    assert (
        model.config.max_input_tokens - budget.input_limit
        == output_budget.safety_tokens
    )


def test_compaction_within_task_preserves_tool_effects_and_prepared_steps() -> None:
    model = ContextModel(tool_rounds=5)
    calls: list[str] = []
    prepared: list[int] = []
    execution_threads: list[threading.Thread] = []

    def execute(invocation: ToolInvocation) -> ToolResult:
        calls.append(invocation.call_id)
        return ToolResult(content="Evidence [1] 東京 " * 180)

    def prepare(decision: StepInput) -> PreparedStep:
        execution_threads.append(threading.current_thread())
        step = decision.step
        prepared.append(step.index)
        return PreparedStep(
            assemble_messages=render,
        )

    def render(messages: Sequence[Message]) -> list[Message]:
        assert threading.current_thread() is execution_threads[0]
        return [*messages, SystemMessage(content="Use the required report format.")]

    tools = [
        AgentTool(
            definition=ToolDefinition(
                name="lookup", description="Search", parameters={}
            ),
            execute=execute,
        )
    ]
    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(messages=[UserMessage(content=TASK)]),
        tools=tools,
        feature=RunHooks(prepare_step=prepare),
    )
    run = agent.start(max_steps=6)
    run.result()
    assert run.wait_for_idle(2)
    assert len(model.summaries) >= 2
    assert all(thread is execution_threads[0] for thread in model.threads)
    assert all(thread is execution_threads[0] for thread in execution_threads)
    for index, summary_request in enumerate(model.summaries):
        summary_input = summary_request.messages[0].text
        assert "tool_result lookup (call-" in summary_input
        assert "\ufffd" not in summary_input
        previous = (
            f"Summary revision {index}: Evidence from completed searches supports [1]. Continue comparing sources."
            if index
            else ""
        )
        assert summary_input.startswith(f"Previous summary:\n{previous}\n\nHistory:\n")
    assert calls == [f"call-{i}" for i in range(1, 6)]
    assert prepared == list(range(6))
    assert (
        len([m for m in agent.state.messages if isinstance(m, ToolResultMessage)]) == 5
    )
    for request in model.generations:
        assert any(message.text == TASK for message in request.messages)
        assert request.messages[-1].text == "Use the required report format."
        assert request_tokens(request) <= context_budget(model).input_limit
        pending: set[str] = set()
        for message in request.messages:
            if isinstance(message, AssistantMessage):
                pending.update(call.id for call in message.tool_calls)
            elif isinstance(message, ToolResultMessage):
                assert message.tool_call_id in pending
                pending.remove(message.tool_call_id)
        assert not pending
    snapshot = run.snapshot()
    assert snapshot is not None and snapshot.checkpoint is not None
    reloaded = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(messages=agent.state.messages, checkpoint=snapshot.checkpoint),
    )
    reloaded_run = reloaded.start(
        max_steps=1, messages=[UserMessage(content="Summarize the conclusion.")]
    )
    reloaded_run.result()
    assert reloaded_run.wait_for_idle(2)
    assert any(
        "Conversation summary:" in message.text
        for message in model.generations[-1].messages
    )


@pytest.mark.parametrize(
    ("cutoff", "amended_id", "covered"),
    [
        ("second", "first", True),
        ("second", "second", True),
        ("second", "third", False),
        ("absent", "first", False),
    ],
)
def test_checkpoint_covers_only_messages_through_its_cutoff(
    cutoff: str, amended_id: str, covered: bool
) -> None:
    messages: list[Message] = [
        UserMessage(id=key, content=key) for key in ("first", "second", "third")
    ]
    checkpoint = CompactionCheckpoint(
        summary="Summary", covered_through_message_id=cutoff
    )
    assert checkpoint_covers_any(checkpoint, messages, {amended_id}) is covered


def test_amending_a_summarized_result_drops_the_summary() -> None:
    model = ContextModel(tool_rounds=5)
    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(messages=[UserMessage(content=TASK)]),
        tools=[
            AgentTool(
                definition=ToolDefinition(
                    name="lookup", description="Search", parameters={}
                ),
                execute=lambda _invocation: ToolResult(
                    content="Evidence [1] 東京 " * 180
                ),
            )
        ],
        feature=RunHooks(
            on_finish=lambda _results: [
                ToolResultAmendment(
                    call_id="call-1", result=ToolResult(content="Amended evidence.")
                )
            ]
        ),
    )
    run = agent.start(max_steps=6)
    run.result()
    assert run.wait_for_idle(2)
    assert model.summaries
    assert run.snapshot().checkpoint is None

    summaries = len(model.summaries)
    reloaded = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(
            messages=agent.state.messages, checkpoint=agent.state.checkpoint
        ),
    )
    reloaded.start(max_steps=1, messages=[UserMessage(content="Conclude.")]).result()
    inputs = [message.text for message in model.generations[-1].messages] + [
        request.messages[0].text for request in model.summaries[summaries:]
    ]
    assert any("Amended evidence." in text for text in inputs)


@pytest.mark.parametrize("step_timeout", [None, 37])
def test_provider_context_rejection_preserves_execution_settings(
    step_timeout: int | None,
) -> None:
    model = ContextModel(reject_first=True)
    history: list[Message] = [
        UserMessage(content="Old question"),
        AssistantMessage(content=[TextContent(text="Old evidence " * 100)]),
        UserMessage(content=TASK),
    ]
    prepared: list[int] = []

    def prepare(state: StepInput) -> PreparedStep:
        prepared.append(state.step.index)
        return PreparedStep(stall_timeout_s=step_timeout)

    signal = CancellationSignal()
    default_signal = CancellationSignal()
    identity = LLMUserIdentity(user_id="user", session_id="session")
    agent = Agent(
        model,
        state=AgentState(messages=history),
        generation_context=GenerationContext(
            cancellation=default_signal,
            stall_timeout_s=23,
            total_timeout_s=71,
            user_identity=identity,
            flow=LLMFlow.CHAT_RESPONSE,
            content_mode=TraceContentMode.METADATA_ONLY,
        ),
        feature=RunHooks(prepare_step=prepare),
    )
    events: list[AgentEvent] = []
    run = agent.start(
        background=False, max_steps=1, cancellation=signal, on_event=events.append
    )
    result = run.result()
    assert run.wait_for_idle(2)
    starts = [event for event in events if event.type == "message_start"]
    ends = [event for event in events if event.type == "message_end"]
    assert len(starts) == len(ends) == 1
    # The chat shows the compaction that let the rejected request fit.
    assert [event.type for event in events].count(AgentEventType.CONTEXT_COMPACTED) == 1
    assert starts[0].message_id == ends[0].message_id == result.output.id
    assert ends[0].status == ExecutionStatus.COMPLETE
    assert ends[0].message.error_message is None
    assert ends[0].message.thinking == ""
    assert prepared == [0]
    assert [context.flow for context in model.contexts] == [
        LLMFlow.CHAT_RESPONSE,
        LLMFlow.CHAT_HISTORY_SUMMARIZATION,
        LLMFlow.CHAT_RESPONSE,
    ]
    for context in model.contexts:
        assert context.cancellation is run.cancellation_signal
        assert context.stall_timeout_s == (step_timeout or 23)
        if context.flow == LLMFlow.CHAT_HISTORY_SUMMARIZATION:
            assert context.total_timeout_s is not None
            assert 0 < context.total_timeout_s <= 71
        else:
            assert context.total_timeout_s == 71
        assert context.user_identity == identity
        assert context.content_mode == TraceContentMode.METADATA_ONLY
    assert len(model.generations) == 2
    assert len(model.summaries) == 1
    assert result.steps == 1
    assert len(agent.state.messages) == len(history) + 1
    assert result.output.text.endswith("[1].")

    assert agent.generation_context.cancellation is default_signal
    assert agent.generation_context.stall_timeout_s == 23
    assert agent.generation_context.flow == LLMFlow.CHAT_RESPONSE


def test_step_timeout_override_does_not_change_later_steps() -> None:
    model = ContextModel(tool_rounds=1)
    tool = AgentTool(
        definition=ToolDefinition(
            name="lookup", description="Lookup evidence", parameters={"type": "object"}
        ),
        execute=lambda _invocation: ToolResult(content="Evidence"),
    )

    def prepare(state: StepInput) -> PreparedStep:
        return PreparedStep(
            stall_timeout_s=37 if state.step.index == 0 else None,
        )

    agent = Agent(
        model,
        generation_context=GenerationContext(
            flow=LLMFlow.CHAT_RESPONSE, stall_timeout_s=23
        ),
        tools=[tool],
        feature=RunHooks(prepare_step=prepare),
    )
    run = agent.start(background=False, max_steps=2)
    run.result()
    assert run.wait_for_idle(2)
    assert [context.stall_timeout_s for context in model.contexts] == [37, 23]
    assert agent.generation_context.stall_timeout_s == 23


def test_oversized_required_instruction_fails_without_losing_snapshot() -> None:
    model = ContextModel()
    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(messages=[UserMessage(content="mandatory " * 2000)]),
    )
    run = agent.start(max_steps=1)
    with pytest.raises(RunFailed):
        run.result()
    assert run.wait_for_idle(2)
    assert not model.generations
    assert agent.state.messages[0].text == "mandatory " * 2000
    snapshot = run.snapshot()
    assert snapshot is not None and snapshot.status == "error"


def test_context_fitting_reuses_checkpoint_after_content_changes() -> None:
    source: list[Message] = [
        UserMessage(id="user", content="Updated file contents"),
        AssistantMessage(id="answer", content=[TextContent(text="Saved answer")]),
        UserMessage(id="follow-up", content="Continue"),
    ]
    checkpoint = CompactionCheckpoint(
        summary="Summary", covered_through_message_id="user"
    )
    run = Run.from_snapshot(
        RunState(
            run_id="run",
            agent_id="agent",
            status=RunStatus.COMPLETE,
            checkpoint=checkpoint,
            steps=[],
        )
    )
    request = _compact_context(
        run,
        ContextModel(),
        source,
        PreparedStep(),
        GenerationContext(flow=LLMFlow.UNTAGGED_INVOKE),
    )
    assert any(
        message.text == "Conversation summary:\nSummary" for message in request.messages
    )
    assert run.snapshot().checkpoint == checkpoint


def test_checkpoint_from_another_branch_is_removed_from_context() -> None:
    agent = Agent(
        ContextModel(),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(
            messages=[UserMessage(content="Current branch")],
            checkpoint=CompactionCheckpoint(
                summary="Other branch", covered_through_message_id="other-branch"
            ),
        ),
    )
    run = agent.start(max_steps=1)
    run.result()
    assert run.wait_for_idle(2)
    assert run.snapshot().checkpoint is None
    assert agent.state.checkpoint is None


@pytest.mark.parametrize("max_tokens", [None, 200])
def test_output_budget_is_recalculated_after_compaction(
    monkeypatch: pytest.MonkeyPatch, max_tokens: int | None
) -> None:
    budget = TokenBudget(
        max_output_tokens=4096,
        context_tokens=4300,
        safety_tokens=120,
    )
    monkeypatch.setattr("onyx.agents.runtime.resolve_token_budget", lambda _: budget)
    model = ContextModel(reject_first=True)
    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(
            messages=[
                UserMessage(content="Old question"),
                AssistantMessage(content=[TextContent(text="Old evidence " * 100)]),
                UserMessage(content=TASK),
            ]
        ),
        options=GenerationOptions(max_tokens=max_tokens),
    )
    agent.start(background=False, max_steps=1).result()
    assert len(model.generations) == 2
    assert model.summaries
    for request in model.generations:
        expected = budget.output_allowance(request_tokens(request))
        assert expected is not None
        assert request.options.max_tokens == (
            min(max_tokens, expected) if max_tokens else expected
        )
    if max_tokens is None:
        before = model.generations[0].options.max_tokens
        after = model.generations[1].options.max_tokens
        assert before is not None and after is not None
        assert after > before


@pytest.mark.parametrize("supports_images", [False, True])
@pytest.mark.parametrize("stored_image_tokens", [0, 20000])
@pytest.mark.parametrize("configured_input_limit", [1200, 8000, 24000])
def test_image_replay_cost_controls_compaction_and_output_allowance(
    monkeypatch: pytest.MonkeyPatch,
    supports_images: bool,
    stored_image_tokens: int,
    configured_input_limit: int,
) -> None:
    class ImageBudgetModel(ContextModel):
        @property
        def config(self) -> LLMConfig:
            return super().config.model_copy(
                update={
                    "model_name": "image-budget-test",
                    "max_input_tokens": configured_input_limit,
                    "supports_images": supports_images,
                }
            )

    monkeypatch.setattr("onyx.agents.compaction.GEN_AI_INPUT_TOKEN_SAFETY_MARGIN", 0.05)
    monkeypatch.setattr("onyx.llm.token_budget.GEN_AI_INPUT_TOKEN_SAFETY_MARGIN", 0.05)
    monkeypatch.setattr(
        "onyx.llm.token_budget.get_model_map",
        lambda: {
            "openai/image-budget-test": {
                "max_input_tokens": 24000,
                "max_output_tokens": 16000,
            }
        },
    )
    older_text = "Look at this image."
    if configured_input_limit > 1200:
        older_text += " Earlier evidence" * 4000
    image = ChatLoadedFile(
        file_id="old-image",
        content=b"\x89PNG\r\n\x1a\n" + b"\x00" * 16,
        file_type=ChatFileType.IMAGE,
        filename="old-image.png",
        content_text=None,
        token_count=stored_image_tokens,
    )
    question = ChatHistoryMessage(
        skill_messages=[],
        id=1,
        message_type=MessageType.USER,
        message=older_text,
        token_count=count_tokens(older_text),
        files=[{"id": image.file_id, "type": ChatFileType.IMAGE}],
        is_clarification=False,
        response_messages=[],
    )
    history = convert_chat_history(
        [
            question,
            question.model_copy(
                update={
                    "id": 2,
                    "message_type": MessageType.ASSISTANT,
                    "files": [],
                    "response_messages": [
                        AssistantMessage(
                            id="old-answer", content=[TextContent(text="Old answer")]
                        )
                    ],
                }
            ),
            question.model_copy(
                update={"id": 3, "message": "Follow-up question", "files": []}
            ),
        ],
        files=[image],
        vm_paths={},
    ).messages
    original = [message.model_copy(deep=True) for message in history]
    model = ImageBudgetModel()

    def prepare(_: StepInput) -> PreparedStep:
        return PreparedStep(
            assemble_messages=lambda messages: prepare_prompt(
                messages,
                system_prompt=None,
                custom_agent_prompt=None,
                reminder_message=None,
                context_files=None,
                token_counter=count_tokens,
                llm_config=model.config,
                search_passage_cache={},
            )
        )

    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(messages=history),
        feature=RunHooks(prepare_step=prepare),
    )
    agent.start(background=False, max_steps=1).result()
    request = model.generations[0]
    compacted = configured_input_limit == 8000 or (
        configured_input_limit == 1200 and supports_images
    )
    assert bool(model.summaries) == compacted
    assert (agent.state.checkpoint is not None) == compacted
    assert any(message.text == "Follow-up question" for message in request.messages)
    image_count = sum(
        isinstance(part, ImageContentPart)
        for message in request.messages
        if isinstance(message, UserMessage) and isinstance(message.content, list)
        for part in message.content
    )
    assert image_count == int(supports_images and not compacted)
    if not compacted:
        assert older_text in request.messages[0].text
        if not supports_images:
            assert "old-image" in request.messages[0].text
            assert "does not support image input" in request.messages[0].text
    else:
        assert all(older_text not in message.text for message in request.messages)

    expected_input = (
        sum(
            count_tokens(message.text) + MESSAGE_OVERHEAD_TOKENS
            for message in request.messages
        )
        + image_count * IMAGE_TOKEN_ESTIMATE
    )
    assert request.options.max_tokens == min(
        16000, 24000 - int(configured_input_limit * 0.05) - expected_input
    )
    assert history == original
    assert prompt_metadata(history[0]).image_token_count == stored_image_tokens


CACHED_PREFIX_TOOLS = (
    ToolDefinition(name="lookup", description="Search", parameters={}),
    ToolDefinition(name="fetch", description="Read a page", parameters={}),
)
CACHED_PREFIX_STEP = PreparedStep(
    system_prompt="Answer from the gathered evidence.",
    allowed_tool_names=frozenset({"lookup"}),
    options=GenerationOptions(
        reasoning_effort=ReasoningEffort.HIGH,
        tool_choice=ToolChoiceOptions.AUTO,
        max_tokens=512,
    ),
)
REQUEST_CONTEXT = "Request-only context: the user is in the Lisbon office."
SIGNED_THINKING = ThinkingContent(
    text="Search again.",
    blocks=[ThinkingBlock(thinking="Search again.", signature="signature")],
)


def _cached_history(*, mid_run: bool = False) -> list[Message]:
    """A completed tool turn and a new task, all in the cacheable prefix. A
    mid-run history ends with a signed thinking tool call and its result."""
    history: list[Message] = [
        UserMessage(id="question", content="Old question"),
        AssistantMessage(
            id="call", content=[ToolCall(id="old", name="lookup", arguments={})]
        ),
        ToolResultMessage(
            id="result", tool_call_id="old", tool_name="lookup", content=""
        ),
        AssistantMessage(id="answer", content=[TextContent(text="Old answer")]),
        UserMessage(id="task", content=TASK),
    ]
    if mid_run:
        history += [
            AssistantMessage(
                id="current-call",
                content=[
                    SIGNED_THINKING,
                    ToolCall(id="current", name="lookup", arguments={}),
                ],
            ),
            ToolResultMessage(
                id="current-result",
                tool_call_id="current",
                tool_name="lookup",
                content="Current evidence",
            ),
        ]
    return [message.model_copy(update={"cacheable": True}) for message in history]


def _fill(
    model: ContextModel,
    history: list[Message],
    share: float,
    prepared: PreparedStep = CACHED_PREFIX_STEP,
) -> list[Message]:
    """Fill the empty tool result so the step request is `share` of the
    model's input limit."""
    index = next(
        index
        for index, message in enumerate(history)
        if isinstance(message, ToolResultMessage) and not message.text
    )
    unit = "Evidence "
    base = request_tokens(
        prepared.generation_request(history, tools=CACHED_PREFIX_TOOLS)
    )
    target = int(context_budget(model).input_limit * share)
    filled = list(history)
    filled[index] = history[index].model_copy(
        update={"content": unit * ((target - base) // count_tokens(unit * 100) * 100)}
    )
    return filled


def _compact(
    model: ContextModel,
    source: list[Message],
    prepared: PreparedStep = CACHED_PREFIX_STEP,
    *,
    force: bool = False,
) -> tuple[Run, GenerationRequest]:
    run = Run(
        RunState(run_id="run", agent_id="agent", status=RunStatus.RUNNING),
        CancellationSignal(),
    )
    request = _compact_context(
        run,
        model,
        source,
        prepared,
        GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=CACHED_PREFIX_TOOLS,
        force=force,
    )
    return run, request


@pytest.mark.parametrize(
    ("mid_run", "request_context", "provider", "model_name"),
    [
        (False, False, "openai", "test"),
        (True, False, "openai", "test"),
        (False, True, "openai", "test"),
        # Thinking before the last user message is already dropped in the
        # step request.
        (False, False, "anthropic", "claude-haiku-4-5"),
    ],
    ids=["after-answer", "mid-run", "request-only-context", "budget-thinking-earlier"],
)
def test_summary_request_is_the_cacheable_prefix_with_one_instruction(
    mid_run: bool, request_context: bool, provider: str, model_name: str
) -> None:
    model = ContextModel(
        max_input_tokens=64000, model_provider=provider, model_name=model_name
    )
    history = _cached_history(mid_run=mid_run)
    if provider == "anthropic":
        history[3] = history[3].model_copy(
            update={"content": [SIGNED_THINKING, TextContent(text="Old answer")]}
        )
    prepared = (
        CACHED_PREFIX_STEP.model_copy(
            update={
                "assemble_messages": lambda messages: [
                    *messages,
                    UserMessage(content=REQUEST_CONTEXT),
                ]
            }
        )
        if request_context
        else CACHED_PREFIX_STEP
    )
    source = _fill(model, history, 0.9, prepared)
    budget = context_budget(model)
    step_request = prepared.generation_request(source, tools=CACHED_PREFIX_TOOLS)
    assert budget.trigger < request_tokens(step_request)

    run, request = _compact(model, source, prepared)

    # The instruction follows the cached prefix; the uncached tail stays out.
    assert model.summaries == [
        step_request.model_copy(
            update={
                "messages": [
                    *step_request.messages[: len(source)],
                    UserMessage(
                        content=AGENT_COMPACTION_PROMPT.format(
                            summary_tokens=budget.summary
                        )
                    ),
                ]
            }
        )
    ]
    assert f"at most {budget.summary} tokens" in model.summaries[0].messages[-1].text
    assert all(
        REQUEST_CONTEXT not in message.text for message in model.summaries[0].messages
    )
    assert [context.flow for context in model.contexts] == [
        LLMFlow.CHAT_HISTORY_SUMMARIZATION
    ]
    checkpoint = run.snapshot().checkpoint
    assert checkpoint is not None
    assert checkpoint.covered_through_message_id == "result"
    assert checkpoint.summary.startswith("Summary revision 1")
    working = working_messages(source, checkpoint)
    assert request.messages[: len(working)] == working
    assert request_tokens(request) < budget.trigger


@pytest.mark.parametrize(
    "reply",
    [
        AssistantMessage(content=[ToolCall(id="new", name="lookup", arguments={})]),
        AssistantMessage(
            content=[
                TextContent(text="Partial summary"),
                ToolCall(id="new", name="lookup", arguments={}),
            ]
        ),
        AssistantMessage(content=[TextContent(text="  ")]),
        AssistantMessage(
            content=[TextContent(text="Partial summary")], stop_reason="error"
        ),
        AssistantMessage(
            content=[TextContent(text="Partial summary")], stop_reason="aborted"
        ),
        AssistantMessage(
            content=[TextContent(text="Partial summary")], stop_reason="length"
        ),
        AssistantMessage(content=[TextContent(text="Long summary. " * 3000)]),
        RuntimeError("Summary provider unavailable"),
    ],
    ids=[
        "tool-call",
        "text-and-tool-call",
        "empty",
        "error",
        "aborted",
        "length",
        "over-target",
        "raised",
    ],
)
def test_unusable_cached_prefix_summary_falls_back_to_batches(
    reply: AssistantMessage | Exception,
) -> None:
    model = ContextModel(max_input_tokens=64000, summary_replies=[reply])
    source = _fill(model, _cached_history(), 0.9)

    run, _ = _compact(model, source)

    cached_prefix, *batches = model.summaries
    assert cached_prefix.tools == list(CACHED_PREFIX_TOOLS)
    assert batches
    for batch in batches:
        assert not batch.tools
        assert batch.options.tool_choice == ToolChoiceOptions.NONE
        assert batch.options.reasoning_effort == ReasoningEffort.OFF
    checkpoint = run.snapshot().checkpoint
    assert checkpoint is not None
    assert checkpoint.summary.startswith(f"Summary revision {len(model.summaries)}")
    assert checkpoint.covered_through_message_id == "result"


def test_cached_prefix_summary_that_keeps_the_context_size_falls_back_to_batches() -> (
    None
):
    model = ContextModel(
        max_input_tokens=64000,
        summary_replies=[
            AssistantMessage(content=[TextContent(text="Detailed summary. " * 100)])
        ],
    )
    # The large result cannot anchor the cutoff, so the summary covers only
    # the short first turn and must stay shorter than it.
    history = [
        *_cached_history()[:4],
        UserMessage(id="question-2", content="Second question", cacheable=True),
        AssistantMessage(
            id="call-2",
            content=[ToolCall(id="second", name="lookup", arguments={})],
            cacheable=True,
        ),
        ToolResultMessage(
            id="result-2",
            tool_call_id="second",
            tool_name="lookup",
            content="",
            metadata=CompactionMetadata(allow_compaction_cutoff=False),
            cacheable=True,
        ),
        UserMessage(id="task", content=TASK, cacheable=True),
    ]
    history[2] = history[2].model_copy(update={"content": "Old evidence"})
    source = _fill(model, history, 0.9)

    run, _ = _compact(model, source)

    assert len(model.summaries) == 2
    assert model.summaries[0].tools and not model.summaries[1].tools
    checkpoint = run.snapshot().checkpoint
    assert checkpoint is not None
    assert checkpoint.summary.startswith("Summary revision 2")
    assert checkpoint.covered_through_message_id == "question-2"


@pytest.mark.parametrize(
    ("share", "force", "options", "cacheable", "provider", "model_name"),
    [
        (0.98, False, {}, True, "openai", "test"),
        (0.9, True, {}, True, "openai", "test"),
        (
            0.9,
            False,
            {"tool_choice": ToolChoiceOptions.REQUIRED},
            True,
            "openai",
            "test",
        ),
        (
            0.9,
            False,
            {"tool_choice": NamedToolChoice(name="lookup")},
            True,
            "openai",
            "test",
        ),
        (
            0.9,
            False,
            {"structured_response_format": {"type": "json_object"}},
            True,
            "openai",
            "test",
        ),
        (0.9, False, {}, False, "openai", "test"),
        (0.9, False, {}, True, "anthropic", "claude-haiku-4-5"),
    ],
    ids=[
        "no-room-for-summary",
        "provider-rejected",
        "required",
        "named",
        "response-format",
        "history-outside-cached-prefix",
        "budget-thinking-tool-loop",
    ],
)
def test_summary_uses_batches_when_the_step_request_cannot_hold_it(
    share: float,
    force: bool,
    options: dict[str, ToolChoice | dict[str, JsonValue]],
    cacheable: bool,
    provider: str,
    model_name: str,
) -> None:
    model = ContextModel(
        max_input_tokens=64000, model_provider=provider, model_name=model_name
    )
    history = [
        message.model_copy(update={"cacheable": cacheable})
        for message in _cached_history(mid_run=True)
    ]
    prepared = CACHED_PREFIX_STEP.model_copy(
        update={"options": CACHED_PREFIX_STEP.options.model_copy(update=options)}
    )
    source = _fill(model, history, share, prepared)

    run, _ = _compact(model, source, prepared, force=force)

    assert model.summaries
    assert all(not summary.tools for summary in model.summaries)
    checkpoint = run.snapshot().checkpoint
    assert checkpoint is not None
    assert checkpoint.summary.startswith("Summary revision")
    assert checkpoint.covered_through_message_id == "result"


def test_summary_uses_batches_when_an_uncached_message_ends_the_summarized_range() -> (
    None
):
    model = ContextModel(max_input_tokens=64000)
    unit = "Evidence "
    pasted = unit * (
        int(context_budget(model).input_limit * 0.9) // count_tokens(unit * 100) * 100
    )
    # The large uncached message anchors the cutoff after the last cached output.
    source = [
        *_cached_history()[:4],
        UserMessage(id="pasted", content=pasted),
        AssistantMessage(
            id="answer-2", content=[TextContent(text="Noted.")], cacheable=True
        ),
        UserMessage(id="task", content=TASK, cacheable=True),
    ]

    run, _ = _compact(model, source)

    assert model.summaries
    assert all(not summary.tools for summary in model.summaries)
    assert any(pasted in summary.messages[0].text for summary in model.summaries)
    checkpoint = run.snapshot().checkpoint
    assert checkpoint is not None
    assert checkpoint.covered_through_message_id == "pasted"


def test_final_answer_thinking_keeps_the_cache_reading_summary() -> None:
    model = ContextModel(
        max_input_tokens=64000,
        model_provider="anthropic",
        model_name="claude-haiku-4-5",
    )
    history = [
        *_cached_history(),
        AssistantMessage(
            id="final",
            content=[SIGNED_THINKING, TextContent(text="Final answer")],
            cacheable=True,
        ),
    ]
    source = _fill(model, history, 0.9)

    checkpoint = compact_history(
        model,
        source,
        None,
        GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        step_request=CACHED_PREFIX_STEP.generation_request(
            source, tools=CACHED_PREFIX_TOOLS
        ),
    )

    assert len(model.summaries) == 1
    assert model.summaries[0].tools == list(CACHED_PREFIX_TOOLS)
    assert checkpoint.summary.startswith("Summary revision 1")


def test_summary_without_batch_fallback_fails_when_the_cache_cannot_be_read() -> None:
    model = ContextModel(
        max_input_tokens=64000,
        model_provider="anthropic",
        model_name="claude-haiku-4-5",
    )
    # A user message after this tool loop's thinking would change cached bytes.
    source = _fill(model, _cached_history(mid_run=True), 0.9)

    with pytest.raises(ContextLimitError):
        compact_history(
            model,
            source,
            None,
            GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
            step_request=CACHED_PREFIX_STEP.generation_request(
                source, tools=CACHED_PREFIX_TOOLS
            ),
            batch_fallback=False,
        )
    assert not model.summaries


@pytest.mark.parametrize("cutoff", ["answer", "missing"])
def test_step_request_is_the_first_request_of_a_run_without_input(
    cutoff: str,
) -> None:
    requests: list[GenerationRequest] = []

    def reply(request: GenerationRequest, _: CancellationSignal) -> AssistantMessage:
        requests.append(request)
        return AssistantMessage(content=[TextContent(text="Done")])

    agent = Agent(
        FakeModelClient(reply),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=[
            AgentTool(definition=definition, execute=lambda _: ToolResult(content=""))
            for definition in CACHED_PREFIX_TOOLS
        ],
        feature=RunHooks(prepare_step=lambda _: CACHED_PREFIX_STEP),
        state=AgentState(
            messages=_cached_history()[:4],
            checkpoint=CompactionCheckpoint(
                summary="The old question was answered.",
                covered_through_message_id=cutoff,
            ),
        ),
    )

    rebuilt = agent.step_request(max_steps=2)
    agent.start(background=False, max_steps=2).result()

    assert requests[0] == rebuilt.model_copy(
        update={"reserved_tool_call_ids": requests[0].reserved_tool_call_ids}
    )


def test_cache_reading_source_is_the_range_that_compaction_summarizes() -> None:
    model = ContextModel(
        max_input_tokens=64000,
        model_provider="anthropic",
        model_name="claude-haiku-4-5",
    )
    history = [
        *_cached_history(),
        AssistantMessage(
            id="final", content=[TextContent(text="Final answer")], cacheable=True
        ),
    ]
    source = _fill(model, history, 0.9)

    tokens = cached_summary_source_tokens(
        source, None, context_budget(model), count_tokens
    )
    checkpoint = compact_history(
        model,
        source,
        None,
        GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        step_request=CACHED_PREFIX_STEP.generation_request(
            source, tools=CACHED_PREFIX_TOOLS
        ),
    )

    cutoff = 1 + next(
        index
        for index, message in enumerate(source)
        if message.id == checkpoint.covered_through_message_id
    )
    assert tokens == sum(message_tokens(message) for message in source[:cutoff])


def test_no_cache_reading_source_without_a_model_output_to_anchor() -> None:
    # A long first question and a short exchange after it: the cutoff falls
    # right after the question, so no model output anchors the cached prefix.
    history: list[Message] = [
        UserMessage(id="question", content="Ledger entry. " * 20000),
        AssistantMessage(id="answer", content=[TextContent(text="Noted.")]),
        UserMessage(id="follow-up", content="Which entry is first?"),
        AssistantMessage(id="final", content=[TextContent(text="Entry 0.")]),
    ]
    model = ContextModel(max_input_tokens=200_000)

    assert (
        cached_summary_source_tokens(history, None, context_budget(model), count_tokens)
        is None
    )


def test_cache_reading_source_counts_the_previous_summary_it_replaces() -> None:
    model = ContextModel(max_input_tokens=64000)
    history = [
        *_cached_history(),
        AssistantMessage(
            id="final", content=[TextContent(text="Final answer")], cacheable=True
        ),
    ]
    source = _fill(model, history, 0.9)
    budget = context_budget(model)
    previous = CompactionCheckpoint(
        summary="The old question asked for evidence. " * 20,
        covered_through_message_id="question",
    )

    without = cached_summary_source_tokens(source, None, budget, count_tokens)
    with_previous = cached_summary_source_tokens(source, previous, budget, count_tokens)

    assert without is not None and with_previous is not None
    # The new summary replaces the old one, and its range starts after it.
    assert with_previous == (
        without - message_tokens(source[0]) + count_tokens(previous.summary)
    )


def test_cache_reading_source_reuses_the_counts_of_the_run_that_ended() -> None:
    answer = "The ledger holds twenty entries."

    def reply(_: GenerationRequest, __: CancellationSignal) -> AssistantMessage:
        return AssistantMessage(content=[TextContent(text=answer)])

    model = FakeModelClient(reply)
    # Longer than the trigger by its byte bound, so the run counts its texts.
    history: list[Message] = [
        UserMessage(id="question", content="ledger entry " * 1500),
        AssistantMessage(id="answer", content=[TextContent(text="Noted.")]),
        UserMessage(id="follow-up", content="How many entries are there?"),
    ]
    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(messages=history),
    )
    run = agent.start(background=False, max_steps=1)
    run.result()
    assert run.wait_for_idle(timeout=5)
    assert run.token_counts

    encoded: list[str] = []
    encoder = tiktoken.get_encoding("cl100k_base")

    class CountingEncoder:
        def encode(self, text: str, **_: object) -> list[int]:
            encoded.append(text)
            return encoder.encode(text, disallowed_special=())

    with patch("onyx.agents.compaction._encoder", return_value=CountingEncoder()):
        cached_summary_source_tokens(
            agent.state.messages,
            None,
            context_budget(model),
            partial(count_tokens, cached_counts=run.token_counts),
        )

    # Only the run's answer, which no request held, is encoded again.
    assert set(encoded) == {answer}


def test_summary_timeout_leaves_no_time_for_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    elapsed = 0.0
    monkeypatch.setattr("onyx.agents.compaction.monotonic", lambda: elapsed)

    class TimingOutModel(ContextModel):
        def invoke(
            self, request: GenerationRequest, context: GenerationContext | None = None
        ) -> AssistantMessage:
            nonlocal elapsed
            if context and context.flow == LLMFlow.CHAT_HISTORY_SUMMARIZATION:
                self.summaries.append(request)
                elapsed += SUMMARY_TIMEOUT_SECONDS
                raise LLMTimeoutError("Summary timed out")
            return super().invoke(request, context)

    model = TimingOutModel(max_input_tokens=64000)
    source = _fill(model, _cached_history(), 0.9)

    run, request = _compact(model, source)

    # The request still fits, so it goes out unchanged without a checkpoint.
    assert len(model.summaries) == 1 and model.summaries[0].tools
    assert run.snapshot().checkpoint is None
    assert (
        request.messages
        == CACHED_PREFIX_STEP.generation_request(
            source, tools=CACHED_PREFIX_TOOLS
        ).messages
    )


@pytest.mark.parametrize("reject_first", [False, True])
@pytest.mark.parametrize("provider_error", [False, True])
def test_failed_summary_truncates_old_turns_without_changing_history(
    reject_first: bool, provider_error: bool
) -> None:
    class FailingSummaryModel(ContextModel):
        def invoke(
            self, request: GenerationRequest, context: GenerationContext | None = None
        ) -> AssistantMessage:
            if context and context.flow == LLMFlow.CHAT_HISTORY_SUMMARIZATION:
                self.summaries.append(request)
                if provider_error:
                    raise RuntimeError("Summary provider unavailable")
                return AssistantMessage()
            return super().invoke(request, context)

    model = FailingSummaryModel(reject_first=reject_first)
    history: list[Message] = [
        SystemMessage(content="Preserve these instructions."),
        UserMessage(content="Old question"),
        AssistantMessage(content=[ToolCall(id="old", name="lookup", arguments={})]),
        ToolResultMessage(
            tool_call_id="old",
            tool_name="lookup",
            content="Old evidence " * (100 if reject_first else 1500),
        ),
        AssistantMessage(content=[TextContent(text="Old answer")]),
        UserMessage(content=TASK),
        AssistantMessage(content=[ToolCall(id="current", name="lookup", arguments={})]),
        ToolResultMessage(
            tool_call_id="current", tool_name="lookup", content="Current evidence"
        ),
    ]
    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(messages=history),
    )
    history = agent.state.messages
    run = agent.start(background=False, max_steps=1)
    run.result()
    assert model.summaries
    request = model.generations[-1]
    assert request.messages == [history[0], *history[5:]]
    assert request_tokens(request) <= context_budget(model).input_limit
    assert agent.state.messages[:-1] == history
    checkpoint = run.snapshot().checkpoint
    assert checkpoint is not None and checkpoint.summary == ""
    assert checkpoint.covered_through_message_id == history[4].id

    # The same cutoff survives a resumed agent without losing recorded history.
    reloaded = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=agent.state,
    )
    reloaded.start(background=False, max_steps=1).result()
    assert model.generations[-1].messages[: len(request.messages)] == request.messages
    assert reloaded.state.messages[: len(history)] == history


def test_truncation_preserves_the_user_task_before_an_agent_result() -> None:
    source: list[Message] = [
        SystemMessage(id="system", content="Keep the system instructions."),
        UserMessage(id="task", content=TASK),
        AssistantMessage(
            id="work", content=[TextContent(text="Earlier research context. " * 1000)]
        ),
        UserMessage(
            id="child-delivery",
            content="Child research findings",
            metadata=InputMessageMetadata(
                source=InputSource.AGENT_RESULT, source_run_id="child"
            ),
        ),
    ]
    expected = [source[0], source[1], source[3]]
    input_limit = request_tokens(GenerationRequest(messages=expected))
    checkpoint, request, size = _truncate_context(
        CancellationSignal(),
        source,
        PreparedStep(),
        token_counts={},
        input_limit=input_limit,
        original_size=request_tokens(GenerationRequest(messages=source)),
        input_start=1,
    )
    assert [message.text for message in request.messages] == [
        message.text for message in expected
    ]
    assert [message.text for message in request.messages] == [
        message.text for message in working_messages(source, checkpoint, input_start=1)
    ]
    assert size == input_limit


def test_compaction_drops_skill_messages_and_keeps_the_question_as_the_task() -> None:
    model = ContextModel()
    version_id = uuid4()
    question = ChatHistoryMessage(
        id=1,
        message_type=MessageType.USER,
        message=TASK,
        token_count=0,
        files=[],
        is_clarification=False,
        skill_messages=mention_messages(
            "chat:1",
            [RecordedSkillMention(name="triage", version_id=version_id)],
            [
                PickedSkillMessage(
                    version_id=version_id,
                    content="<skill>\n<name>triage</name>\nSort by area.\n</skill>",
                    token_count=9,
                )
            ],
        ),
        response_messages=[],
    )
    history: list[Message] = [
        *convert_chat_history([question], files=[], vm_paths={}).messages,
        AssistantMessage(
            id="work", content=[TextContent(text="Earlier research context. " * 300)]
        ),
        UserMessage(
            id="child-delivery",
            content="Child research findings",
            metadata=InputMessageMetadata(
                source=InputSource.AGENT_RESULT, source_run_id="child"
            ),
        ),
    ]
    skill_text = "<skill>\n<name>triage</name>\nSort by area.\n</skill>"
    assert [message.text for message in history[:2]] == [TASK, skill_text]

    # A cut never falls between the question and its skill.
    assert 1 not in history_boundaries(history, input_start=0)
    checkpoint = compact_history(
        model,
        history,
        None,
        GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        input_start=0,
    )

    # The summary reads the skill; compacted history keeps the question as the
    # task and drops its skill.
    assert checkpoint.covered_through_message_id == "work"
    assert any(skill_text in summary.messages[0].text for summary in model.summaries)
    assert [
        message.text for message in working_messages(history, checkpoint, input_start=0)
    ] == [
        f"Conversation summary:\n{checkpoint.summary}",
        TASK,
        "Child research findings",
    ]


def test_truncation_validates_boundaries_once_across_candidates() -> None:
    history: list[Message] = [
        SystemMessage(id="system", content="Keep the system instructions."),
        UserMessage(id="old-user", content="Old question " * 300),
        AssistantMessage(
            id="old-answer", content=[TextContent(text="Old answer " * 300)]
        ),
        SystemMessage(id="later-system", content="Keep these instructions too."),
        UserMessage(id="middle-user", content="Middle question " * 300),
        AssistantMessage(
            id="middle-answer", content=[TextContent(text="Middle answer " * 300)]
        ),
        UserMessage(id="current-user", content=TASK),
        AssistantMessage(
            id="current-tool-call",
            content=[ToolCall(id="current", name="lookup", arguments={})],
        ),
        ToolResultMessage(
            id="current-tool-result",
            tool_call_id="current",
            tool_name="lookup",
            content="Current evidence",
        ),
    ]
    original = [message.model_copy(deep=True) for message in history]
    candidates: list[list[Message]] = []

    def assemble(messages: Sequence[Message]) -> list[Message]:
        candidates.append(list(messages))
        return list(messages)

    prepared = PreparedStep(assemble_messages=assemble)
    expected = [history[0], history[3], *history[6:]]
    input_limit = request_tokens(GenerationRequest(messages=expected))
    boundary_scan = Mock(wraps=history_boundaries)
    with (
        patch("onyx.agents.runtime.history_boundaries", boundary_scan),
        patch("onyx.agents.compaction.history_boundaries", boundary_scan),
    ):
        checkpoint, request, size = _truncate_context(
            CancellationSignal(),
            history,
            prepared,
            token_counts={},
            input_limit=input_limit,
            original_size=request_tokens(GenerationRequest(messages=history)),
        )
    assert boundary_scan.call_count == 1
    assert len(candidates) == 3
    assert checkpoint.summary == ""
    assert checkpoint.covered_through_message_id == "middle-answer"
    assert request.messages == expected
    assert request.messages == working_messages(history, checkpoint)
    assert size <= input_limit
    assert history == original


@pytest.mark.parametrize("total_timeout", [None, 71, 500])
def test_summary_batches_share_deadline_and_fall_back_to_truncation(
    total_timeout: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    elapsed = 0.0
    time_limit = min(total_timeout or SUMMARY_TIMEOUT_SECONDS, SUMMARY_TIMEOUT_SECONDS)
    monkeypatch.setattr("onyx.agents.compaction.monotonic", lambda: elapsed)

    class SlowSummaryModel(ContextModel):
        def invoke(
            self, request: GenerationRequest, context: GenerationContext | None = None
        ) -> AssistantMessage:
            nonlocal elapsed
            response = super().invoke(request, context)
            if context and context.flow == LLMFlow.CHAT_HISTORY_SUMMARIZATION:
                elapsed += time_limit / 2
            return response

    model = SlowSummaryModel()
    agent = Agent(
        model,
        state=AgentState(
            messages=[
                UserMessage(content="Old question"),
                AssistantMessage(content=[TextContent(text="Old evidence " * 3000)]),
                UserMessage(content=TASK),
            ]
        ),
        generation_context=GenerationContext(
            flow=LLMFlow.CHAT_RESPONSE, total_timeout_s=total_timeout
        ),
    )
    history = agent.state.messages
    run = agent.start(background=False, max_steps=1)
    assert run.result().output.text == "Evidence supports the conclusion [1]."
    summary_contexts = [
        context
        for context in model.contexts
        if context.flow == LLMFlow.CHAT_HISTORY_SUMMARIZATION
    ]
    assert [context.total_timeout_s for context in summary_contexts] == [
        time_limit,
        time_limit / 2,
    ]
    assert len(model.generations) == 1
    assert model.generations[0].messages == [history[-1]]
    checkpoint = run.snapshot().checkpoint
    assert checkpoint is not None and checkpoint.summary == ""
    assert checkpoint.covered_through_message_id == history[-2].id
    assert agent.state.messages[:-1] == history


def test_truncation_does_not_drop_oversized_current_tool_result() -> None:
    model = ContextModel()
    history: list[Message] = [
        UserMessage(content="Old question"),
        AssistantMessage(content=[TextContent(text="Old answer")]),
        UserMessage(content=TASK),
        AssistantMessage(content=[ToolCall(id="current", name="lookup", arguments={})]),
        ToolResultMessage(
            tool_call_id="current", tool_name="lookup", content="Evidence " * 2000
        ),
    ]
    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        state=AgentState(messages=history),
    )
    history = agent.state.messages
    with patch(
        "onyx.agents.runtime.compact_history", side_effect=RuntimeError("Failed")
    ):
        run = agent.start(background=False, max_steps=1)
        with pytest.raises(RunFailed):
            run.result()
    assert not model.generations
    assert agent.state.messages == history


def test_failed_summary_does_not_swallow_cancellation() -> None:
    model = ContextModel()
    run = Run.from_snapshot(
        RunState(run_id="run", agent_id="agent", status=RunStatus.COMPLETE, steps=[])
    )
    with patch("onyx.agents.runtime.compact_history", side_effect=AgentCancelled()):
        with pytest.raises(AgentCancelled):
            _compact_context(
                run,
                model,
                [UserMessage(content="old"), UserMessage(content=TASK)],
                PreparedStep(),
                GenerationContext(),
                force=True,
            )


def test_checkpoint_cannot_cover_unanswered_input_across_system_messages() -> None:
    messages: list[Message] = [
        UserMessage(id="file", content="New attachment contents"),
        SystemMessage(content="Use the supplied evidence."),
        UserMessage(id="question", content="Read the attachment."),
    ]
    checkpoint = CompactionCheckpoint(
        summary="File reference", covered_through_message_id="file"
    )
    with pytest.raises(CheckpointMismatchError, match="unanswered input"):
        working_messages(messages, checkpoint)

    messages.append(
        AssistantMessage(id="answer", content=[TextContent(text="Findings")])
    )
    assert working_messages(messages, checkpoint) == [
        SystemMessage(content="Conversation summary:\nFile reference"),
        *messages[1:],
    ]


def test_checkpoint_cannot_split_completed_tool_calls() -> None:
    messages: list[Message] = [
        AssistantMessage(
            id="generation",
            content=[ToolCall(id="call", name="lookup", arguments={})],
        ),
        ToolResultMessage(
            id="result", tool_call_id="call", tool_name="lookup", content="evidence"
        ),
        UserMessage(id="next", content="Continue"),
    ]
    with pytest.raises(CheckpointMismatchError, match="splits a tool exchange"):
        working_messages(
            messages,
            CompactionCheckpoint(
                summary="Evidence", covered_through_message_id="generation"
            ),
        )
    compacted = working_messages(
        messages,
        CompactionCheckpoint(summary="Evidence", covered_through_message_id="result"),
    )
    assert compacted == [
        SystemMessage(content="Conversation summary:\nEvidence"),
        messages[-1],
    ]


@pytest.mark.parametrize("parent_run_id", [None, "parent"])
@pytest.mark.parametrize("summary", ["", "Prior evidence"])
def test_compaction_identity_survives_suspension_and_resume(
    parent_run_id: str | None,
    summary: str,
) -> None:
    model = ContextModel(tool_rounds=1)
    checkpoint = CompactionCheckpoint(
        summary=summary, covered_through_message_id="old-answer"
    )
    tools = [
        AgentTool(
            definition=ToolDefinition(
                name="lookup",
                description="Read evidence",
                parameters={"type": "object", "properties": {}},
            ),
            execute=lambda _: ToolResult(content="New evidence"),
        )
    ]
    agent = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=tools,
        state=AgentState(
            messages=[
                UserMessage(id="old-question", content="Earlier question"),
                AssistantMessage(
                    id="old-answer", content=[TextContent(text="Evidence")]
                ),
            ],
            checkpoint=checkpoint,
        ),
        feature=RunHooks(
            before_tool_call=lambda _: PendingToolInput(
                request_id="approval", prompt="Read evidence?", mode=InputMode.EXECUTE
            )
        ),
    )
    run = agent.start(
        max_steps=2,
        background=False,
        messages=[UserMessage(id="supplied-id", content=TASK)],
        parent_run_id=parent_run_id,
    )
    assert run.status == RunStatus.SUSPENDED
    assert run.wait_for_idle(2)
    captured = run.capture()
    storage = CheckpointStorage({})
    stored = SavedCheckpoint.model_validate_json(
        storage.save(
            captured.run_state,
            captured.agent_state,
            CheckpointBinding(
                tenant_id="tenant", response_id=captured.run_state.run_id
            ),
        )
    )
    stored.response.checkpoint = (
        CompactionCheckpoint(
            summary="Outdated", covered_through_message_id="old-question"
        )
        if not summary
        else None
    )
    stored.context.checkpoint = None
    saved = storage.load(stored.model_dump_json())
    input_id = f"run:{run.id}:input:0" if parent_run_id else "supplied-id"
    assert saved.run_state.input_messages[0].id == input_id
    restored = Agent(
        model,
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=tools,
        state=saved.agent_state,
        agent_id=agent.id,
    )
    resumed = restored.resume(saved.run_state)
    resumed.submit(
        HumanToolAnswer(request_id="approval", decision=InputDecision.APPROVE)
    )
    resumed.result(timeout=3)
    assert resumed.wait_for_idle(2)
    state = resumed.snapshot()
    assert state.input_messages[0].id == input_id
    assert state.checkpoint == checkpoint
    result = state.steps[0].tools["call-1"].result
    assert result is not None
    assert result.id == f"{state.steps[0].message.id}:result:call-1"
    assert model.generations[-1].messages[0].text == (
        f"Conversation summary:\n{summary}" if summary else TASK
    )


def test_context_rejection_after_thinking_does_not_restart_generation() -> None:
    calls = 0

    class ThinkingClient(FakeModelClient):
        def stream(
            self, request: GenerationRequest, context: GenerationContext | None = None
        ) -> Generator[GenerationEvent, None, None]:
            nonlocal calls
            del request, context
            calls += 1
            yield ThinkingDeltaEvent(content_index=0, text="Partial reasoning")
            raise LLMContextLimitError("Provider rejected context")

    agent = Agent(
        ThinkingClient(lambda *_: AssistantMessage()),
        generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
    )
    events: list[AgentEvent] = []
    run = agent.start(
        background=False,
        max_steps=1,
        messages=[UserMessage(content="Question")],
        on_event=events.append,
    )
    with pytest.raises(RunFailed):
        run.result(2)
    assert run.wait_for_idle(2)
    assert calls == 1
    state = run.snapshot()
    assert state.steps[0].message.thinking == "Partial reasoning"
    assert len([e for e in events if e.type == "message_start"]) == 1
    ends = [e for e in events if e.type == "message_end"]
    assert len(ends) == 1
    assert ends[0].message == state.steps[0].message


@pytest.mark.parametrize("input_start", [None, 0])
@pytest.mark.parametrize("covered_index", [1, 2, 3])
def test_compaction_retains_the_user_task_instead_of_an_agent_result(
    input_start: int | None, covered_index: int
) -> None:
    messages: list[Message] = [
        UserMessage(id="question", content="Compare the findings."),
        AssistantMessage(id="first-answer", content=[TextContent(text="Working")]),
        UserMessage(
            id="child-delivery",
            content="Background findings",
            metadata=InputMessageMetadata(
                source=InputSource.AGENT_RESULT, source_run_id="child"
            ),
        ),
        AssistantMessage(id="second-answer", content=[TextContent(text="Comparison")]),
    ]
    covered_id = messages[covered_index].id
    assert covered_id is not None
    checkpoint = CompactionCheckpoint(
        summary="Research progress", covered_through_message_id=covered_id
    )
    assert working_messages(messages, checkpoint, input_start=input_start) == [
        SystemMessage(content="Conversation summary:\nResearch progress"),
        messages[0],
        *messages[covered_index + 1 :],
    ]


def _fill_tokens(history: list[Message], fills: dict[str, int]) -> list[Message]:
    """Set the tool results named in `fills` to about that many tokens."""
    unit = "Evidence "
    per_hundred = count_tokens(unit * 100)
    return [
        message.model_copy(
            update={"content": unit * (fills[message.id] // per_hundred * 100)}
        )
        if message.id in fills
        else message
        for message in history
    ]


# Haiku's input limit after the safety margin.
LIMIT = int(1_000_000 * (1 - GEN_AI_INPUT_TOKEN_SAFETY_MARGIN))


def _haiku(*, long_context: bool = False) -> ContextModel:
    # Claude Haiku 5.5 bills a whole request above 100K prompt tokens at 5x.
    return ContextModel(
        max_input_tokens=1_000_000,
        model_provider="anthropic",
        model_name="claude-haiku-5-5",
        long_context=long_context,
    )


def _fit_haiku(model: ContextModel, source: list[Message]) -> tuple[Run, int]:
    """Fit the step request; the run and the size of the request it sends."""
    run = Run(
        RunState(run_id="run", agent_id="agent", status=RunStatus.RUNNING),
        CancellationSignal(),
    )
    request = _compact_context(
        run,
        model,
        source,
        CACHED_PREFIX_STEP,
        GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
        tools=CACHED_PREFIX_TOOLS,
    )
    return run, request_tokens(request)


def test_a_chat_without_long_context_compacts_below_the_price_tier() -> None:
    model = _haiku()
    source = _fill_tokens(_cached_history(), {"result": 90_000})

    run, size = _fit_haiku(model, source)

    assert len(model.summaries) == 1
    assert run.snapshot().checkpoint is not None
    assert size < 100_000


def test_a_chat_with_long_context_sends_the_request_above_the_tier() -> None:
    model = _haiku(long_context=True)
    source = _fill_tokens(_cached_history(), {"result": 130_000})

    run, size = _fit_haiku(model, source)

    assert model.summaries == []
    assert run.snapshot().checkpoint is None
    assert size > 100_000


def test_a_chat_does_not_compact_when_the_summary_cannot_reach_below_the_tier() -> None:
    """The new task alone is above the tier. A summary of the old turn costs
    a request and leaves the next one above the tier, so the step sends the
    request as it is."""
    model = _haiku()
    source = _fill_tokens(_cached_history(), {"result": 5_000})
    source[-1] = source[-1].model_copy(
        update={"content": _fill_tokens([source[2]], {"result": 120_000})[0].text}
    )

    run, size = _fit_haiku(model, source)

    assert model.summaries == []
    assert run.snapshot().checkpoint is None
    assert size > 100_000


def test_a_chat_below_the_tier_does_not_compact_when_the_task_stays_above_the_trigger() -> (
    None
):
    """The request is above the 85K trigger and below the 100K tier, and the
    task alone is above the trigger. A summary saves no tier premium and
    leaves the request above the trigger, so each step would repeat it."""
    model = _haiku()
    source = _fill_tokens(_cached_history(), {"result": 5_000})
    source[-1] = source[-1].model_copy(
        update={"content": _fill_tokens([source[2]], {"result": 88_000})[0].text}
    )

    run, size = _fit_haiku(model, source)

    assert model.summaries == []
    assert run.snapshot().checkpoint is None
    assert 85_000 < size < 100_000


SMALL_TAIL = ContextBudget(input_limit=LIMIT, trigger=LIMIT, recent=1000, summary=2048)


def _request(messages: list[Message]) -> GenerationRequest:
    return GenerationRequest(messages=messages)


def test_the_compacted_size_keeps_the_user_task() -> None:
    """The run's question is in the summarized range, but compaction keeps
    it, so the estimate stays above it."""
    question = "Evidence " * 20_000
    history: list[Message] = [
        UserMessage(id="question", content=question),
        AssistantMessage(id="first", content=[TextContent(text="Working")]),
        UserMessage(
            id="delivery",
            content="Findings " * 5000,
            metadata=InputMessageMetadata(
                source=InputSource.AGENT_RESULT, source_run_id="child"
            ),
        ),
        AssistantMessage(id="second", content=[TextContent(text="Done")]),
    ]

    size = compacted_size(history, None, SMALL_TAIL, count_tokens, request_for=_request)

    assert size is not None
    assert size >= count_tokens(question) + SMALL_TAIL.summary


def test_the_compacted_size_counts_the_assembled_request() -> None:
    """Assembly drops an earlier answer's thinking, so the summary does not
    save those tokens again."""
    task = "Evidence " * 20_000
    history: list[Message] = [
        UserMessage(id="q1", content="First question"),
        AssistantMessage(
            id="a1",
            content=[
                ThinkingContent(text="Reasoning " * 40_000),
                TextContent(text="First answer"),
            ],
        ),
        UserMessage(id="q2", content=task),
        AssistantMessage(id="a2", content=[TextContent(text="Done")]),
    ]

    def without_thinking(messages: list[Message]) -> GenerationRequest:
        return GenerationRequest(
            messages=[
                AssistantMessage(
                    id=message.id,
                    content=[
                        block
                        for block in message.content
                        if not isinstance(block, ThinkingContent)
                    ],
                )
                if isinstance(message, AssistantMessage)
                else message
                for message in messages
            ]
        )

    size = compacted_size(
        history, None, SMALL_TAIL, count_tokens, request_for=without_thinking
    )

    assert size is not None
    assert size >= count_tokens(task) + SMALL_TAIL.summary


def test_the_compacted_size_replaces_the_previous_summary() -> None:
    history: list[Message] = [
        UserMessage(id="q1", content="First question"),
        AssistantMessage(id="a1", content=[TextContent(text="First answer")]),
        UserMessage(id="q2", content="Second question"),
        AssistantMessage(id="a2", content=[TextContent(text="Second answer")]),
        UserMessage(id="q3", content="Third question"),
        AssistantMessage(id="a3", content=[TextContent(text="Third answer")]),
    ]
    previous = CompactionCheckpoint(
        summary="Summary " * 10_000, covered_through_message_id="a1"
    )
    size = compacted_size(
        history, previous, SMALL_TAIL, count_tokens, request_for=_request
    )

    # The new summary replaces the 10K-token one.
    assert size is not None
    assert size < SMALL_TAIL.summary + 100


@pytest.mark.parametrize(
    ("scale", "model_name", "compacts"),
    [
        (None, "claude-haiku-5-5", False),
        (1.7, "claude-haiku-5-5", True),
        # The usage of another model says nothing about this one's tokens.
        (1.7, "claude-sonnet-5-5", False),
    ],
)
def test_the_tier_trigger_uses_the_provider_token_count(
    scale: float | None, model_name: str, compacts: bool
) -> None:
    """60K counted tokens are below 85% of the tier, but Claude counts code
    at about 1.7 tokens per counted token: 102K of its own tokens."""
    model = _haiku()
    source = _fill_tokens(_cached_history(), {"result": 60_000})
    if scale is not None:
        counted = 50_000
        prompt = int(counted * scale)
        source[3] = source[3].model_copy(
            update={
                "usage": Usage(
                    prompt_tokens=prompt,
                    completion_tokens=10,
                    total_tokens=prompt + 10,
                    cache_read_input_tokens=0,
                    cache_creation_input_tokens=0,
                ),
                "request": SentRequest(
                    sent_at=datetime.now(timezone.utc),
                    provider="anthropic",
                    model=model_name,
                    tool_family="anthropic",
                    counted_tokens=counted,
                ),
            }
        )

    _fit_haiku(model, source)

    assert bool(model.summaries) is compacts


@pytest.mark.parametrize(
    ("long_context", "prompt_tokens", "token_scale", "trigger", "recent"),
    [
        # Without long context, the default tier sets the trigger and the tail.
        (False, 50_000, 1.0, 85_000, 20_000),
        (False, 130_000, 1.0, 85_000, 20_000),
        # With it, the trigger is 85% of the input limit. Below the tier the
        # tail is 20% of the limit; above it, 20% of the tier.
        (True, 50_000, 1.0, int(LIMIT * 0.85), int(LIMIT * 0.2)),
        (True, 130_000, 1.0, int(LIMIT * 0.85), 20_000),
        # At 1.2 provider tokens per counted token, the 100K tier is 83_333
        # counted tokens.
        (True, 130_000, 1.2, int(LIMIT * 0.85), 16_666),
    ],
)
def test_context_budget_of_a_model_with_a_price_tier(
    long_context: bool,
    prompt_tokens: int,
    token_scale: float,
    trigger: int,
    recent: int,
) -> None:
    budget = context_budget(
        _haiku(long_context=long_context),
        prompt_tokens=prompt_tokens,
        token_scale=token_scale,
    )
    assert (budget.input_limit, budget.trigger, budget.recent) == (
        LIMIT,
        trigger,
        recent,
    )
