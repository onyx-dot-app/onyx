import copy
import functools
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.routing import APIRoute


def _validating_endpoint(route: APIRoute) -> Callable[..., Any]:
    handler = route.endpoint
    response_field = route.response_field

    def call_and_validate(**values: Any) -> Any:
        result = handler(**values)
        if response_field is None or isinstance(result, Response):
            return result
        validated, errors = response_field.validate(result, {}, loc=("response",))
        # FastAPI finds the errors again and raises them with the route's details.
        return result if errors else validated

    @functools.wraps(handler)
    async def endpoint(**values: Any) -> Any:
        return await run_in_threadpool(call_and_validate, **values)

    return endpoint


def validate_responses_in_handler_thread(router: APIRouter) -> APIRouter:
    """A copy of ``router`` whose sync handlers validate their response in the
    thread that ran them.

    FastAPI asks the thread pool for a second thread to validate the response of
    a sync handler. The request still holds its database connection then. In a
    burst, all threads wait for a connection and all connections wait for a
    thread, until the pool timeout fails the requests. FastAPI validates the
    response of an async endpoint without a thread, so each sync handler becomes
    an async endpoint that runs the handler and the validation in one thread.
    The second validation, on the event loop, gets objects that are already
    valid."""
    result = copy.copy(router)
    result.routes = []
    for route in router.routes:
        if isinstance(route, APIRoute) and not route.dependant.is_coroutine_callable:
            endpoint = _validating_endpoint(route)
            route = copy.copy(route)
            route.endpoint = endpoint
        result.routes.append(route)
    return result
