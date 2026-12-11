"""HTTP client for the Jira Service Management Service Desk & Jira REST APIs.

Enumerates issues project-wide via Jira's JQL search API (``/rest/api/3/search/jql``
on Cloud, ``/rest/api/2/search`` on Server/Data Center) so agents index every
accessible ticket in selected Service Desk projects rather than only customer-scoped
requests, and hydrates JSM-specific customer request fields and public/internal
comments via ``/rest/servicedeskapi/``.
"""

from __future__ import annotations

import re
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
    JsmDate,
    JsmPage,
    JsmProjectIssueRef,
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
_JIRA_CLOUD_API_PREFIX = "/rest/api/3"
_JIRA_DC_API_PREFIX = "/rest/api/2"
_DEFAULT_TIMEOUT_SECONDS = 30
_DEFAULT_PAGE_LIMIT = 50
_MAX_PAGES = 10_000
_RETRY_STATUS_RE = re.compile(r"too many (\d{3}) error responses", re.IGNORECASE)


class JsmApiError(SourceApiError):
    """Raised when a Jira Service Management API request fails or times out."""


class _BoundedRetry(Retry):
    """Retry adapter whose Retry-After waits respect Onyx's server-wait cap."""

    def get_retry_after(self, response: BaseHTTPResponse) -> float | None:
        retry_after = super().get_retry_after(response)
        if retry_after is None:
            return None
        return bound_server_wait(retry_after, "jira_service_management")


# `raise_on_status=False` returns the final HTTP response (e.g., 429) once
# retries are exhausted so callers receive the real status code instead of a
# generic RetryError with status_code=None.
_RETRY = _BoundedRetry(
    total=5,
    backoff_factor=1.5,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
    raise_on_status=False,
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


def _extract_retry_error_status(error: requests.exceptions.RetryError) -> int | None:
    if error.response is not None and error.response.status_code is not None:
        return int(error.response.status_code)
    match = _RETRY_STATUS_RE.search(str(error))
    if match:
        return int(match.group(1))
    return None


def _parse_jira_timestamp(raw: Any) -> JsmDate | None:
    if isinstance(raw, str) and raw.strip():
        # Jira REST v2/v3 returns ISO-8601 strings such as
        # "2025-01-02T12:34:56.789+0000" (without colon in tz offset).
        normalized = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", raw.strip())
        return JsmDate(iso8601=normalized)
    return None


class JsmClient:
    """Guarded HTTP client for Atlassian Jira Service Management REST APIs."""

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
        # Basic credentials and Bearer PATs are transmitted on every request, so
        # plaintext HTTP is rejected unconditionally.
        try:
            validate_connector_url(cleaned_base, https_only=True)
        except (SSRFException, ValueError) as e:
            raise ConnectorValidationError(
                f"Invalid Jira Service Management URL '{cleaned_base}': {e}"
            ) from e

        self.site_base_url = cleaned_base
        self.timeout = timeout
        self.is_cloud = bool(user_email and user_email.strip())

        if scoped_token:
            # Resolve Atlassian Cloud ID through a dedicated SSRF-guarded session
            # before constructing the authenticated API session.
            try:
                api_base = scoped_url(
                    cleaned_base, "jira", connector_http_session()
                ).rstrip("/")
            except (KeyError, ValueError, requests.RequestException) as e:
                raise ConnectorValidationError(
                    f"Could not resolve Atlassian Cloud ID for scoped token on '{cleaned_base}': {e}"
                ) from e
        else:
            api_base = cleaned_base

        session = requests.Session()
        session.headers.update(
            {
                "Accept": "application/json",
                "X-ExperimentalApi": "opt-in",
            }
        )
        if self.is_cloud and user_email is not None:
            session.auth = (user_email.strip(), api_token)
        else:
            session.headers["Authorization"] = f"Bearer {api_token}"

        # Mount retry adapter BEFORE connector_http_session so mount_ssrf_guard
        # replaces it with an SSRF-guarded adapter preserving `_RETRY`.
        session.mount(api_base, HTTPAdapter(max_retries=_RETRY))
        connector_http_session(session)

        self.api_base = api_base
        self.api_root = f"{api_base}{_SERVICEDESK_API_PREFIX}"
        self.jira_api_root = f"{api_base}{_JIRA_CLOUD_API_PREFIX if self.is_cloud else _JIRA_DC_API_PREFIX}"
        self._session = session

    def _get_json(
        self,
        path: str,
        params: dict[str, str | int] | None = None,
        *,
        api_root: str | None = None,
    ) -> dict[str, Any]:
        result = self._request_json(
            path, params=params, api_root=api_root, allow_404=False
        )
        if result is None:
            raise JsmApiError(
                f"Jira Service Management returned empty payload for {path}.",
                status_code=None,
                method="GET",
                url=f"{api_root or self.api_root}{path}",
            )
        return result

    def _request_json(
        self,
        path: str,
        params: dict[str, str | int] | None = None,
        *,
        api_root: str | None = None,
        allow_404: bool = False,
    ) -> dict[str, Any] | None:
        base = api_root or self.api_root
        url = f"{base}{path}"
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
        except requests.exceptions.RetryError as e:
            exhausted_status = _extract_retry_error_status(e)
            raise JsmApiError(
                f"Jira Service Management retries exhausted on {path}: {e}",
                status_code=exhausted_status,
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

        if response.status_code == 404 and allow_404:
            return None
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

    def search_project_issues_page(
        self,
        project_key: str,
        *,
        start: int = 0,
        next_page_token: str | None = None,
        limit: int = _DEFAULT_PAGE_LIMIT,
    ) -> tuple[list[JsmProjectIssueRef], bool, int, str | None]:
        """Enumerate issues project-wide via Jira JQL search.

        Unlike JSM's ``GET /rest/servicedeskapi/request`` (which is customer-scoped),
        Jira project JQL search returns every issue in the Service Desk project that
        the agent/service account can browse, along with the authoritative issue
        ``updated`` timestamp.

        Returns ``(issue_refs, is_last_page, next_start, next_page_token)``.
        """
        escaped_key = project_key.replace("\\", "\\\\").replace('"', '\\"')
        jql = f'project = "{escaped_key}" ORDER BY key ASC'

        if self.is_cloud:
            params: dict[str, str | int] = {
                "jql": jql,
                "maxResults": limit,
                "fields": "key,updated,created,summary",
            }
            if next_page_token:
                params["nextPageToken"] = next_page_token
            raw = self._get_json(
                "/search/jql", params=params, api_root=self.jira_api_root
            )
            raw_issues = raw.get("issues") or []
            refs = self._parse_issue_refs(raw_issues)
            new_token = raw.get("nextPageToken")
            next_token_str = str(new_token) if new_token else None
            is_last = bool(raw.get("isLast", next_token_str is None)) or not refs
            return refs, is_last, start + len(refs), next_token_str

        raw = self._get_json(
            "/search",
            params={
                "jql": jql,
                "startAt": start,
                "maxResults": limit,
                "fields": "key,updated,created,summary",
            },
            api_root=self.jira_api_root,
        )
        raw_issues = raw.get("issues") or []
        refs = self._parse_issue_refs(raw_issues)
        total = int(raw.get("total", 0))
        next_start = start + len(refs)
        is_last = not refs or next_start >= total
        return refs, is_last, next_start, None

    @staticmethod
    def _parse_issue_refs(raw_issues: list[Any]) -> list[JsmProjectIssueRef]:
        refs: list[JsmProjectIssueRef] = []
        for item in raw_issues:
            if not isinstance(item, dict):
                continue
            key = item.get("key")
            issue_id = item.get("id")
            if not key or not issue_id:
                continue
            raw_fields = item.get("fields")
            fields: dict[str, Any] = raw_fields if isinstance(raw_fields, dict) else {}
            refs.append(
                JsmProjectIssueRef(
                    id=str(issue_id),
                    key=str(key),
                    updated=_parse_jira_timestamp(fields.get("updated")),
                    created=_parse_jira_timestamp(fields.get("created")),
                    summary=(
                        fields.get("summary")
                        if isinstance(fields.get("summary"), str)
                        else None
                    ),
                )
            )
        return refs

    def get_request(
        self,
        issue_id_or_key: str,
        *,
        issue_updated: JsmDate | None = None,
    ) -> JsmCustomerRequest | None:
        """Fetch a single JSM Customer Request by issue key or ID.

        Returns ``None`` if the issue is not a JSM customer request (HTTP 404).
        """
        raw = self._request_json(f"/request/{issue_id_or_key}", allow_404=True)
        if raw is None:
            return None
        request = JsmCustomerRequest.model_validate(raw)
        if issue_updated is not None:
            request.issue_updated = issue_updated
        return request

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
