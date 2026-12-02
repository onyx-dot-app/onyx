"""Compact a chat shortly before its prompt cache entry expires, when that
costs less than the cache write that the next turn saves.

A turn that ends on a model with a known cache lifetime adds a marker to one
shared set; a beat task drains the set and sends each due chat to a
compaction task (`background/celery/tasks/chat_compaction`).

A user who returns during compaction gets no saving on that turn, which
starts without the summary. A later turn on the branch loads the summary of
its nearest ancestor (find_summary_for_ancestry), so a newer summary wins and
a branch that forks before the response, such as a regenerated answer, never
sees this one.
"""

from collections.abc import Iterable
from contextlib import nullcontext
from functools import partial

from onyx.agents.compaction import (
    cached_summary_source_tokens,
    context_budget,
    count_tokens,
)
from onyx.agents.models import ContextBudget, RunStatus
from onyx.agents.runtime import Run
from onyx.cache.factory import get_shared_cache_backend
from onyx.chat.models import (
    CacheExpiryMarker,
    ChatResponseOutcome,
    ChatTurnSetup,
    PersistenceStatus,
)
from onyx.configs.app_configs import DISABLE_VECTOR_DB
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.llm.cost import compute_cost_cents
from onyx.llm.interfaces import LLM, LLMConfig
from onyx.llm.model_request import prompt_cache_digest
from onyx.llm.models import Usage
from onyx.llm.prompt_cache.providers.factory import get_provider_adapter
from onyx.server.query_and_chat.models import MessageOrigin
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

CACHE_EXPIRY_MARKERS_KEY = "chat_cache_expiry_markers"
# The drain runs every 30 s and a compaction needs up to about a minute to
# start and rebuild its request, so a 300 s entry gets 90 s; longer lifetimes
# keep the proportion.
EXPIRY_MARGIN_RATIO = 0.3


def compaction_before_expiry_pays(
    config: LLMConfig, usage: Usage, budget: ContextBudget, summarized_tokens: int
) -> bool:
    """Whether compacting now costs at most half of the cache write that it
    saves the next turn.

    The cached prefix H is what the turn's last request read or wrote. The
    compaction reads H and writes the summary S and its reasoning, estimated
    by the last request's output. The next turn then writes S instead of the
    `summarized_tokens` that the summary replaces. A model without cache
    prices never qualifies.
    """
    cached = usage.cache_read_input_tokens + usage.cache_creation_input_tokens
    saved = summarized_tokens - budget.summary
    if saved <= 0:
        return False
    # Only an admin price override, keyed by the saved model configuration,
    # needs a database session.
    with (
        get_session_with_current_tenant()
        if config.model_configuration_id is not None
        else nullcontext()
    ) as db_session:

        def cents(
            prompt: int, completion: int, *, read: int = 0, write: int = 0
        ) -> float:
            return sum(
                compute_cost_cents(
                    config.model_name,
                    config.model_provider,
                    prompt,
                    completion,
                    cache_read_tokens=read,
                    cache_creation_tokens=write,
                    db_session=db_session,
                    model_configuration_id=config.model_configuration_id,
                )
            )

        rewrite = cents(saved, 0, write=saved)
        # An unpriced model costs nothing to rewrite; stop before a second
        # lookup logs its missing price again.
        if rewrite <= 0:
            return False
        compaction = cents(
            cached, budget.summary + usage.completion_tokens, read=cached
        )
    return rewrite >= 2 * compaction


def schedule_compaction_before_expiry(
    setup: ChatTurnSetup,
    llm: LLM,
    outcome: ChatResponseOutcome,
    run: Run | None,
) -> None:
    """Mark the chat for compaction before the cache entry of its response's
    last request expires, when the response completed and saved and
    compaction pays. A failure is logged, never raised.

    The compaction rebuilds the next turn as the server starts one, so only a
    turn that the server starts with the question tool qualifies: one model,
    no deep research, no bot or incognito chat. A deployment
    without Celery has no drain, so it records nothing.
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
        budget = context_budget(llm)
        # The summary replaces at most the cached prefix: a turn that does not
        # pay even then needs no cutoff.
        if not compaction_before_expiry_pays(
            llm.config,
            usage,
            budget,
            usage.cache_read_input_tokens + usage.cache_creation_input_tokens,
        ):
            return
        # The cutoff that compaction picks on the next turn's history. Its
        # tokens are cl100k counts, which run below Claude's own counts for the
        # cached prefix and the prices, so the saved write is underestimated.
        conversation = run.conversation()
        summarized = cached_summary_source_tokens(
            conversation.messages,
            conversation.checkpoint,
            budget,
            partial(count_tokens, cached_counts=run.token_counts),
        )
        if summarized is None or not compaction_before_expiry_pays(
            llm.config, usage, budget, summarized
        ):
            return
        get_shared_cache_backend().set_add(
            CACHE_EXPIRY_MARKERS_KEY,
            CacheExpiryMarker(
                tenant_id=get_current_tenant_id(),
                chat_session_id=setup.chat_session_id,
                response_id=int(record.run_id),
                started_at=int(run.last_request_started_at),
                lifetime_seconds=lifetime,
                request_digest=prompt_cache_digest(run.last_request, llm.config),
            ).member(),
        )
    except Exception:
        logger.exception("Could not schedule compaction before the cache expires")


def triage_expiry_markers(
    markers: Iterable[CacheExpiryMarker], now: float
) -> tuple[list[CacheExpiryMarker], list[CacheExpiryMarker]]:
    """The markers due for compaction, then the expired ones. Markers that
    are not due yet are in neither list."""
    due: list[CacheExpiryMarker] = []
    expired: list[CacheExpiryMarker] = []
    for marker in markers:
        if now >= marker.deadline:
            expired.append(marker)
        elif now >= marker.deadline - marker.lifetime_seconds * EXPIRY_MARGIN_RATIO:
            due.append(marker)
    return due, expired
