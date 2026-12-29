"""The Notion source-operations gateway: every Notion API call goes through here.

Onyx calls the Notion REST API with ``requests``, and this is the only module in
``notion/`` that imports it. Operations return the raw JSON of the API, or
``NotionSearchResponse`` pages for a search. An error response, a network
error, or a rate limit leaves the gateway as ``NotionApiError``, so callers
never handle ``requests`` exceptions. The error carries the request and the
response body, for a check's Error Details.

Notion answers 404 ``object_not_found`` both for an object that does not exist
and for an object that is not shared with the integration.

By default an operation waits out rate limits, as indexing always did: it waits
the ``Retry-After`` time of each 429, at most 30 times. A ``fast=True`` call does
not wait and does not retry, so a 429 raises at once. The capability checks
use ``fast=True``, so a rate limit does not hold a check thread.

A personal index user pair calls Notion with the user's own token
(``attach_integration_token_source``). A refused token then raises
CredentialExpiredError or CredentialInvalidError, so the pair shows
Reconnect.
"""

import threading
import time
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.cross_connector_utils.rate_limit_wrapper import (
    RateLimitTriedTooManyTimesError,
    rl_requests,
)
from onyx.connectors.exceptions import (
    CredentialExpiredError,
    CredentialInvalidError,
    SourceApiError,
)
from onyx.connectors.interfaces import SourceApiLimiter
from onyx.connectors.models import ConnectorMissingCredentialError
from onyx.connectors.notion.models import (
    NOTION_LIMITER_API,
    NotionSearchObjectType,
    NotionSearchResponse,
)
from onyx.connectors.source_operations import (
    OperationConsumes,
    SourceOperations,
    source_operation,
)
from onyx.utils.logger import setup_logger
from onyx.utils.retry_after import parse_retry_after_seconds
from onyx.utils.retry_wrapper import retry_builder

if TYPE_CHECKING:
    from onyx.connectors.personal_index.token_source import IntegrationTokenSource

logger = setup_logger()

NOTION_INTEGRATION_TOKEN_KEY = "notion_integration_token"
NOTION_API_VERSION = "2026-03-11"

_NOTION_API_URL = "https://api.notion.com/v1"
_NOTION_CALL_TIMEOUT = 30  # seconds
_NOTION_PAGE_SIZE = 100
_RATE_LIMITED_STATUS = 429
_UNAUTHORIZED_STATUS = 401
_FORBIDDEN_STATUS = 403
_RESTRICTED_RESOURCE = "restricted_resource"
_ERROR_TEXT_CHARS = 300
# A personal index token with no expiry is read again after this time, so a
# token that another worker refreshed reaches this gateway.
_TOKEN_REUSE_SECONDS = 300.0
# A token is read again this long before its expiry.
_TOKEN_EXPIRY_MARGIN_SECONDS = 60.0
_TOKEN_SOURCE_ATTRIBUTE = "_integration_token_source"
_LIMITER_ATTRIBUTE = "_source_api_limiter"
# Notion's overload answer, which callers treat as a 429.
_OVERLOADED_STATUS = 529
# Tries of one request through the limiter. Each 429 holds the workspace for
# its Retry-After before the next try.
_LIMITED_TRIES = 5
_DEFAULT_RETRY_AFTER_SECONDS = 1.0


class NotionApiError(SourceApiError):
    """A Notion API call failed.

    ``status_code`` is None for a network error; ``timed_out`` marks one
    where Notion did not answer in time. ``code`` is Notion's error code
    (e.g. ``unauthorized``, ``restricted_resource``, ``object_not_found``,
    ``rate_limited``), None when the response has none.
    ``retry_after_seconds`` is the ``Retry-After`` time of a 429.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None,
        code: str | None,
        retry_after_seconds: float | None = None,
        timed_out: bool = False,
        method: str | None = None,
        url: str | None = None,
        body: str | None = None,
    ) -> None:
        super().__init__(
            message, status_code=status_code, method=method, url=url, body=body
        )
        self.code = code
        self.retry_after_seconds = retry_after_seconds
        self.timed_out = timed_out

    @property
    def is_rate_limited(self) -> bool:
        return self.status_code == _RATE_LIMITED_STATUS


def _error_from_response(
    response: requests.Response, *, method: str, url: str
) -> NotionApiError:
    status: int = response.status_code
    code: str | None = None
    message: str | None = None
    try:
        body: Any = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        raw_code: Any = body.get("code")
        raw_message: Any = body.get("message")
        code = raw_code if isinstance(raw_code, str) else None
        message = raw_message if isinstance(raw_message, str) else None
    if message is None:
        message = (response.text or "")[:_ERROR_TEXT_CHARS]
    retry_after: float | None = (
        parse_retry_after_seconds(response.headers.get("Retry-After"))
        if status == _RATE_LIMITED_STATUS
        else None
    )
    return NotionApiError(
        f"Notion API error (HTTP {status}, {code}): {message}",
        status_code=status,
        code=code,
        retry_after_seconds=retry_after,
        method=method,
        url=url,
        body=response.text or None,
    )


def attach_integration_token_source(
    ops: "NotionSourceOperations", token_source: "IntegrationTokenSource"
) -> None:
    """Makes the gateway call Notion with a personal index user's token, in
    place of the credential of its credentials provider. A gateway takes no
    extra constructor argument, so the connector attaches the source after
    it builds the gateway, before the first call."""
    vars(ops)[_TOKEN_SOURCE_ATTRIBUTE] = token_source


def attach_source_api_limiter(
    ops: "NotionSourceOperations", limiter: SourceApiLimiter
) -> None:
    """Makes the gateway spend from ``limiter`` before each request that is
    not ``fast``. A fast request (a capability check, a re-check) never
    waits for the budget."""
    vars(ops)[_LIMITER_ATTRIBUTE] = limiter


def connection_key(ops: "NotionSourceOperations") -> str:
    """The bearer token of the gateway, which names its Notion connection.
    Hash it before it leaves the process or a log."""
    return ops._bearer_token()


def uses_user_token(ops: "NotionSourceOperations") -> bool:
    """Whether the gateway calls Notion with a personal index user's token."""
    return _TOKEN_SOURCE_ATTRIBUTE in vars(ops)


class _CachedToken:
    """The user's access token and the monotonic time to read it again."""

    def __init__(self, value: str, read_again_at: float) -> None:
        self.value = value
        self.read_again_at = read_again_at


def _raise_if_capability_missing(error: NotionApiError) -> None:
    if error.status_code == _FORBIDDEN_STATUS and error.code == _RESTRICTED_RESOURCE:
        raise CredentialInvalidError(
            "The Notion integration lacks a capability that Onyx needs (HTTP 403 "
            "restricted_resource). An admin must turn on Read content in the "
            "integration's settings, and the user must reconnect."
        ) from error


def _send_limited(
    limiter: SourceApiLimiter,
    method: str,
    url: str,
    headers: dict[str, str],
    params: dict[str, Any] | None,
    json_body: dict[str, Any] | None,
) -> requests.Response:
    """Sends one request within the limiter's budget. A 429 (or 529) cuts the
    shared window and holds every caller for its Retry-After, then the
    request goes again. Returns the last answer."""
    response: requests.Response | None = None
    for _ in range(_LIMITED_TRIES):
        limiter.acquire(NOTION_LIMITER_API, 1)
        response = requests.request(
            method,
            url,
            headers=headers,
            params=params,
            json=json_body,
            timeout=_NOTION_CALL_TIMEOUT,
        )
        if response.status_code not in (_RATE_LIMITED_STATUS, _OVERLOADED_STATUS):
            return response
        # Notion does not say which limit refused: the connection window is
        # under Notion's per-connection limit, so the workspace is the likely
        # one.
        limiter.report_rate_limit(NOTION_LIMITER_API, None, user_scope=False)
        retry_after = parse_retry_after_seconds(response.headers.get("Retry-After"))
        limiter.report_retry_after(
            NOTION_LIMITER_API,
            retry_after if retry_after is not None else _DEFAULT_RETRY_AFTER_SECONDS,
        )
    if response is None:
        raise RuntimeError("Bug: no Notion request was sent.")
    return response


class NotionSourceOperations(SourceOperations):
    source = DocumentSource.NOTION
    sdk_modules = ("requests",)
    # The gateway reads only the credential.
    config_keys = frozenset()

    def _token_source(self) -> "IntegrationTokenSource | None":
        return vars(self).get(_TOKEN_SOURCE_ATTRIBUTE)

    def _token_lock(self) -> threading.Lock:
        # dict.setdefault is atomic under the GIL.
        return vars(self).setdefault("_token_lock_instance", threading.Lock())

    def _user_token(
        self, token_source: "IntegrationTokenSource", *, refused: str | None = None
    ) -> str:
        """The user's access token, reused until its expiry (or for
        ``_TOKEN_REUSE_SECONDS`` when it has none). ``refused`` is a token
        that Notion just refused: the gateway then reads the source again.
        Raises CredentialExpiredError when the connection is gone or needs a
        reconnect."""
        with self._token_lock():
            cached: _CachedToken | None = vars(self).get("_cached_token")
            now = time.monotonic()
            if (
                cached is not None
                and cached.value != refused
                and now < cached.read_again_at
            ):
                return cached.value
            token = token_source.get_access_token()
            reuse = _TOKEN_REUSE_SECONDS
            if token.expires_at is not None:
                remaining = token.expires_at.timestamp() - time.time()
                reuse = min(reuse, max(0.0, remaining - _TOKEN_EXPIRY_MARGIN_SECONDS))
            vars(self)["_cached_token"] = _CachedToken(token.access_token, now + reuse)
            return token.access_token

    def _bearer_token(self) -> str:
        token_source = self._token_source()
        if token_source is not None:
            return self._user_token(token_source)
        credentials: dict[str, Any] = self.credentials_provider.get_credentials()
        token: Any = credentials.get(NOTION_INTEGRATION_TOKEN_KEY)
        if not token:
            raise ConnectorMissingCredentialError("Notion")
        return str(token)

    def _headers(self, token: str | None = None) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token or self._bearer_token()}",
            "Content-Type": "application/json",
            "Notion-Version": NOTION_API_VERSION,
        }

    def _send(
        self,
        method: str,
        path: str,
        *,
        fast: bool,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """One API request. Returns the JSON body; raises ``NotionApiError``.
        ``timeout_s`` replaces the socket timeout of a ``fast`` request.

        With a personal index token, a 401 reads the token again and tries
        once more, because another worker can have refreshed it (Notion
        rotates tokens). A second 401 raises CredentialExpiredError, and a 403
        ``restricted_resource`` (the integration lacks a capability) raises
        CredentialInvalidError: both mean Reconnect, never "no access"."""
        token_source = self._token_source()
        if token_source is None:
            return self._send_once(
                method,
                path,
                fast=fast,
                params=params,
                json_body=json_body,
                timeout_s=timeout_s,
            )
        token = self._user_token(token_source)
        try:
            return self._send_once(
                method,
                path,
                fast=fast,
                params=params,
                json_body=json_body,
                token=token,
                timeout_s=timeout_s,
            )
        except NotionApiError as error:
            if error.status_code != _UNAUTHORIZED_STATUS:
                _raise_if_capability_missing(error)
                raise
        retry_token = self._user_token(token_source, refused=token)
        if retry_token == token:
            raise CredentialExpiredError(
                "Notion refused the user's token (HTTP 401). Reconnect Notion."
            )
        try:
            return self._send_once(
                method,
                path,
                fast=fast,
                params=params,
                json_body=json_body,
                token=retry_token,
                timeout_s=timeout_s,
            )
        except NotionApiError as error:
            if error.status_code == _UNAUTHORIZED_STATUS:
                raise CredentialExpiredError(
                    "Notion refused the user's token (HTTP 401). Reconnect Notion."
                ) from error
            _raise_if_capability_missing(error)
            raise

    def _send_once(
        self,
        method: str,
        path: str,
        *,
        fast: bool,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        token: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        url: str = f"{_NOTION_API_URL}/{path}"
        headers: dict[str, str] = self._headers(token)
        limiter: SourceApiLimiter | None = vars(self).get(_LIMITER_ATTRIBUTE)
        try:
            if limiter is not None and not fast:
                response: requests.Response = _send_limited(
                    limiter, method, url, headers, params, json_body
                )
            elif fast:
                response = requests.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_body,
                    timeout=timeout_s or _NOTION_CALL_TIMEOUT,
                )
            elif method == "GET":
                response = rl_requests.get(
                    url, headers=headers, params=params, timeout=_NOTION_CALL_TIMEOUT
                )
            else:
                response = rl_requests.post(
                    url, headers=headers, json=json_body, timeout=_NOTION_CALL_TIMEOUT
                )
        except RateLimitTriedTooManyTimesError as e:
            raise NotionApiError(
                f"Notion rate limited every attempt: {e}",
                status_code=_RATE_LIMITED_STATUS,
                code="rate_limited",
                method=method,
                url=url,
            ) from e
        except requests.RequestException as e:
            raise NotionApiError(
                f"Notion request failed: {e}",
                status_code=None,
                code=None,
                timed_out=isinstance(e, requests.Timeout),
                method=method,
                url=url,
            ) from e
        if response.status_code >= 400:
            raise _error_from_response(response, method=method, url=url)
        try:
            body: Any = response.json()
        except ValueError as e:
            raise NotionApiError(
                f"Notion returned a body that is not JSON (HTTP {response.status_code})",
                status_code=response.status_code,
                code=None,
                method=method,
                url=url,
                body=response.text or None,
            ) from e
        if not isinstance(body, dict):
            raise NotionApiError(
                f"Notion returned a JSON body that is not an object "
                f"(HTTP {response.status_code})",
                status_code=response.status_code,
                code=None,
                method=method,
                url=url,
                body=response.text or None,
            )
        return body

    def _search_page(self, query: dict[str, Any], fast: bool) -> NotionSearchResponse:
        logger.debug("Searching Notion with query: %s", query)
        return NotionSearchResponse(
            **self._send("POST", "search", fast=fast, json_body=query)
        )

    @retry_builder(tries=3, delay=1, backoff=2)
    def _search_page_with_retries(self, query: dict[str, Any]) -> NotionSearchResponse:
        return self._search_page(query, fast=False)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_bot_user(self, *, fast: bool = False) -> dict[str, Any]:
        """Returns the bot user of the token (``users/me``), with its
        workspace."""
        return self._send("GET", "users/me", fast=fast)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def iter_search(
        self,
        *,
        object_type: NotionSearchObjectType,
        sort_by_last_edited: bool = False,
        page_size: int = _NOTION_PAGE_SIZE,
        start_cursor: str | None = None,
        fast: bool = False,
    ) -> Iterator[NotionSearchResponse]:
        """Yields the result pages of a search for every object of one type
        that is shared with the integration. ``sort_by_last_edited`` sorts the
        newest first. ``start_cursor`` continues an earlier search from its
        ``next_cursor``. Each page is fetched when the caller asks for it, and
        an error leaves as ``NotionApiError`` from the iteration. A page is
        tried 3 times unless ``fast``."""
        query: dict[str, Any] = {
            "filter": {"property": "object", "value": object_type.value},
            "page_size": page_size,
        }
        if sort_by_last_edited:
            query["sort"] = {"timestamp": "last_edited_time", "direction": "descending"}
        cursor = start_cursor
        while True:
            page_query: dict[str, Any] = (
                {**query, "start_cursor": cursor} if cursor else query
            )
            page: NotionSearchResponse = (
                self._search_page(page_query, fast=True)
                if fast
                else self._search_page_with_retries(page_query)
            )
            yield page
            if not page.has_more:
                return
            cursor = page.next_cursor

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def get_page(
        self, *, page_id: str, fast: bool = False, timeout_s: float | None = None
    ) -> dict[str, Any]:
        """Returns one page. A page that became a wiki is a database: Notion
        then answers 404."""
        logger.debug("Fetching page for ID '%s'", page_id)
        return self._send("GET", f"pages/{page_id}", fast=fast, timeout_s=timeout_s)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_database(
        self, *, database_id: str, fast: bool = False, timeout_s: float | None = None
    ) -> dict[str, Any]:
        """Returns one database with its ``data_sources``. Since API version
        2025-09-03, the property schema is on the data sources."""
        logger.debug("Fetching database for ID '%s'", database_id)
        return self._send(
            "GET", f"databases/{database_id}", fast=fast, timeout_s=timeout_s
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested=(
            "Only a personal index user pair calls it, with the user's token. "
            "Capability checks run with the admin credential."
        ),
    )
    def get_block(
        self, *, block_id: str, fast: bool = False, timeout_s: float | None = None
    ) -> dict[str, Any]:
        """Returns one block. A page answers as a ``child_page`` block and a
        database as a ``child_database`` block, so one call reads the parent
        and the trash state of either."""
        logger.debug("Fetching block with ID '%s'", block_id)
        return self._send("GET", f"blocks/{block_id}", fast=fast, timeout_s=timeout_s)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_block_children(
        self,
        *,
        block_id: str,
        start_cursor: str | None = None,
        page_size: int | None = None,
        fast: bool = False,
    ) -> dict[str, Any]:
        """Returns one page of the child blocks of a block or page."""
        logger.debug("Fetching children of block with ID '%s'", block_id)
        params: dict[str, Any] = {}
        if start_cursor:
            params["start_cursor"] = start_cursor
        if page_size is not None:
            params["page_size"] = page_size
        return self._send(
            "GET", f"blocks/{block_id}/children", fast=fast, params=params or None
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def query_data_source(
        self,
        *,
        data_source_id: str,
        start_cursor: str | None = None,
        page_size: int | None = None,
        fast: bool = False,
    ) -> dict[str, Any]:
        """Returns one page of the rows of a data source."""
        logger.debug("Querying data source '%s'", data_source_id)
        body: dict[str, Any] = {}
        if start_cursor:
            body["start_cursor"] = start_cursor
        if page_size is not None:
            body["page_size"] = page_size
        return self._send(
            "POST",
            f"data_sources/{data_source_id}/query",
            fast=fast,
            json_body=body or None,
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_users(
        self,
        *,
        start_cursor: str | None = None,
        page_size: int = _NOTION_PAGE_SIZE,
        fast: bool = False,
    ) -> dict[str, Any]:
        """Returns one page of the users of the workspace. Notion answers 403
        when the integration does not have a user information capability."""
        params: dict[str, Any] = {"page_size": page_size}
        if start_cursor:
            params["start_cursor"] = start_cursor
        return self._send("GET", "users", fast=fast, params=params)
