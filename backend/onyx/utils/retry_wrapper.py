import functools
import logging
from collections.abc import Callable
from logging import Logger
from typing import Any, TypeVar, cast

import requests
from tenacity import (
    before_sleep_log,
    before_sleep_nothing,
    retry_if_exception,
    retry_if_exception_type,
    stop_after_attempt,
    stop_never,
    wait_exponential,
    wait_random,
)
from tenacity import retry as tenacity_retry
from tenacity.stop import stop_base
from tenacity.wait import wait_base

from onyx.configs.app_configs import REQUEST_TIMEOUT_SECONDS
from onyx.utils.logger import setup_logger
from onyx.utils.url import HostnameResolutionError, SSRFException

logger = setup_logger()

_REDACTED_REQUEST_DATA = "<redacted>"


F = TypeVar("F", bound=Callable[..., Any])


def retry_builder(
    tries: int = 20,
    delay: float = 0.1,
    max_delay: float | None = 60,
    backoff: float = 2,
    jitter: tuple[float, float] | float = 1,
    exceptions: type[Exception] | tuple[type[Exception], ...] = (Exception,),
    log_errors: bool = True,
    retry_if: Callable[[BaseException], bool] | None = None,
) -> Callable[[F], F]:
    """Builds a generic wrapper/decorator for calls to external APIs that
    may fail due to rate limiting, flakes, or other reasons. Applies exponential
    backoff with jitter to retry the call. ``retry_if`` narrows the retried
    ``exceptions`` further, e.g. to the transient HTTP statuses."""

    # mirror the semantics of the legacy `retry` package: the n-th wait is
    # `delay * backoff**n` capped at `max_delay`, plus a random jitter
    wait: wait_base = wait_exponential(
        multiplier=delay,
        exp_base=backoff,
        max=max_delay if max_delay is not None else float("inf"),
    )
    if isinstance(jitter, tuple):
        wait = wait + wait_random(jitter[0], jitter[1])
    elif jitter:
        wait = wait + wait_random(0, jitter)

    # `tries=-1` in the legacy `retry` package meant "retry forever"
    stop: stop_base = stop_after_attempt(tries) if tries >= 0 else stop_never

    def retry_with_default(func: F) -> F:
        # `wraps` is intentionally applied *below* the tenacity decorator: it
        # renames the inner function before tenacity captures it, so the
        # `before_sleep_log` warnings name the real call site instead of
        # `wrapped_func`. Final metadata is correct either way (tenacity
        # applies `functools.wraps` to whatever it wraps).
        # A refused destination stays refused, so it is never retried. A
        # name that does not resolve may resolve on a later try.
        retryable = retry_if_exception_type(exceptions) & retry_if_exception(
            lambda error: (
                not isinstance(error, SSRFException)
                or isinstance(error, HostnameResolutionError)
            )
        )

        @tenacity_retry(
            retry=(
                retryable & retry_if_exception(retry_if)
                if retry_if is not None
                else retryable
            ),
            wait=wait,
            stop=stop,
            before_sleep=before_sleep_log(cast(Logger, logger), logging.WARNING)
            if log_errors
            else before_sleep_nothing,
            reraise=True,
        )
        @functools.wraps(func)
        def wrapped_func(*args: list, **kwargs: dict[str, Any]) -> Any:
            return func(*args, **kwargs)

        return cast(F, wrapped_func)

    return retry_with_default


def request_with_retries(
    method: str,
    url: str,
    *,
    data: dict[str, Any] | None = None,
    headers: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
    stream: bool = False,
    tries: int = 8,
    delay: float = 1,
    backoff: float = 2,
    log_request_data: bool = False,
    retry_if: Callable[[BaseException], bool] | None = None,
) -> requests.Response:
    # jitter=0 + max_delay=None preserves the exact wait curve this function
    # had on the legacy `retry` package: delay * backoff**n, uncapped
    @retry_builder(
        tries=tries,
        delay=delay,
        max_delay=None,
        backoff=backoff,
        jitter=0,
        log_errors=False,
        retry_if=retry_if,
    )
    def _make_request() -> requests.Response:
        try:
            response = requests.request(
                method=method,
                url=url,
                data=data,
                headers=headers,
                params=params,
                timeout=timeout,
                stream=stream,
            )
            response.raise_for_status()
        except requests.exceptions.RequestException as exc:
            logger.error(
                "Request failed:\n%s",
                {
                    "method": method,
                    "exception_type": type(exc).__name__,
                    "status_code": exc.response.status_code
                    if exc.response is not None
                    else None,
                    "data": data if log_request_data else _REDACTED_REQUEST_DATA,
                    "headers": dict.fromkeys(headers, _REDACTED_REQUEST_DATA)
                    if headers is not None
                    else None,
                    "timeout": timeout,
                    "stream": stream,
                },
            )
            raise
        return response

    return _make_request()
