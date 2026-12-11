"""The playground's limit on outbound action calls: MCP tools, custom API
(OpenAPI and GraphQL) actions and catalog app actions the AI calls."""

import time

from onyx.cache.factory import get_cache_backend
from onyx.cache.interface import CACHE_TRANSIENT_ERRORS
from onyx.tools.models import ToolCallException
from onyx.utils.logger import setup_logger
from shared_configs.configs import IS_PLAYGROUND, PLAYGROUND_ACTION_CALLS_PER_MINUTE

logger = setup_logger()

# Calls one tenant may make in a minute. None: no limit.
ACTION_CALLS_PER_MINUTE: int | None = (
    PLAYGROUND_ACTION_CALLS_PER_MINUTE if IS_PLAYGROUND else None
)
_WINDOW_SECONDS = 60
# Kept short: a stalled cache must not hold up the call it lets through.
_CACHE_TIMEOUT_S = 1.0
_KEY_PREFIX = "action_calls:"


def count_action_call() -> None:
    """Count one action call for the current tenant in this minute, and
    refuse it, before it is sent, past the limit. Each clock minute counts
    on its own. A cache outage lets the call through; any other error
    surfaces."""
    if ACTION_CALLS_PER_MINUTE is None:
        return
    minute = int(time.time() // _WINDOW_SECONDS)
    try:
        calls = get_cache_backend(operation_timeout_s=_CACHE_TIMEOUT_S).incr(
            f"{_KEY_PREFIX}{minute}", ex=2 * _WINDOW_SECONDS
        )
    except CACHE_TRANSIENT_ERRORS:
        logger.warning(
            "Could not count an action call; letting it through", exc_info=True
        )
        return
    if calls > ACTION_CALLS_PER_MINUTE:
        raise ToolCallException(
            message=f"Playground action call limit reached ({calls} this minute)",
            llm_facing_message=(
                "This action was not run: the playground lets a team make "
                f"{ACTION_CALLS_PER_MINUTE} action calls a minute, and that is "
                "used up. Tell the user this is a playground limit that their "
                "own Onyx does not have, that they can try again in a minute or "
                "talk to sales to raise it, and do not call actions again this "
                "minute."
            ),
        )
