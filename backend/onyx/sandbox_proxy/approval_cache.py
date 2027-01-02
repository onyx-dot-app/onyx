"""Ephemeral cache signals for the approval rendezvous.

The Postgres `action_approval` row is the source of truth for a decision;
the signals here are best-effort over `CacheBackend`. Two lists:

* `approval:announce:{command_id}` — proxy RPUSHes after committing the
  row; the call that waits on the chat VM command BLPOPs to show the card.
* `approval:wake:{approval_id}` — api-server RPUSHes when a decision is
  recorded; the parked proxy BLPOPs to wake before the wait timeout.

A command that a chat runs in its VM also uses six more keys. These keys live only in the cache, with no row: a
command grant must end with its command, and the ended mark that ends it is
cache-only too. A lost grant only asks the user again.

* `approval:command:{command_id}:foreground` — the chat session of a command
  that a call of the chat's run waits on. The call sets and renews it; the
  proxy holds an Ask request of the command only while it is set.
* `approval:command:{command_id}:grant:{chat_session_id}:{integration_id}:{action}`
  — one key per action that the user of the chat approved for the rest of the
  command. Plain keys, not a set, so the TTL applies on every cache
  backend. The harness drops them when it sees the command end
  (`drop_command_grants`).
* `approval:command:{command_id}:granted` — set before the first grant of the
  command, so the drop scans for grant keys only when the command has one.
* `approval:command:{command_id}:secret` — the chat and secret that the API
  server gave the command. The proxy takes a tag only with them, so a process
  cannot claim another chat. Kept for the command deadline, not dropped at the end.
* `approval:command:{command_id}:agent` — the agent whose call started the
  command. The proxy applies that agent's policies to the command's app
  requests, and refuses them when the key is missing. A separate key, so a
  proxy that does not know it still reads the secret key. Same lifetime as
  the secret key.
* `approval:command:{command_id}:ended` — set by `drop_command_grants` before
  it drops the grants. A grant saved after the drop sees it and removes
  itself, so a late save cannot restore a grant of an ended command. A grant
  check reads it too, so a grant the drop has not removed yet covers nothing.
"""

import asyncio
import hmac
import time
from collections.abc import Iterable
from uuid import UUID

from onyx.cache.interface import CACHE_TRANSIENT_ERRORS, CacheBackend
from onyx.db.enums import ApprovalDecision, IntegrationKind
from onyx.integrations.policy import always_asks
from onyx.sandbox_proxy.matching import ActionLike, action_identity, asked_actions
from onyx.utils.logger import setup_logger

logger = setup_logger()

# Only need to outlive the gap between RPUSH and the consumer's BLPOP.
ANNOUNCE_TTL_S = 60
WAKE_TTL_S = 30

# The call that waits on a command renews the key each second; a lost API
# process leaves it for this long.
COMMAND_FOREGROUND_TTL_S = 60
# Only for a command end that nobody reads: the harness drops the grants of a
# command when it sees the command end. The TTL matches the VM's command
# deadline, so a grant covers the command while it runs.
COMMAND_GRANT_TTL_S = 4 * 60 * 60


def announce_key(session_id: UUID) -> str:
    return f"approval:announce:{session_id}"


def _wake_key(approval_id: UUID) -> str:
    return f"approval:wake:{approval_id}"


def announce_approval(approval_id: UUID, session_id: UUID, cache: CacheBackend) -> None:
    cache.rpush(announce_key(session_id), str(approval_id))
    cache.expire(announce_key(session_id), ANNOUNCE_TTL_S)


async def wait_for_wake(
    approval_id: UUID, timeout_s: int, cache: CacheBackend
) -> ApprovalDecision | None:
    """Block for a decision. `None` on timeout/unparseable payload (caller re-reads the row)."""
    if timeout_s <= 0:
        return None

    deadline = time.monotonic() + timeout_s
    while True:
        remaining_s = deadline - time.monotonic()
        if remaining_s <= 0:
            return None

        # `asyncio.to_thread` cannot cancel an in-flight BLPOP, so keep each
        # blocking call short even when the overall wait is configured higher.
        result = await asyncio.to_thread(cache.blpop, [_wake_key(approval_id)], 1)
        if result is None:
            continue

        _key, value = result
        if isinstance(value, bytes):
            value = value.decode()
        try:
            return ApprovalDecision(value)
        except ValueError:
            return None


def send_wake(
    approval_id: UUID, decision: ApprovalDecision, cache: CacheBackend
) -> None:
    """Wake the parked proxy. A miss just means it waits out the wait timeout."""
    cache.rpush(_wake_key(approval_id), decision.value)
    cache.expire(_wake_key(approval_id), WAKE_TTL_S)


def send_wakes(
    approval_ids: Iterable[UUID], decision: ApprovalDecision, cache: CacheBackend
) -> None:
    """Wake each parked proxy. A failed wake leaves only that proxy to its
    wait timeout."""
    for approval_id in approval_ids:
        try:
            send_wake(approval_id, decision, cache)
        except CACHE_TRANSIENT_ERRORS as error:
            logger.warning(
                "approval_wake_failed approval_id=%s error=%r", approval_id, error
            )


def _command_foreground_key(command_id: UUID) -> str:
    return f"approval:command:{command_id}:foreground"


def _command_grant_prefix(command_id: UUID) -> str:
    return f"approval:command:{command_id}:grant:"


def _command_ended_key(command_id: UUID) -> str:
    return f"approval:command:{command_id}:ended"


def _command_granted_key(command_id: UUID) -> str:
    return f"approval:command:{command_id}:granted"


def _command_grant_key(
    command_id: UUID, chat_session_id: UUID, integration_id: int, action: str
) -> str:
    return (
        f"{_command_grant_prefix(command_id)}"
        f"{chat_session_id}:{integration_id}:{action}"
    )


def _command_secret_key(command_id: UUID) -> str:
    return f"approval:command:{command_id}:secret"


def _command_agent_key(command_id: UUID) -> str:
    return f"approval:command:{command_id}:agent"


def register_command(
    command_id: UUID,
    chat_session_id: UUID,
    secret: str,
    agent_id: int | None,
    cache: CacheBackend,
) -> None:
    """`agent_id` None: a command of no agent, whose app requests the proxy
    refuses."""
    if agent_id is not None:
        cache.set(_command_agent_key(command_id), str(agent_id), ex=COMMAND_GRANT_TTL_S)
    cache.set(
        _command_secret_key(command_id),
        f"{chat_session_id}:{secret}",
        ex=COMMAND_GRANT_TTL_S,
    )


def command_agent(command_id: UUID, cache: CacheBackend) -> int | None:
    """The agent that started the command, or None when the command has no
    agent key."""
    value = cache.get(_command_agent_key(command_id))
    return None if value is None else int(value)


def command_is_registered(
    command_id: UUID, chat_session_id: UUID, secret: str, cache: CacheBackend
) -> bool:
    value = cache.get(_command_secret_key(command_id))
    return value is not None and hmac.compare_digest(
        value, f"{chat_session_id}:{secret}".encode()
    )


def mark_command_foreground(
    command_id: UUID, chat_session_id: UUID, cache: CacheBackend
) -> None:
    """Set or renew the mark of a command that a call waits on."""
    cache.set(
        _command_foreground_key(command_id),
        str(chat_session_id),
        ex=COMMAND_FOREGROUND_TTL_S,
    )


def clear_command_foreground(command_id: UUID, cache: CacheBackend) -> None:
    cache.delete(_command_foreground_key(command_id))


def command_in_foreground(
    command_id: UUID, chat_session_id: UUID, cache: CacheBackend
) -> bool:
    """Whether a call of `chat_session_id` waits on the command now."""
    value = cache.get(_command_foreground_key(command_id))
    return value is not None and value.decode() == str(chat_session_id)


def command_grant_actions(actions: Iterable[ActionLike]) -> list[str]:
    """The actions (``action_identity``) that approving a request for the
    rest of its command covers: its Ask actions. None when one of its actions
    could always ask: the row has no integration kind, so this takes the
    strict API rule."""
    asked = asked_actions(actions)
    if any(always_asks(IntegrationKind.API, action.action_type) for action in asked):
        return []
    return sorted({action_identity(action) for action in asked})


def grant_command_actions(
    command_id: UUID,
    chat_session_id: UUID,
    integration_id: int,
    actions: Iterable[str],
    cache: CacheBackend,
) -> None:
    keys = {
        _command_grant_key(command_id, chat_session_id, integration_id, action)
        for action in actions
    }
    cache.set(_command_granted_key(command_id), b"1", ex=COMMAND_GRANT_TTL_S)
    for key in keys:
        cache.set(key, b"1", ex=COMMAND_GRANT_TTL_S)
    # Write, then check: either the drop sees these grants or this sees its
    # mark (`drop_command_grants`).
    if cache.exists(_command_ended_key(command_id)):
        for key in keys:
            cache.delete(key)


def command_grants_cover(
    command_id: UUID,
    chat_session_id: UUID,
    integration_id: int,
    actions: Iterable[str],
    cache: CacheBackend,
) -> bool:
    """Whether the user of the chat approved every one of `actions`
    (non-empty) for the rest of the command. The ended mark wins over grants
    that its drop has not removed yet."""
    keys = {
        _command_grant_key(command_id, chat_session_id, integration_id, action)
        for action in actions
    }
    return (
        bool(keys)
        and cache.exists_many(keys | {_command_ended_key(command_id)}) == keys
    )


def drop_command_grants(command_id: UUID, cache: CacheBackend) -> None:
    """The command ended: a process that it left running gets no grant.
    The mark comes first, so a grant saved during the drop removes itself.
    A command without a grant skips the scan of its grant keys."""
    cache.set(_command_ended_key(command_id), b"1", ex=COMMAND_GRANT_TTL_S)
    if cache.exists(_command_granted_key(command_id)):
        cache.delete_prefix(_command_grant_prefix(command_id))


def end_announcement_wait(session_id: UUID, cache: CacheBackend) -> None:
    """Return a `pop_announcement` that waits now, or the next one, at once."""
    cache.rpush(announce_key(session_id), "end")
    cache.expire(announce_key(session_id), ANNOUNCE_TTL_S)


def pop_announcement(
    session_id: UUID, timeout_s: int, cache: CacheBackend
) -> UUID | None:
    """Synchronous BLPOP; runs in a producer thread feeding the chat-stream merge queue."""
    result = cache.blpop([announce_key(session_id)], timeout_s)
    if result is None:
        return None
    _key, value = result
    if isinstance(value, bytes):
        value = value.decode()
    try:
        return UUID(value)
    except ValueError:
        return None
