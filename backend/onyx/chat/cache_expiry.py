"""Compact a chat shortly before its prompt cache entry expires, when that
costs at most half of what the next turn saves.

A turn that ends on a model with a known cache lifetime sends a delayed
compaction task (`background/celery/tasks/chat_compaction`) that runs shortly
before the entry expires and rechecks the chat when it starts.

A user who returns during compaction gets no saving on that turn, which
starts without the summary. A later turn on the branch loads the summary of
its nearest ancestor (find_summary_for_ancestry), so a newer summary wins and
a branch that forks before the response, such as a regenerated answer, never
sees this one.
"""

import time
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from datetime import UTC, datetime
from functools import partial

from sqlalchemy.orm import Session

from onyx.agents.compaction import (
    PROVIDER_TOKEN_SCALE_RANGE,
    SUMMARY_LENGTH_TOLERANCE,
    cached_summary_source_tokens,
    context_budget,
    count_tokens,
    is_input_context,
    message_tokens,
    request_tokens,
)
from onyx.agents.models import ContextBudget, RunStatus
from onyx.agents.runtime import Run
from onyx.chat.models import ChatResponseOutcome, ChatTurnSetup, PersistenceStatus
from onyx.chat.prompt_formatting import prompt_metadata
from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.configs.constants import OnyxCeleryPriority, OnyxCeleryQueues, OnyxCeleryTask
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.llm.cost import compute_cost_cents
from onyx.llm.interfaces import LLM, LLMConfig
from onyx.llm.model_request import prompt_cache_digest
from onyx.llm.models import Message, Usage, UserMessage
from onyx.llm.prompt_cache.providers.factory import get_provider_adapter
from onyx.prompts.compression_prompts import AGENT_COMPACTION_PROMPT
from onyx.server.query_and_chat.models import MessageOrigin
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

# The compaction starts this long before the entry expires: a task needs up to
# about a minute to start and rebuild the next turn's request.
COMPACTION_LEAD_SECONDS = 60


def request_cost_cents(
    config: LLMConfig,
    prompt: int,
    completion: int,
    *,
    read: int = 0,
    write: int = 0,
    db_session: Session | None = None,
) -> float:
    """The cost of one request on the model, long-context price tiers
    included. `read` and `write` are the cached parts of `prompt`. Without
    `db_session`, an admin price override does not apply."""
    return sum(
        compute_cost_cents(
            config.model_name,
            config.model_provider,
            prompt,
            completion,
            cache_read_tokens=read,
            cache_creation_tokens=write,
            db_session=db_session,
            served_model=config.catalog_model,
            model_configuration_id=config.model_configuration_id,
        )
    )


def provider_token_scale(run: Run, usage: Usage) -> float:
    """The provider's prompt tokens per counted token on the run's last
    request, or 1 when the ratio is outside PROVIDER_TOKEN_SCALE_RANGE."""
    if run.last_request is None or usage.prompt_tokens <= 0:
        return 1.0
    counted = request_tokens(
        run.last_request, partial(count_tokens, cached_counts=run.token_counts)
    )
    scale = usage.prompt_tokens / max(counted, 1)
    low, high = PROVIDER_TOKEN_SCALE_RANGE
    return scale if low <= scale <= high else 1.0


def follow_up_tokens(
    messages: Sequence[Message], token_counter: Callable[[str], int]
) -> int:
    """The estimated counted size of what the next turn adds to the
    request: a user message the size of this turn's question, and a new
    reminder the size of this turn's last one."""
    question = reminder = 0
    for message in reversed(messages):
        if not isinstance(message, UserMessage) or is_input_context(message):
            continue
        if prompt_metadata(message).is_reminder:
            reminder = reminder or message_tokens(message, token_counter)
        elif not question:
            question = message_tokens(message, token_counter)
    return question + reminder


def compaction_before_expiry_pays(
    config: LLMConfig,
    usage: Usage,
    budget: ContextBudget,
    summarized_tokens: int,
    *,
    token_scale: float = 1.0,
    instruction_tokens: int = 0,
    follow_up_tokens: int = 0,
) -> bool:
    """Whether compacting now costs at most half of what it saves the next
    turn. Counts are provider tokens; `token_scale` converts the counted
    `budget.summary`.

    The turn's last request had P prompt tokens, of which the cached prefix
    H was read or written, and its output O. The next turn's first request
    holds P, the answer, estimated by O, and the user's next message,
    estimated by `follow_up_tokens`: without compaction it writes H
    to the cache again; with it, the summary S, at the longest length that
    compaction accepts, replaces `summarized_tokens` of H. The compaction request holds the same history without the next
    message: it reads H, writes the rest of P and the answer, adds
    `instruction_tokens` uncached, and outputs S and its reasoning,
    estimated by O. Both next requests are
    priced in full, so a compacted request that falls below a long-context
    price tier saves the tier premium on all of its tokens. A model without
    cache prices never qualifies.
    """
    cached = usage.cache_read_input_tokens + usage.cache_creation_input_tokens
    # The longest summary that compaction accepts.
    summary = int(budget.summary * SUMMARY_LENGTH_TOLERANCE * token_scale)
    saved = summarized_tokens - summary
    if saved <= 0:
        return False
    output = usage.completion_tokens
    next_prompt = usage.prompt_tokens + output + follow_up_tokens
    # Only an admin price override, keyed by the saved model configuration,
    # needs a database session.
    with (
        get_session_with_current_tenant()
        if config.model_configuration_id is not None
        else nullcontext()
    ) as db_session:
        cents = partial(request_cost_cents, config, db_session=db_session)
        uncompacted = cents(next_prompt, output, write=cached)
        # An unpriced model costs nothing; stop before more lookups log its
        # missing price again.
        if uncompacted <= 0:
            return False
        rewrite = uncompacted - cents(
            next_prompt - saved, output, write=max(cached - saved, 0)
        )
        history = usage.prompt_tokens + output
        compaction = cents(
            history + instruction_tokens,
            summary + output,
            read=cached,
            write=max(history - cached, 0),
        )
    return rewrite >= 2 * compaction


def schedule_compaction_before_expiry(
    setup: ChatTurnSetup,
    llm: LLM,
    outcome: ChatResponseOutcome,
    run: Run | None,
) -> None:
    """Send a compaction of the chat that runs shortly before the cache entry
    of its response's last request expires, when the response completed and
    saved and compaction pays. A failure is logged, never raised.

    The compaction rebuilds the next turn as the server starts one, so only a
    turn that the server starts with the question tool qualifies: one model,
    no bot or incognito chat. A deployment without Celery
    workers sends nothing.
    """
    record = outcome.response.response
    if (
        DISABLE_VECTOR_DB
        or setup.incognito_record_mode is not None
        or not setup.question_tool
        or not setup.new_msg_req.accepts_follow_ups
        or setup.new_msg_req.origin
        in (MessageOrigin.SLACKBOT, MessageOrigin.DISCORDBOT)
        or outcome.persistence_status is not PersistenceStatus.SAVED
        or record is None
        or record.status is not RunStatus.COMPLETE
        or not record.steps
        or run is None
        or run.last_request is None
        or run.last_request_started_at is None
    ):
        return
    usage = record.steps[-1].message.usage
    if usage is None:
        return
    try:
        lifetime = get_provider_adapter(llm.config).cache_lifetime_seconds(llm.config)
        if lifetime is None:
            return
        scale = provider_token_scale(run, usage)
        counter = partial(count_tokens, cached_counts=run.token_counts)
        budget = context_budget(
            llm, prompt_tokens=usage.prompt_tokens, token_scale=scale
        )
        pays = partial(
            compaction_before_expiry_pays,
            llm.config,
            usage,
            budget,
            token_scale=scale,
            instruction_tokens=int(
                count_tokens(
                    AGENT_COMPACTION_PROMPT.format(summary_tokens=budget.summary)
                )
                * scale
            ),
            follow_up_tokens=int(
                follow_up_tokens(run.last_request.messages, counter) * scale
            ),
        )
        # The summary replaces at most the cached prefix: a turn that does not
        # pay even then needs no cutoff.
        if not pays(usage.cache_read_input_tokens + usage.cache_creation_input_tokens):
            return
        # The cutoff that compaction picks on the next turn's history, in
        # provider tokens.
        conversation = run.conversation()
        summarized = cached_summary_source_tokens(
            conversation.messages,
            conversation.checkpoint,
            budget,
            counter,
        )
        if summarized is None or not pays(int(summarized * scale)):
            return
        from onyx.background.celery.versioned_apps.client import app

        deadline = int(run.last_request_started_at) + lifetime
        app.send_task(
            OnyxCeleryTask.COMPACT_CHAT_BEFORE_CACHE_EXPIRY,
            kwargs={
                "tenant_id": get_current_tenant_id(),
                "chat_session_id": str(setup.chat_session_id),
                "response_id": int(record.run_id),
                "request_digest": prompt_cache_digest(run.last_request, llm.config),
                "deadline": deadline,
                "prompt_tokens": usage.prompt_tokens,
                "token_scale": scale,
            },
            queue=OnyxCeleryQueues.CHAT_COMPACTION,
            priority=OnyxCeleryPriority.MEDIUM,
            countdown=max(0, deadline - COMPACTION_LEAD_SECONDS - time.time()),
            # After the entry expires, the compaction no longer reads it.
            expires=datetime.fromtimestamp(deadline, UTC),
        )
    except Exception:
        logger.exception("Could not schedule compaction before the cache expires")
