"""Threads for sync routes that wait long for a model or another slow service.

Starlette runs every sync route on one thread pool. As many slow calls as the
pool has threads stop all other routes until a call ends. The routes here share
a second pool of the same size, so slow calls wait only for each other.
"""

from collections.abc import Callable, Coroutine
from functools import partial, wraps
from typing import Any, ParamSpec, TypeVar

from anyio import CapacityLimiter, to_thread

from onyx.configs.app_configs import API_SERVER_THREADPOOL_SIZE

P = ParamSpec("P")
T = TypeVar("T")

_ANYIO_DEFAULT_THREADS = 40
_slow_route_threads = CapacityLimiter(
    API_SERVER_THREADPOOL_SIZE
    if API_SERVER_THREADPOOL_SIZE > 0
    else _ANYIO_DEFAULT_THREADS
)


def in_slow_route_threads(
    route: Callable[P, T],
) -> Callable[P, Coroutine[Any, Any, T]]:
    """Run a sync route on the threads for slow routes. Calls above the limit
    wait in order, as in the default pool.

    The route must hold no database connection while it waits for the slow
    service: the two pools of threads share one pool of connections."""

    @wraps(route)
    async def run(*args: P.args, **kwargs: P.kwargs) -> T:
        return await to_thread.run_sync(
            partial(route, *args, **kwargs), limiter=_slow_route_threads
        )

    return run
