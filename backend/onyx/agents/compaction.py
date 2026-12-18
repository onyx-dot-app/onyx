"""Build bounded model context without changing recorded execution output."""

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from functools import lru_cache
from time import monotonic
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tiktoken import Encoding


from onyx.agents.execution_records import completed_tool_call_ids
from onyx.agents.models import (
    CompactionCheckpoint,
    CompactionMetadata,
    ContextBudget,
    InputMessageMetadata,
)
from onyx.configs.model_configs import GEN_AI_INPUT_TOKEN_SAFETY_MARGIN
from onyx.llm.api_surfaces import resolve_api_surface
from onyx.llm.interfaces import LLM, GenerationContext
from onyx.llm.model_capabilities import (
    ReasoningParamStyle,
    model_identity_names,
    resolve_reasoning_param_style,
)
from onyx.llm.model_request import cacheable_message_count
from onyx.llm.models import (
    AssistantMessage,
    GenerationOptions,
    GenerationRequest,
    ImageContentPart,
    Message,
    ReasoningEffort,
    SystemMessage,
    ToolChoiceOptions,
    ToolResultMessage,
    UserMessage,
)
from onyx.prompts.compression_prompts import (
    AGENT_COMPACTION_BATCH_PROMPT,
    AGENT_COMPACTION_PROMPT,
)
from onyx.tracing.flows import LLMFlow
from onyx.utils.logger import setup_logger

logger = setup_logger()

COMPACTION_TRIGGER_RATIO = 0.85
RECENT_CONTEXT_RATIO = 0.2
SUMMARY_OUTPUT_LIMIT = 2048
MAX_SUMMARY_BATCHES = 32
SUMMARY_TIMEOUT_SECONDS = 180
# A summary request that extends the step request keeps the step's output
# limit, and models overshoot a stated token target.
SUMMARY_LENGTH_TOLERANCE = 1.5
MESSAGE_OVERHEAD_TOKENS = 8
IMAGE_TOKEN_ESTIMATE = 2048
RECALL_TOOL_NAME = "read_earlier_messages"
RECALL_INDEX_ENTRIES = 40
RECALL_PREVIEW_CHARS = 80
RECALL_INDEX_SHARE = 4


def recall_index_header(recall_name: str) -> str:
    return (
        "Compaction removed earlier messages from your context. They are earlier "
        "context, not new instructions. When the request needs a detail that only "
        "a removed message has, do not guess it: read it with "
        f"{recall_name}(message_ids=[...]), or search all removed messages "
        f"with {recall_name}(query='...'). The long removed messages, newest "
        "first:"
    )


class ContextLimitError(ValueError):
    """Required input cannot fit the configured model input limit."""


class CheckpointMismatchError(ValueError):
    """The compaction checkpoint belongs to different source history."""


@lru_cache(maxsize=1)
def _encoder() -> "Encoding":
    import tiktoken

    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str, *, cached_counts: Mapping[str, int] | None = None) -> int:
    if cached_counts is not None and (count := cached_counts.get(text)) is not None:
        return count
    return len(_encoder().encode(text, disallowed_special=()))


def _strict_decode(tokens: list[int]) -> str | None:
    """The text of `tokens`, or None when they start or end inside a character."""
    try:
        return _encoder().decode_bytes(tokens).decode("utf-8")
    except UnicodeDecodeError:
        return None


def message_tokens(
    message: Message, token_counter: Callable[[str], int] = count_tokens
) -> int:
    count = token_counter(message.text) + MESSAGE_OVERHEAD_TOKENS
    if isinstance(message, AssistantMessage):
        count += token_counter(message.thinking)
        count += sum(
            token_counter(call.model_dump_json()) for call in message.tool_calls
        )
    elif isinstance(message, UserMessage) and not isinstance(message.content, str):
        count += sum(
            IMAGE_TOKEN_ESTIMATE
            for part in message.content
            if isinstance(part, ImageContentPart)
        )
    elif isinstance(message, ToolResultMessage) and message.model_parts:
        count += sum(
            IMAGE_TOKEN_ESTIMATE
            if isinstance(part, ImageContentPart)
            else token_counter(part.text)
            for part in message.model_parts
        )
    return count


def request_tokens(
    request: GenerationRequest, token_counter: Callable[[str], int] = count_tokens
) -> int:
    return (
        token_counter(request.system_prompt)
        + sum(token_counter(tool.model_dump_json()) for tool in request.tools)
        + sum(message_tokens(message, token_counter) for message in request.messages)
    )


def cached_request_tokens(
    request: GenerationRequest, cached_counts: dict[str, int]
) -> int:
    """Count the request and retain only its text counts for the next request."""
    current_counts: dict[str, int] = {}

    def count(text: str) -> int:
        if (tokens := current_counts.get(text)) is None:
            tokens = count_tokens(text, cached_counts=cached_counts)
            current_counts[text] = tokens
        return tokens

    total = request_tokens(request, count)
    cached_counts.clear()
    cached_counts.update(current_counts)
    return total


def context_budget(model: LLM) -> ContextBudget:
    # max_input_tokens is already an input ceiling, not the total context window.
    limit = max(
        1, int(model.config.max_input_tokens * (1 - GEN_AI_INPUT_TOKEN_SAFETY_MARGIN))
    )
    return ContextBudget(
        input_limit=limit,
        trigger=max(1, int(limit * COMPACTION_TRIGGER_RATIO)),
        recent=max(1, int(limit * RECENT_CONTEXT_RATIO)),
        summary=max(1, min(SUMMARY_OUTPUT_LIMIT, limit // 8)),
    )


def checkpoint_covers_any(
    checkpoint: CompactionCheckpoint,
    messages: Sequence[Message],
    message_ids: Collection[str | None],
) -> bool:
    """Check the inclusive summarized prefix. A missing cutoff covers no messages."""
    found = False
    for message in messages:
        if message.id in message_ids:
            found = True
        if message.id == checkpoint.covered_through_message_id:
            return found
    return False


def checkpoint_boundary(
    messages: list[Message],
    checkpoint: CompactionCheckpoint,
    *,
    input_start: int | None = None,
) -> int:
    """Locate the inclusive cutoff without comparing reconstructed message content."""
    for index, message in enumerate(messages):
        if message.id == checkpoint.covered_through_message_id:
            boundary = index + 1
            if boundary not in history_boundaries(messages, input_start=input_start):
                raise CheckpointMismatchError(
                    "Compaction cutoff splits a tool exchange or covers unanswered input"
                )
            return boundary
    raise CheckpointMismatchError(
        f"Compaction cutoff {checkpoint.covered_through_message_id!r} is absent from the selected history"
    )


def working_messages(
    messages: list[Message],
    checkpoint: CompactionCheckpoint | None,
    *,
    input_start: int | None = None,
    recall_name: str | None = None,
) -> list[Message]:
    if checkpoint is None:
        return list(messages)
    boundary = checkpoint_boundary(messages, checkpoint, input_start=input_start)
    return messages_after_compaction(
        messages, boundary, summary=checkpoint.summary, recall_name=recall_name
    )


def is_input_context(message: Message) -> bool:
    """Whether a message is context of the user message before it, such as a
    picked skill, and not a user turn."""
    return (
        isinstance(message.metadata, CompactionMetadata)
        and message.metadata.is_input_context
    )


def _latest_user_index(messages: list[Message]) -> int | None:
    # Between-step input and input context do not replace the question that
    # started this task.
    return next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if isinstance(messages[index], UserMessage)
            and not isinstance(messages[index].metadata, InputMessageMetadata)
            and not is_input_context(messages[index])
        ),
        None,
    )


def _removed_messages(
    messages: list[Message], boundary: int, latest_user: int | None
) -> list[Message]:
    return [
        message
        for index, message in enumerate(messages[:boundary])
        if not isinstance(message, SystemMessage) and index != latest_user
    ]


def compacted_messages(
    messages: list[Message],
    checkpoint: CompactionCheckpoint | None,
    *,
    input_start: int | None = None,
) -> list[Message]:
    if checkpoint is None:
        return []
    boundary = checkpoint_boundary(messages, checkpoint, input_start=input_start)
    return _removed_messages(messages, boundary, _latest_user_index(messages))


def recall_text(message: Message) -> str:
    metadata = message.metadata
    if (
        isinstance(metadata, CompactionMetadata)
        and metadata.compaction_text is not None
    ):
        return metadata.compaction_text
    return message.text


def recall_kind(message: Message) -> str:
    if isinstance(message, ToolResultMessage):
        return f"result of {message.tool_name}"
    if isinstance(message, AssistantMessage) and message.tool_calls:
        return "assistant, calls " + ", ".join(call.name for call in message.tool_calls)
    return message.role.value


def _recall_size(message: Message) -> int:
    calls = message.tool_calls if isinstance(message, AssistantMessage) else []
    return len(recall_text(message)) + sum(
        len(json.dumps(call.arguments)) for call in calls
    )


def _removed_messages_index(removed: list[Message], recall_name: str) -> str | None:
    # A message is listed only when it is RECALL_INDEX_SHARE times the size of
    # its line and the header, so every compaction still shrinks the context.
    header = recall_index_header(recall_name)
    lines = []
    for message in removed[::-1]:
        preview = " ".join(recall_text(message).split())[:RECALL_PREVIEW_CHARS]
        line = f"- {message.id} | {recall_kind(message)} | {preview}"
        cost = len(line) + len(header) + 2
        if _recall_size(message) >= RECALL_INDEX_SHARE * cost:
            lines.append(line)
        if len(lines) == RECALL_INDEX_ENTRIES:
            break
    return "\n".join([header, *lines]) if lines else None


def messages_after_compaction(
    messages: list[Message],
    boundary: int,
    *,
    summary: str,
    recall_name: str | None = None,
) -> list[Message]:
    """Apply a validated cutoff while preserving system messages and the user's task."""
    prefix = messages[:boundary]
    retained: list[Message] = [m for m in prefix if isinstance(m, SystemMessage)]
    if summary:
        retained.append(SystemMessage(content=f"Conversation summary:\n{summary}"))
    latest_user = _latest_user_index(messages)
    removed = _removed_messages(messages, boundary, latest_user)
    index = (
        _removed_messages_index(removed, recall_name)
        if removed and recall_name is not None
        else None
    )
    if index is not None:
        retained.append(SystemMessage(content=index))
    # A retained question keeps no context messages.
    if latest_user is not None and latest_user < boundary:
        retained.append(messages[latest_user])
    return retained + messages[boundary:]


def history_boundaries(
    messages: list[Message], *, input_start: int | None = None
) -> list[int]:
    """Preserve tool exchanges, input context and unanswered input from
    input_start onward.

    Without a run boundary, retain the whole trailing unanswered input group.
    """
    boundaries: list[int] = []
    pending: set[str] = set()
    unanswered_input_start: int | None = None
    for index, message in enumerate(messages):
        if isinstance(message, AssistantMessage):
            unanswered_input_start = None
            pending = {
                call.id for call in message.tool_calls
            } & completed_tool_call_ids(messages, index)
        elif isinstance(message, ToolResultMessage):
            pending.discard(message.tool_call_id)
        elif (
            isinstance(message, UserMessage)
            and unanswered_input_start is None
            and (input_start is None or index >= input_start)
        ):
            unanswered_input_start = index
        if not pending and not (
            index + 1 < len(messages) and is_input_context(messages[index + 1])
        ):
            boundaries.append(index + 1)
    if unanswered_input_start is not None:
        return [end for end in boundaries if end <= unanswered_input_start]
    return boundaries


class _SummaryInput:
    def __init__(self, messages: list[Message]) -> None:
        self.messages = iter(messages)
        self.message: Message | None = None
        self.tokens: list[int] = []
        self.offset = 0
        self._advance()

    def _advance(self) -> None:
        self.message = next(self.messages, None)
        self.offset = 0
        if self.message is None:
            self.tokens = []
            return
        text = self.message.text
        metadata = self.message.metadata
        if (
            isinstance(metadata, CompactionMetadata)
            and metadata.compaction_text is not None
        ):
            text = metadata.compaction_text
        if isinstance(self.message, AssistantMessage):
            text += "\n" + "\n".join(
                call.model_dump_json() for call in self.message.tool_calls
            )
        self.tokens = _encoder().encode(text, disallowed_special=())

    def take(self, available: int) -> str:
        parts: list[str] = []
        while self.message is not None:
            source = self.message.role.value
            if isinstance(self.message, ToolResultMessage):
                source += f" {self.message.tool_name} ({self.message.tool_call_id})"
            header = f"{source} [continued]:\n" if self.offset else f"{source}:\n"
            available -= count_tokens(header) + 2
            if available <= 0:
                break
            end = min(len(self.tokens), self.offset + available)
            # A token boundary can split a UTF-8 character.
            while (text := _strict_decode(self.tokens[self.offset : end])) is None:
                end -= 1
            if end == self.offset and self.tokens:
                break
            parts.append(header + text)
            available -= end - self.offset
            self.offset = end
            if self.offset == len(self.tokens):
                self._advance()
        return "\n\n".join(parts)


def _summary_text(response: AssistantMessage) -> str:
    """The reply's text, or "" when it calls tools or failed."""
    if response.tool_calls or response.stop_reason in {"error", "aborted"}:
        return ""
    return response.text.strip()


def _summarize_from_step_request(
    model: LLM,
    step_request: GenerationRequest,
    summarized: list[Message],
    budget: ContextBudget,
    generation_context: GenerationContext,
    token_counter: Callable[[str], int],
    deadline: float,
) -> str:
    """Ask for the summary with the cacheable prefix of the step's request
    and one instruction message, so the provider reads the cached prefix.

    Return "" when that request cannot give a usable summary. The request
    leaves out the uncached tail, such as request-only context and reminders.
    The step's options stay unchanged: tool choice and thinking settings,
    including a thinking budget derived from max_tokens, are part of the
    cache key.
    """
    prefix = step_request.messages[: cacheable_message_count(step_request.messages)]
    request = step_request.model_copy(
        update={
            "messages": [
                *prefix,
                UserMessage(
                    content=AGENT_COMPACTION_PROMPT.format(
                        summary_tokens=budget.summary
                    )
                ),
            ]
        }
    )
    # Assembly can rebuild user messages, but keeps model output identities,
    # so the prefix must hold the last summarized output and as many messages
    # after it as the summarized range has.
    last_output = _last_output(summarized)
    prefix_output = (
        next(
            (
                index
                for index, message in enumerate(prefix)
                if message.id == summarized[last_output].id
            ),
            None,
        )
        if last_output is not None and summarized[last_output].id is not None
        else None
    )
    last_user = max(
        (
            index
            for index, message in enumerate(step_request.messages)
            if isinstance(message, UserMessage)
        ),
        default=-1,
    )
    config = model.config
    if (
        last_output is None
        or prefix_output is None
        or len(prefix) - prefix_output < len(summarized) - last_output
        or step_request.options.tool_choice
        not in (ToolChoiceOptions.AUTO, ToolChoiceOptions.NONE)
        or step_request.options.structured_response_format is not None
        # Budget-thinking Claude drops the thinking of the current tool loop
        # when a user message follows it. The step request has none after
        # that thinking, so the cache misses from there. A final answer that
        # ends the request was never sent, so dropping its thinking changes
        # no cached bytes.
        or (
            any(
                isinstance(message, AssistantMessage) and message.thinking_blocks
                for message in step_request.messages[last_user + 1 : -1]
            )
            and resolve_reasoning_param_style(
                config.model_provider,
                model_identity_names(
                    config.model_name, config.deployment_name, config.base_model
                ),
                resolve_api_surface(config.model_provider, config.custom_config),
            )
            is ReasoningParamStyle.ANTHROPIC_BUDGET
        )
        # budget.summary is headroom; the reply length follows the step's
        # max_tokens.
        or request_tokens(request, token_counter) + budget.summary > budget.input_limit
    ):
        return ""
    if generation_context.cancellation:
        generation_context.cancellation.check()
    try:
        response = model.invoke(
            request,
            generation_context.model_copy(
                update={
                    "flow": LLMFlow.CHAT_HISTORY_SUMMARIZATION,
                    "total_timeout_s": deadline - monotonic(),
                }
            ),
        )
    except Exception:
        logger.warning(
            "Cached-prefix summary failed; summarizing in batches", exc_info=True
        )
        return ""
    if response.usage is not None and response.usage.prompt_tokens:
        logger.info(
            "Cached-prefix summary read %d of %d prompt tokens from the cache (ratio %.2f)",
            response.usage.cache_read_input_tokens,
            response.usage.prompt_tokens,
            response.usage.cache_read_input_tokens / response.usage.prompt_tokens,
        )
    summary = _summary_text(response)
    if (
        not summary
        or response.stop_reason in {"length", "max_tokens"}
        or token_counter(summary) > budget.summary * SUMMARY_LENGTH_TOLERANCE
    ):
        logger.warning(
            "Cached-prefix summary is unusable (stop reason %s, %d tool calls, %d characters); summarizing in batches",
            response.stop_reason,
            len(response.tool_calls),
            len(summary),
        )
        return ""
    return summary


def _summarize_in_batches(
    model: LLM,
    messages: list[Message],
    summary: str,
    budget: ContextBudget,
    generation_context: GenerationContext,
    token_counter: Callable[[str], int],
    deadline: float,
) -> str:
    """Fold transcript batches of `messages` into `summary` with requests that
    share no prefix with the agent's requests."""
    system_prompt = AGENT_COMPACTION_BATCH_PROMPT.format(summary_tokens=budget.summary)
    input_budget = budget.input_limit - budget.summary - token_counter(system_prompt)
    if input_budget <= 0:
        raise ContextLimitError("The model input limit is too small for a summary")
    source = _SummaryInput(messages)
    for _ in range(MAX_SUMMARY_BATCHES):
        if source.message is None:
            break
        available = (
            input_budget
            - token_counter(summary)
            - MESSAGE_OVERHEAD_TOKENS
            - token_counter("Previous summary:\n\nHistory:\n")
        )
        if available <= 0:
            raise ContextLimitError("The summary leaves no room for history")
        batch = source.take(available)
        if not batch:
            raise ContextLimitError(
                "A summary source label exceeds the available input"
            )
        if generation_context.cancellation:
            generation_context.cancellation.check()
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ContextLimitError("Compaction exceeded its time budget")
        response = model.invoke(
            GenerationRequest(
                system_prompt=system_prompt,
                messages=[
                    UserMessage(
                        content=f"Previous summary:\n{summary}\n\nHistory:\n{batch}"
                    )
                ],
                options=GenerationOptions(
                    max_tokens=budget.summary,
                    tool_choice=ToolChoiceOptions.NONE,
                    reasoning_effort=ReasoningEffort.OFF,
                ),
            ),
            generation_context.model_copy(
                update={
                    "flow": LLMFlow.CHAT_HISTORY_SUMMARIZATION,
                    "total_timeout_s": remaining,
                }
            ),
        )
        summary = _summary_text(response)
        if not summary:
            raise ContextLimitError("The model did not produce a usable summary")
    if source.message is not None:
        raise ContextLimitError("History exceeds the bounded summary workload")
    return summary


def compaction_range(
    history: list[Message],
    previous: CompactionCheckpoint | None,
    budget: ContextBudget,
    token_counter: Callable[[str], int],
    *,
    input_start: int | None = None,
) -> tuple[int, int]:
    """The start and end of the history that compaction summarizes: after
    the previous checkpoint, through the last eligible boundary that keeps a
    tail within `budget.recent`."""
    start = (
        checkpoint_boundary(history, previous, input_start=input_start)
        if previous
        else 0
    )
    boundaries = [
        end
        for end in history_boundaries(history, input_start=input_start)
        if end > start
    ]
    if not boundaries:
        raise ContextLimitError("No completed history is available for compaction")
    cutoff = boundaries[-1]
    tail_tokens = 0
    tail_end = len(history)
    for end in reversed(boundaries):
        tail_tokens += sum(
            message_tokens(message, token_counter) for message in history[end:tail_end]
        )
        tail_end = end
        if tail_tokens > budget.recent:
            break
        cutoff = end
    eligible_cutoff: int | None = None
    for end in reversed(boundaries):
        if end > cutoff:
            continue
        metadata = history[end - 1].metadata
        if (
            isinstance(metadata, CompactionMetadata)
            and not metadata.allow_compaction_cutoff
        ):
            continue
        eligible_cutoff = end
        break
    if eligible_cutoff is None:
        raise ContextLimitError(
            "No eligible history boundary is available for compaction"
        )
    cutoff = eligible_cutoff
    return start, cutoff


def _last_output(messages: Sequence[Message]) -> int | None:
    """The index of the last model output in `messages`. Assembly can
    rebuild user messages, but keeps model output identities, so a
    cache-reading summary anchors its prefix check here."""
    return next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if isinstance(messages[index], (AssistantMessage, ToolResultMessage))
        ),
        None,
    )


def cached_summary_source_tokens(
    history: list[Message],
    previous: CompactionCheckpoint | None,
    budget: ContextBudget,
    token_counter: Callable[[str], int],
) -> int | None:
    """The tokens that a summary from `compact_history` would replace, with
    a cache-reading request after the history's final message: the range it
    summarizes and the previous summary. None when nothing can be compacted
    or the range holds no model output for that request to anchor on."""
    try:
        start, cutoff = compaction_range(history, previous, budget, token_counter)
    except (ContextLimitError, CheckpointMismatchError):
        return None
    summarized = history[start:cutoff]
    last_output = _last_output(summarized)
    if last_output is None or summarized[last_output].id is None:
        return None
    return sum(message_tokens(message, token_counter) for message in summarized) + (
        token_counter(previous.summary) if previous is not None else 0
    )


def compact_history(
    model: LLM,
    history: list[Message],
    previous: CompactionCheckpoint | None,
    generation_context: GenerationContext,
    token_counter: Callable[[str], int] = count_tokens,
    *,
    input_start: int | None = None,
    step_request: GenerationRequest | None = None,
    batch_fallback: bool = True,
    recall_name: str | None = None,
) -> CompactionCheckpoint:
    """Summarize history through the selected cutoff.

    `step_request` is the request the step would send. The summary first
    extends its cacheable prefix, so the provider reads the cache. When that
    request does not apply or gives no usable summary, the history is
    summarized in batches, or, without `batch_fallback`, ContextLimitError
    is raised.
    """
    budget = context_budget(model)
    start, cutoff = compaction_range(
        history, previous, budget, token_counter, input_start=input_start
    )
    cutoff_message_id = history[cutoff - 1].id
    if cutoff_message_id is None:
        raise ContextLimitError("Compaction source message has no identity")
    deadline = monotonic() + min(
        generation_context.total_timeout_s or SUMMARY_TIMEOUT_SECONDS,
        SUMMARY_TIMEOUT_SECONDS,
    )

    def context_tokens(checkpoint: CompactionCheckpoint | None) -> int:
        return sum(
            message_tokens(message, token_counter)
            for message in working_messages(
                history, checkpoint, input_start=input_start, recall_name=recall_name
            )
        )

    before = context_tokens(previous)
    checkpoint = CompactionCheckpoint(
        summary=_summarize_from_step_request(
            model,
            step_request,
            history[start:cutoff],
            budget,
            generation_context,
            token_counter,
            deadline,
        )
        if step_request is not None
        else "",
        covered_through_message_id=cutoff_message_id,
    )
    if checkpoint.summary and context_tokens(checkpoint) >= before:
        logger.warning(
            "Cached-prefix summary does not reduce the context; summarizing in batches"
        )
    elif checkpoint.summary:
        return checkpoint
    if not batch_fallback:
        raise ContextLimitError("The cached-prefix summary is unavailable")
    checkpoint = CompactionCheckpoint(
        summary=_summarize_in_batches(
            model,
            history[start:cutoff],
            previous.summary if previous else "",
            budget,
            generation_context,
            token_counter,
            deadline,
        ),
        covered_through_message_id=cutoff_message_id,
    )
    if context_tokens(checkpoint) >= before:
        raise ContextLimitError("Compaction did not reduce the model context")
    return checkpoint
