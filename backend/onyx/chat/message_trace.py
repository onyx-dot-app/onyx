"""The trace of each user message, kept in the cache while its work runs.

The work that answers a message can run in turns on different pods: the turn
that answers the message, then turns that resume its parked response, answer
its agents' results, or host its agents. The first turn makes the message's
trace ID and keeps it for each response that it reserves. Each later turn
reads it from the response that it continues, records a trace that continues
it (`Trace.root_trace_id`) and keeps it for its own responses, so exporters
show one trace for the message.
"""

from collections.abc import Iterable
from uuid import UUID

from onyx.cache.factory import get_cache_backend

# Work that continues a message after a longer wait, such as a long parked
# approval, starts a new trace.
MESSAGE_TRACE_TTL_SECONDS = 60 * 60


def _key(chat_session_id: UUID, response_id: int) -> str:
    return f"chat_message_trace:{chat_session_id}:{response_id}"


def keep_message_trace(
    chat_session_id: UUID, response_ids: Iterable[int], trace_id: str
) -> None:
    cache = get_cache_backend()
    for response_id in response_ids:
        cache.set(
            _key(chat_session_id, response_id),
            trace_id,
            ex=MESSAGE_TRACE_TTL_SECONDS,
        )


def read_message_trace(chat_session_id: UUID, response_id: int) -> str | None:
    """The trace of the message whose work the response is; None when the
    work has not run for MESSAGE_TRACE_TTL_SECONDS."""
    cached = get_cache_backend().get(_key(chat_session_id, response_id))
    return cached.decode() if cached is not None else None
