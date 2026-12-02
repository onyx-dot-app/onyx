"""Jira Service Management source-operations gateway.

Every HTTP call to the JSM REST API (``/rest/servicedeskapi``) lives here.
Credentials with ``jsm_user_email`` authenticate to Atlassian Cloud via Basic
Auth (supporting scoped API tokens via ``api.atlassian.com``); credentials with
only ``jsm_api_token`` authenticate to JSM Data Center / Server via Bearer PAT.
"""

from collections.abc import Iterator, Mapping
from typing import Any
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.response import BaseHTTPResponse
from urllib3.util.retry import Retry

from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.cross_connector_utils.miscellaneous_utils import scoped_url
from onyx.connectors.cross_connector_utils.server_wait import bound_server_wait
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    SourceApiError,
)
from onyx.connectors.jira_service_management.config import JsmCredentialBinding
from onyx.connectors.jira_service_management.models import (
    JsmComment,
    JsmCustomerRequest,
    JsmServiceDesk,
)
from onyx.connectors.models import ConnectorMissingCredentialError
from onyx.connectors.source_operations import (
    OperationConsumes,
    SourceOperations,
    source_operation,
)
from onyx.server.security.models import connector_ssrf_enforced
from onyx.server.security.store import get_security_settings
from onyx.utils.url import SSRFException, validate_outbound_http_url

JSM_USER_EMAIL_KEY = "jsm_user_email"
JSM_API_TOKEN_KEY = "jsm_api_token"

_FAST_TIMEOUT_SECONDS = 10
_INDEXING_TIMEOUT_SECONDS = 60
_DEFAULT_PAGE_SIZE = 50
_MAX_PAGES = 10_000
_MAX_SERVICE_DESKS = 5_000


class _BoundedRetry(Retry):
    """Retry whose Retry-After delays go through bound_server_wait."""

    def get_retry_after(self, response: BaseHTTPResponse) -> float | None:
        retry_after = super().get_retry_after(response)
        if retry_after is None:
            return None
        return bound_server_wait(retry_after, "jira_service_management")


_INDEXING_RETRY = _BoundedRetry(
    total=6,
    backoff_factor=2,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
)


class JsmCloudIdError(Exception):
    """Raised when tenant_info returns no Atlassian cloud id."""


class JsmApiError(SourceApiError):
    """A JSM REST API call returned an error response or timed out."""


class JsmTimeoutError(JsmApiError):
    """A ``fast=True`` JSM request timed out."""


def validate_jsm_base_url(base_url: str) -> None:
    enforced: bool = connector_ssrf_enforced(
        get_security_settings().ssrf_protection_level
    )
    try:
        validate_outbound_http_url(
            base_url,
            https_only=True,
            allow_private_network=not enforced,
            block_link_local_only=not enforced,
        )
    except (SSRFException, ValueError) as e:
        raise ConnectorValidationError(f"Invalid JSM URL '{base_url}': {e}") from e


def is_cloud_credential(credentials: Mapping[str, Any]) -> bool:
    email = credentials.get(JSM_USER_EMAIL_KEY)
    return isinstance(email, str) and bool(email.strip())


def _error_detail(response: requests.Response) -> str:
    try:
        body: dict[str, Any] = response.json()
    except ValueError:
        return response.text[:300]
    return str(
        body.get("errorMessage")
        or body.get("message")
        or body.get("errorMessages")
        or body
    )[:300]


class JsmSourceOperations(SourceOperations):
    source = DocumentSource.JIRA_SERVICE_MANAGEMENT
    sdk_modules = ("requests",)
    config_keys = frozenset(JsmCredentialBinding.model_fields)

    _cached_session: tuple[requests.Session, str] | None = None
    _cached_fast_session: tuple[requests.Session, str] | None = None

    def _binding(self) -> JsmCredentialBinding:
        return JsmCredentialBinding.model_validate(self.connector_specific_config or {})

    def _credentials(self) -> dict[str, Any]:
        return self.credentials_provider.get_credentials()

    def _api_root(self, binding: JsmCredentialBinding) -> str:
        base_url = binding.jsm_base_url.rstrip("/")
        validate_jsm_base_url(base_url)
        if not binding.scoped_token:
            return f"{base_url}/rest/servicedeskapi"
        try:
            scoped_base = scoped_url(base_url, "jira")
        except KeyError as e:
            raise JsmCloudIdError(
                f"{base_url}/_edge/tenant_info returned no Atlassian cloud id."
            ) from e
        except requests.HTTPError as e:
            raise JsmApiError(
                str(e),
                status_code=e.response.status_code if e.response is not None else None,
                method=e.request.method if e.request is not None else None,
                url=e.response.url if e.response is not None else None,
                body=e.response.text[:300] if e.response is not None else None,
            ) from e
        return f"{scoped_base.rstrip('/')}/rest/servicedeskapi"

    def _session(self, *, fast: bool = False) -> tuple[requests.Session, str]:
        cached = self._cached_fast_session if fast else self._cached_session
        if cached is not None:
            return cached

        binding = self._binding()
        credentials = self._credentials()
        token = credentials.get(JSM_API_TOKEN_KEY)
        if not isinstance(token, str) or not token:
            raise ConnectorMissingCredentialError("Jira Service Management")

        api_root = self._api_root(binding)
        session = requests.Session()
        session.headers.update(
            {
                "Accept": "application/json",
                "X-ExperimentalApi": "opt-in",
            }
        )
        if is_cloud_credential(credentials):
            session.auth = (str(credentials[JSM_USER_EMAIL_KEY]).strip(), token)
        else:
            session.headers["Authorization"] = f"Bearer {token}"

        if not fast:
            session.mount(api_root, HTTPAdapter(max_retries=_INDEXING_RETRY))

        result = (session, api_root)
        if fast:
            self._cached_fast_session = result
        else:
            self._cached_session = result
        return result

    def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        fast: bool = False,
    ) -> dict[str, Any]:
        session, api_root = self._session(fast=fast)
        url = f"{api_root}{path}"
        timeout = _FAST_TIMEOUT_SECONDS if fast else _INDEXING_TIMEOUT_SECONDS
        try:
            response = session.get(
                url,
                params=params,
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.Timeout as e:
            if fast:
                raise JsmTimeoutError(
                    f"JSM did not answer within {_FAST_TIMEOUT_SECONDS}s: {e}",
                    status_code=None,
                    method="GET",
                    url=url,
                ) from e
            raise JsmApiError(str(e), status_code=None, method="GET", url=url) from e
        except requests.RequestException as e:
            raise JsmApiError(str(e), status_code=None, method="GET", url=url) from e

        if response.is_redirect:
            location = response.headers.get("Location", "")
            raise ConnectorValidationError(
                f"JSM redirected {path} to {urlsplit(location).netloc or location}. "
                "Check the site URL."
            )
        if response.status_code == 401:
            raise CredentialExpiredError(
                "Jira Service Management credentials are invalid or expired (HTTP 401)."
            )
        if response.status_code == 403:
            raise InsufficientPermissionsError(
                f"Insufficient permissions for JSM endpoint {path}: {_error_detail(response)}"
            )
        if not response.ok:
            raise JsmApiError(
                f"JSM API HTTP {response.status_code}",
                status_code=response.status_code,
                method="GET",
                url=url,
                body=_error_detail(response),
            )
        return response.json()

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def verify_auth(self, *, fast: bool = False) -> list[JsmServiceDesk]:
        """Verifies authentication against /servicedesk (rejects anonymous/bad auth)."""
        payload = self._get(
            "/servicedesk",
            params={"start": 0, "limit": 1},
            fast=fast,
        )
        values = payload.get("values") or []
        return [JsmServiceDesk.model_validate(item) for item in values]

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_service_desks(self, *, fast: bool = False) -> list[JsmServiceDesk]:
        """Lists all accessible Jira Service Management service desks."""
        desks: list[JsmServiceDesk] = []
        start = 0
        for _ in range(_MAX_PAGES):
            payload = self._get(
                "/servicedesk",
                params={"start": start, "limit": _DEFAULT_PAGE_SIZE},
                fast=fast,
            )
            values = payload.get("values") or []
            desks.extend(JsmServiceDesk.model_validate(item) for item in values)
            if payload.get("isLastPage", True) or not values:
                return desks
            if len(desks) >= _MAX_SERVICE_DESKS:
                raise JsmApiError(
                    f"JSM /servicedesk exceeded limit of {_MAX_SERVICE_DESKS} desks "
                    "before reaching the last page.",
                    status_code=None,
                    method="GET",
                    url="/servicedesk",
                )
            start += len(values)
        raise JsmApiError(
            f"JSM /servicedesk kept paging past {_MAX_PAGES} pages.",
            status_code=None,
            method="GET",
            url="/servicedesk",
        )

    def _fetch_requests_page(
        self,
        *,
        start: int,
        limit: int,
        service_desk_id: str | None,
        request_status: str,
        fast: bool,
    ) -> tuple[list[JsmCustomerRequest], bool, int]:
        params: dict[str, Any] = {
            "start": start,
            "limit": limit,
            "requestOwnership": "ALL_REQUESTS",
            "requestStatus": request_status,
            "expand": "status,requestType,participant",
        }
        if service_desk_id is not None:
            params["serviceDeskId"] = service_desk_id

        payload = self._get("/request", params=params, fast=fast)
        values = payload.get("values") or []
        page = [JsmCustomerRequest.model_validate(item) for item in values]
        is_last = bool(payload.get("isLastPage", True)) or not values
        return page, is_last, len(values)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def iterate_requests(
        self,
        *,
        service_desk_id: str | None = None,
        page_size: int = _DEFAULT_PAGE_SIZE,
        request_status: str = "ALL_REQUESTS",
        fast: bool = False,
    ) -> Iterator[list[JsmCustomerRequest]]:
        """Iterates customer requests cleanly even under activity-driven reordering.

        JSM ``GET /request`` orders by latest activity DESC without a cursor or
        snapshot parameter. We use 1-row boundary overlap (with backtracking when
        deletions shift the boundary) followed by bounded head-sweeps from
        ``start=0`` whenever multi-page reads occur so any request promoted to
        the front by concurrent activity is still yielded exactly once.
        """
        seen_keys: set[str] = set()
        pages_fetched = 0

        def _take_unseen(items: list[JsmCustomerRequest]) -> list[JsmCustomerRequest]:
            unseen: list[JsmCustomerRequest] = []
            for req in items:
                if req.issue_key not in seen_keys:
                    seen_keys.add(req.issue_key)
                    unseen.append(req)
            return unseen

        start = 0
        backtracks = 0
        for _ in range(_MAX_PAGES):
            page, is_last, raw_count = self._fetch_requests_page(
                start=start,
                limit=page_size,
                service_desk_id=service_desk_id,
                request_status=request_status,
                fast=fast,
            )
            pages_fetched += 1

            # If we stepped with overlap (page_size > 1) after already seeing items
            # and none of the returned keys overlap, items before `start` were
            # deleted or moved; backtrack before yielding so nothing is skipped.
            if (
                start > 0
                and page_size > 1
                and page
                and not any(req.issue_key in seen_keys for req in page)
                and backtracks < _MAX_PAGES
            ):
                backtracks += 1
                start = max(0, start - max(1, page_size - 1))
                continue

            unseen = _take_unseen(page)
            if unseen:
                yield unseen
            if is_last:
                break
            step = (
                max(1, raw_count - 1) if page_size > 1 and raw_count > 1 else raw_count
            )
            start += step
        else:
            raise RuntimeError(f"JSM /request kept paging past {_MAX_PAGES} pages")

        # Concurrent comments/edits promote older tickets to start=0. Re-sweep
        # from offset 0 until an entire pass sees no new keys.
        if pages_fetched <= 1:
            return

        max_sweep_passes = 5
        for _ in range(max_sweep_passes):
            found_new_in_pass = False
            sweep_start = 0
            for _ in range(_MAX_PAGES):
                page, is_last, raw_count = self._fetch_requests_page(
                    start=sweep_start,
                    limit=page_size,
                    service_desk_id=service_desk_id,
                    request_status=request_status,
                    fast=fast,
                )
                unseen = _take_unseen(page)
                if not unseen:
                    break
                found_new_in_pass = True
                yield unseen
                if is_last:
                    break
                step = (
                    max(1, raw_count - 1)
                    if page_size > 1 and raw_count > 1
                    else raw_count
                )
                sweep_start += step
            if not found_new_in_pass:
                return

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_request_comments(
        self,
        *,
        issue_id_or_key: str,
        include_internal: bool = False,
        fast: bool = False,
    ) -> list[JsmComment]:
        """Fetches comments for a JSM customer request."""
        comments: list[JsmComment] = []
        start = 0
        for _ in range(_MAX_PAGES):
            params: dict[str, Any] = {
                "start": start,
                "limit": _DEFAULT_PAGE_SIZE,
                "public": "true",
                "internal": "true" if include_internal else "false",
            }
            payload = self._get(
                f"/request/{issue_id_or_key}/comment",
                params=params,
                fast=fast,
            )
            values = payload.get("values") or []
            comments.extend(JsmComment.model_validate(item) for item in values)
            if payload.get("isLastPage", True) or not values:
                return comments
            start += len(values)
        return comments
