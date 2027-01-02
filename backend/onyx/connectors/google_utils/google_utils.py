import json
import random
import re
import socket
import ssl
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from googleapiclient.errors import HttpError

from onyx.connectors.cross_connector_utils.server_wait import bound_server_wait
from onyx.connectors.google_utils.shared_constants import GoogleDriveFileType
from onyx.utils.logger import setup_logger
from onyx.utils.retry_after import parse_retry_after_seconds
from onyx.utils.retry_wrapper import retry_builder
from onyx.utils.threadpool_concurrency import record_pushback

logger = setup_logger()

# A rate limit, as the classic ``errors[].reason`` or as the ``details[]``
# ErrorInfo reason that newer Google errors add.
GOOGLE_RATE_LIMIT_REASONS = frozenset(
    {"userRateLimitExceeded", "rateLimitExceeded", "RATE_LIMIT_EXCEEDED"}
)


def _error_reasons(error_details: object) -> tuple[str, ...]:
    if not isinstance(error_details, list):
        return ()
    reasons: list[str] = []
    for detail in error_details:
        reason = detail.get("reason") if isinstance(detail, dict) else None
        if reason:
            reasons.append(str(reason))
    return tuple(reasons)


def google_body_error_reasons(body: Any) -> tuple[str, ...]:
    """The reasons in a parsed Google error body: ``errors[]`` and
    ``details[]``. A batch answer can be a list of error bodies."""
    if isinstance(body, list) and body:
        body = body[0]
    error_body = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error_body, dict):
        return ()
    return _error_reasons(error_body.get("errors")) + _error_reasons(
        error_body.get("details")
    )


def google_error_reasons(error: HttpError) -> tuple[str, ...]:
    """Every reason in a Google error. googleapiclient keeps only one list in
    ``error_details`` (``details[]`` before ``errors[]``), so a 403 rate
    limit can show only RATE_LIMIT_EXCEEDED, and a quota reason can be lost.
    The body has both."""
    content: bytes | str = error.content or b""
    try:
        reasons = google_body_error_reasons(json.loads(content))
    except ValueError:
        reasons = ()
    return reasons or _error_reasons(error.error_details)


def _is_rate_limit_error(error: HttpError) -> bool:
    """Google sometimes returns rate-limit errors as 403 with reason
    'userRateLimitExceeded' instead of 429. This helper detects both."""
    if error.resp.status == 429:
        return True
    if error.resp.status != 403:
        return False
    if GOOGLE_RATE_LIMIT_REASONS.intersection(google_error_reasons(error)):
        return True
    return "userRateLimitExceeded" in str(error) or "rateLimitExceeded" in str(error)


# Google Drive APIs are quite flakey and may 500 for an
# extended period of time. This is now addressed by checkpointing.
#
# NOTE: We previously tried to combat this here by adding a very
# long retry period (~20 minutes of trying, one request a minute.)
# This is no longer necessary due to checkpointing.
add_retries = retry_builder(tries=5, max_delay=10)

# Connection-level drops (broken pipe, reset, TLS EOF, timeout) on a reused
# socket. Narrow SSL to SSLEOFError so permanent SSL errors still fail fast.
TRANSIENT_CONNECTION_ERRORS = (
    TimeoutError,
    socket.timeout,
    ConnectionError,
    ssl.SSLEOFError,
)
retry_transient_connection_errors = retry_builder(
    tries=5, max_delay=10, exceptions=TRANSIENT_CONNECTION_ERRORS
)

NEXT_PAGE_TOKEN_KEY = "nextPageToken"
PAGE_TOKEN_KEY = "pageToken"
ORDER_BY_KEY = "orderBy"


# See https://developers.google.com/drive/api/reference/rest/v3/files/list for more
class GoogleFields(str, Enum):
    ID = "id"
    CREATED_TIME = "createdTime"
    MODIFIED_TIME = "modifiedTime"
    NAME = "name"
    SIZE = "size"
    PARENTS = "parents"


_RATE_LIMIT_BUFFER_SECONDS = 3.0
_RATE_LIMIT_JITTER_SECONDS = 3.0


def _execute_with_retry(request: Any, first_error: HttpError | None = None) -> Any:
    """Execute the request, and wait out rate limits. Raises the last rate-limit
    error when it persists. ``first_error`` is the answer to a try that the
    caller made: it counts as one, so the wait comes before the next request."""
    max_attempts = 6
    attempt = 1

    while attempt < max_attempts:
        # Note for reasons unknown, the Google API will sometimes return a 429
        # and even after waiting the retry period, it will return another 429.
        # It could be due to a few possibilities:
        # 1. Other things are also requesting from the Drive/Gmail API with the same key
        # 2. It's a rolling rate limit so the moment we get some amount of requests cleared, we hit it again very quickly
        # 3. The retry-after has a maximum and we've already hit the limit for the day
        # or it's something else...
        try:
            if first_error is not None:
                raise first_error
            return retry_transient_connection_errors(request.execute)()
        except HttpError as error:
            first_error = None
            attempt += 1

            if _is_rate_limit_error(error):
                if attempt >= max_attempts:
                    record_pushback()
                    raise
                # httplib2 stores header names in lowercase.
                retry_after = parse_retry_after_seconds(error.resp.get("retry-after"))
                if retry_after is not None:
                    sleep_time = bound_server_wait(retry_after, "google")
                else:
                    # Extract 'Retry after' timestamp from error message
                    match = re.search(
                        r"Retry after (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+Z)",
                        str(error),
                    )
                    if match:
                        retry_after_timestamp = match.group(1)
                        retry_after_dt = datetime.strptime(
                            retry_after_timestamp, "%Y-%m-%dT%H:%M:%S.%fZ"
                        ).replace(tzinfo=timezone.utc)
                        current_time = datetime.now(timezone.utc)
                        sleep_time = bound_server_wait(
                            (retry_after_dt - current_time).total_seconds(),
                            "google",
                        )
                    else:
                        logger.error(
                            "No Retry-After header or timestamp found in error message: %s",
                            error,
                        )
                        sleep_time = 60

                # Jitter breaks lockstep retries when parallel workers hit the
                # same rolling quota window together.
                sleep_time += _RATE_LIMIT_BUFFER_SECONDS + random.uniform(
                    0, _RATE_LIMIT_JITTER_SECONDS
                )
                record_pushback()

                logger.info(
                    "Rate limit exceeded. Attempt %s/%s. Sleeping for %.2f seconds.",
                    attempt,
                    max_attempts,
                    sleep_time,
                )
                time.sleep(sleep_time)

            else:
                if error.resp.status >= 500:
                    # The caller may retry it, so count it as pushback here.
                    record_pushback()
                raise

    raise RuntimeError("Bug: the last attempt returns or raises")


_ACCESS_PROBE_SERVER_ERROR_TRIES = 3


def is_access_denied(error: HttpError) -> bool:
    """A 403 or 404 that is not a rate limit in disguise."""
    return error.resp.status in (403, 404) and not _is_rate_limit_error(error)


def execute_access_probe(request: Any) -> Any | None:
    """Run a request whose 403 or 404 means "this principal has no access".

    Returns None for that case. Rate limits (including Google's 403
    userRateLimitExceeded) and server errors are retried, and raise if they
    persist: a caller that read them as "no access" would pick a weaker
    principal or skip a scope, and a prune would then delete its documents.
    """
    for attempt in range(1, _ACCESS_PROBE_SERVER_ERROR_TRIES + 1):
        try:
            return _execute_with_retry(request)
        except HttpError as error:
            if is_access_denied(error):
                return None
            if error.resp.status < 500 or attempt == _ACCESS_PROBE_SERVER_ERROR_TRIES:
                raise
            logger.warning(
                "Server error on access probe (attempt %s): %s", attempt, error
            )
            time.sleep(attempt)
    raise RuntimeError("unreachable")


def get_file_owners(file: GoogleDriveFileType, primary_admin_email: str) -> list[str]:
    """
    Get the owners of a file if the attribute is present.
    """
    return [
        email
        for owner in file.get("owners", [])
        if (email := owner.get("emailAddress"))
        and email.split("@")[-1] == primary_admin_email.split("@")[-1]
    ]


def _execute_single_retrieval(
    retrieval_function: Callable,
    continue_on_404_or_403: bool = False,
    **request_kwargs: Any,
) -> GoogleDriveFileType:
    """Execute a single retrieval from Google Drive API"""
    try:
        results = retrieval_function(**request_kwargs).execute()
    except HttpError as e:
        if e.resp.status >= 500:
            # A server error under load is pushback as much as a rate limit.
            record_pushback()
            results = add_retries(
                lambda: retrieval_function(**request_kwargs).execute()
            )()
        elif e.resp.status == 400:
            if (
                "pageToken" in request_kwargs
                and "Invalid Value" in str(e)
                and "pageToken" in str(e)
            ):
                logger.warning(
                    "Invalid page token: %s, retrying from start of request",
                    request_kwargs["pageToken"],
                )
                request_kwargs.pop("pageToken")
                return _execute_single_retrieval(
                    retrieval_function,
                    continue_on_404_or_403,
                    **request_kwargs,
                )
            logger.error("Error executing request: %s", e)
            raise e
        elif _is_rate_limit_error(e):
            results = _execute_with_retry(retrieval_function(**request_kwargs), e)
        elif e.resp.status == 404 or e.resp.status == 403:
            if continue_on_404_or_403:
                logger.debug("Error executing request: %s", e)
                results = {}
            else:
                raise e
        else:
            logger.exception("Error executing request:")
            raise e
    except TRANSIENT_CONNECTION_ERRORS as error:
        # Retry the page instead of failing the whole attempt
        logger.warning(
            "Transient network error executing Google API request; retrying with backoff. Details: %s",
            error,
        )
        results = add_retries(lambda: retrieval_function(**request_kwargs).execute())()

    return results


def execute_single_retrieval(
    retrieval_function: Callable,
    list_key: str | None = None,
    continue_on_404_or_403: bool = False,
    **request_kwargs: Any,
) -> Iterator[GoogleDriveFileType]:
    results = _execute_single_retrieval(
        retrieval_function,
        continue_on_404_or_403,
        **request_kwargs,
    )
    if list_key:
        for item in results.get(list_key, []):
            yield item
    else:
        yield results


# included for type purposes; caller should not need to address
# Nones unless max_num_pages is specified. Use
# execute_paginated_retrieval_with_max_pages instead if you want
# the early stop + yield None after max_num_pages behavior.
def execute_paginated_retrieval(
    retrieval_function: Callable,
    list_key: str | None = None,
    continue_on_404_or_403: bool = False,
    **kwargs: Any,
) -> Iterator[GoogleDriveFileType]:
    for item in _execute_paginated_retrieval(
        retrieval_function,
        list_key,
        continue_on_404_or_403,
        **kwargs,
    ):
        if not isinstance(item, str):
            yield item


def execute_paginated_retrieval_with_max_pages(
    retrieval_function: Callable,
    max_num_pages: int,
    list_key: str | None = None,
    continue_on_404_or_403: bool = False,
    **kwargs: Any,
) -> Iterator[GoogleDriveFileType | str]:
    yield from _execute_paginated_retrieval(
        retrieval_function,
        list_key,
        continue_on_404_or_403,
        max_num_pages=max_num_pages,
        **kwargs,
    )


def _execute_paginated_retrieval(
    retrieval_function: Callable,
    list_key: str | None = None,
    continue_on_404_or_403: bool = False,
    max_num_pages: int | None = None,
    **kwargs: Any,
) -> Iterator[GoogleDriveFileType | str]:
    """Execute a paginated retrieval from Google Drive API
    Args:
        retrieval_function: The specific list function to call (e.g., service.files().list)
        list_key: If specified, each object returned by the retrieval function
                  will be accessed at the specified key and yielded from.
        continue_on_404_or_403: If True, the retrieval will continue even if the request returns a 404 or 403 error.
        max_num_pages: If specified, the retrieval will stop after the specified number of pages and yield None.
        **kwargs: Arguments to pass to the list function
    """
    if "fields" not in kwargs or "nextPageToken" not in kwargs["fields"]:
        raise ValueError(
            "fields must contain nextPageToken for execute_paginated_retrieval"
        )
    next_page_token = kwargs.get(PAGE_TOKEN_KEY, "")
    num_pages = 0
    while next_page_token is not None:
        if max_num_pages is not None and num_pages >= max_num_pages:
            yield next_page_token
            return
        num_pages += 1
        request_kwargs = kwargs.copy()
        if next_page_token:
            request_kwargs[PAGE_TOKEN_KEY] = next_page_token
        results = _execute_single_retrieval(
            retrieval_function,
            continue_on_404_or_403,
            **request_kwargs,
        )

        next_page_token = results.get(NEXT_PAGE_TOKEN_KEY)
        if list_key:
            for item in results.get(list_key, []):
                yield item
        else:
            yield results
