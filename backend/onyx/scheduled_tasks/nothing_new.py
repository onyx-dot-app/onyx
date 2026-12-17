"""The record that the agent of a scheduled run found nothing new in one
response of the run's chat (`NothingNewTool`). The run sync reads it when the
response ends the run, and then ends the run NOTHING_NEW.

The record is keyed by the response, so a later response of the run, such as
the follow-up after a Connect answer, that reports something is not quiet. It
is in the cache: a lost record ends the run SUCCEEDED, which shows the run to
the owner."""

from uuid import UUID

from onyx.cache.factory import get_cache_backend

# Longer than a run stays in flight: a run that waits for approval ends 24
# hours after its last approval request.
_RECORD_TTL_SECONDS = 7 * 24 * 60 * 60


def _key(chat_session_id: UUID, response_id: int) -> str:
    return f"scheduled_run_nothing_new:{chat_session_id}:{response_id}"


def record_nothing_new(chat_session_id: UUID, response_id: int) -> None:
    get_cache_backend().set(
        _key(chat_session_id, response_id), 1, ex=_RECORD_TTL_SECONDS
    )


def reported_nothing_new(chat_session_id: UUID, response_id: int) -> bool:
    return get_cache_backend().exists(_key(chat_session_id, response_id))
