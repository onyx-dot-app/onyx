"""HTTP client for the Jira Service Management Service Desk REST API.

Targets ``/rest/servicedeskapi/`` on both Jira Service Management Cloud
(Basic Auth with email + API token, or scoped API token via
``api.atlassian.com/ex/jira/{cloud_id}``) and Server / Data Center
(Bearer personal access token).
"""

from __future__ import annotations

from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.response import BaseHTTPResponse
from urllib3.util.retry import Retry

from onyx.connectors.cross_connector_utils.miscellaneous_utils import scoped_url
from onyx.connectors.cross_connector_utils.server_wait import bound_server_wait
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    SourceApiError,
)
from onyx.connectors.jira_service_management.models import (
    JsmComment,
    JsmCustomerRequest,
    JsmPage,
    JsmRequestType,
    JsmServiceDesk,
)
from onyx.connectors.outbound_http import (
    connector_http_session,
    validate_connector_url,
)
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException

logger = setup_logger()

JSM_USER_EMAIL_KEY = "jsm_user_email"
JSM_API_TOKEN_KEY = "jsm_api_token"

_SERVICEDESK_API_PREFIX = "/rest/servicedeskapi"
_DEFAULT_TIMEOUT_SECONDS = 30
_DEFAULT_PAGE_LIMIT = 50
_MAX_PAGES = 10_000


class JsmApiError(SourceApiError):
    """Raised when a Jira Service Management API request fails or times out."""


class _BoundedRetry(Retry):
    """Retry adapter whose Retry-After waits respect Onyx's server-wait cap."""

    def get_retry_after(self, response: BaseHTTPResponse) -> float | None:
        retry_after = super().get_retry_after(response)
        if retry_after is None:
            return None
        return bound_server_wait(retry_after, "jira_service_management")


_RETRY = _BoundedRetry(
    total=5,
    backoff_factor=1.5,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
)


def _extract_error_detail(response: requests.Response) -> str:
    try:
        payload: Any = response.json()
    except ValueError:
        return (response.text or "")[:500]
    if isinstance(payload, dict):
        if msg := payload.get("errorMessage"):
            return str(msg)[:500]
        if messages := payload.get("errorMessages"):
            if isinstance(messages, list):
                return "; ".join(str(m) for m in messages)[:500]
            return str(messages)[:500]
        if msg := payload.get("message"):
            return str(msg)[:500]
    return str(payload)[:500]


class JsmClient:
    """Guarded HTTP client for Atlassian Jira Service Management REST API."""

    def __init__(
        self,
        *,
        base_url: str,
        api_token: str,
        user_email: str | None = None,
        scoped_token: bool = False,
        timeout: int = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        cleaned_base = base_url.strip().rstrip("/")
        try:
            validate_connector_url(cleaned_base, https_only=False)
        except (SSRFException, ValueError) as e:
            raise ConnectorValidationError(
                f"Invalid Jira Service Management URL '{cleaned_base}': {e}"
            ) from e

        self.site_base_url = cleaned_base
        self.timeout = timeout

        session = requests.Session()
        session.headers.update(
            {
                "Accept": "application/json",
                "X-ExperimentalApi": "opt-in",
            }
        )
        if user_email and user_email.strip():
            session.auth = (user_email.strip(), api_token)
        else:
            session.headers["Authorization"] = f"Bearer {api_token}"

        connector_http_session(session)

        if scoped_token:
            try:
                api_base = scoped_url(cleaned_base, "jira", session).rstrip("/")
            except (KeyError, ValueError, requests.RequestException) as e:
                raise ConnectorValidationError(
                    f"Could not resolve Atlassian Cloud ID for scoped token on '{cleaned_base}': {e}"
                ) from e
        else:
            api_base = cleaned_base

        self.api_root = f"{api_base}{_SERVICEDESK_API_PREFIX}"
        session.mount(api_base, HTTPAdapter(max_retries=_RETRY))
        self._session = session

    def _get_json(
        self, path: str, params: dict[str, str | int] | None = None
    ) -> dict[str, Any]:
        url = f"{self.api_root}{path}"
        try:
            response = self._session.get(
                url,
                params=params,
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.Timeout as e:
            raise JsmApiError(
                f"Jira Service Management request timed out after {self.timeout}s: {path}",
                status_code=None,
                method="GET",
                url=url,
            ) from e
        except requests.RequestException as e:
            raise JsmApiError(
                f"Jira Service Management network error on {path}: {e}",
                status_code=None,
                method="GET",
                url=url,
            ) from e

        if response.status_code == 401:
            raise CredentialExpiredError(
                "Jira Service Management credentials are expired or invalid (HTTP 401)."
            )
        if response.status_code == 403:
            raise InsufficientPermissionsError(
                f"Insufficient permissions to access Jira Service Management endpoint {path} (HTTP 403)."
            )
        if response.status_code in (400, 404):
            detail = _extract_error_detail(response)
            raise ConnectorValidationError(
                f"Jira Service Management returned HTTP {response.status_code} for {path}: {detail}"
            )
        if not response.ok:
            detail = _extract_error_detail(response)
            raise JsmApiError(
                f"Jira Service Management API error HTTP {response.status_code} on {path}: {detail}",
                status_code=response.status_code,
                method="GET",
                url=url,
                body=detail,
            )

        try:
            data = response.json()
        except ValueError as e:
            raise JsmApiError(
                f"Jira Service Management returned invalid JSON for {path}.",
                status_code=response.status_code,
                method="GET",
                url=url,
                body=(response.text or "")[:500],
            ) from e

        if not isinstance(data, dict):
            raise JsmApiError(
                f"Expected JSON object from Jira Service Management for {path}, got {type(data).__name__}.",
                status_code=response.status_code,
                method="GET",
                url=url,
            )
        return data

    def _paginate(
        self,
        path: str,
        params: dict[str, str | int] | None = None,
        limit: int = _DEFAULT_PAGE_LIMIT,
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        start = 0
        base_params = dict(params or {})

        for _ in range(_MAX_PAGES):
            page_raw = self._get_json(
                path, params={**base_params, "start": start, "limit": limit}
            )
            page = JsmPage.model_validate(page_raw)
            if page.values:
                collected.extend(page.values)
            if page.is_last_page or not page.values:
                return collected
            step = page.size if page.size > 0 else len(page.values)
            start += step

        raise JsmApiError(
            f"Jira Service Management pagination exceeded {_MAX_PAGES} pages on {path}.",
            status_code=None,
            method="GET",
            url=f"{self.api_root}{path}",
        )

    def get_info(self) -> dict[str, Any]:
        """Verify JSM Service Desk REST API availability (`GET /info`)."""
        return self._get_json("/info")

    def list_service_desks(self) -> list[JsmServiceDesk]:
        """List all accessible Service Desks."""
        raw_items = self._paginate("/servicedesk")
        return [JsmServiceDesk.model_validate(item) for item in raw_items]

    def list_request_types(self, service_desk_id: str) -> list[JsmRequestType]:
        """List all Request Types configured for a Service Desk."""
        raw_items = self._paginate(f"/servicedesk/{service_desk_id}/requesttype")
        return [JsmRequestType.model_validate(item) for item in raw_items]

    def get_requests_page(
        self,
        service_desk_id: str,
        *,
        start: int = 0,
        limit: int = _DEFAULT_PAGE_LIMIT,
    ) -> tuple[list[JsmCustomerRequest], bool, int]:
        """Fetch a single page of Customer Requests for a Service Desk.

        Returns ``(requests, is_last_page, next_start)``.
        """
        raw = self._get_json(
            "/request",
            params={
                "serviceDeskId": service_desk_id,
                "requestStatus": "ALL_REQUESTS",
                "start": start,
                "limit": limit,
            },
        )
        page = JsmPage.model_validate(raw)
        requests_list = [JsmCustomerRequest.model_validate(v) for v in page.values]
        step = page.size if page.size > 0 else len(requests_list)
        next_start = start + step
        is_last = page.is_last_page or len(requests_list) == 0
        return requests_list, is_last, next_start

    def list_request_comments(
        self,
        issue_id_or_key: str,
        *,
        include_internal: bool = False,
    ) -> list[JsmComment]:
        """List comments for a Customer Request.

        Requests only ``public=true`` unless ``include_internal=True``.
        """
        raw_items = self._paginate(
            f"/request/{issue_id_or_key}/comment",
            params={
                "public": "true",
                "internal": "true" if include_internal else "false",
            },
        )
        comments = [JsmComment.model_validate(item) for item in raw_items]
        if not include_internal:
            # Defensive guard: drop any internal comment even if a server
            # ignores the `internal=false` query parameter.
            comments = [c for c in comments if c.public]
        return comments
