"""Jira Service Management source-operations gateway.

Every Jira Service Management REST call lives here. A credential with an
account email uses Atlassian Cloud Basic auth; a credential with only a token
uses Server / Data Center Bearer PAT auth. Scoped API tokens resolve the
Atlassian cloud id and route through ``api.atlassian.com``.

Every request goes through the shared SSRF-safe transport. Capability checks
pass ``fast=True`` so slow or unreachable sites fail promptly without retries.
"""

import json
import threading
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.cross_connector_utils.miscellaneous_utils import scoped_url
from onyx.connectors.cross_connector_utils.server_wait import bound_server_wait
from onyx.connectors.exceptions import SourceApiError
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementCredentialBinding,
)
from onyx.connectors.jira_service_management.models import (
    JsmCommentPage,
    JsmCustomerRequest,
    JsmProjectIssuePage,
    JsmServiceDesk,
    JsmServiceDeskPage,
    JsmSlaPage,
)
from onyx.connectors.models import ConnectorMissingCredentialError
from onyx.connectors.outbound_http import (
    connector_http_session,
    connector_outbound_params,
)
from onyx.connectors.source_operations import (
    OperationConsumes,
    SourceOperations,
    source_operation,
)
from onyx.utils.logger import setup_logger
from onyx.utils.retry_after import parse_retry_after_seconds
from onyx.utils.url import HostnameResolutionError, ssrf_safe_request

logger = setup_logger()

JIRA_USER_EMAIL_KEY = "jira_user_email"
JIRA_API_TOKEN_KEY = "jira_api_token"

_JSM_API_PREFIX = "/rest/servicedeskapi"
_JIRA_CLOUD_API_PREFIX = "/rest/api/3"
_JIRA_SERVER_API_PREFIX = "/rest/api/2"
_FAST_TIMEOUT: tuple[int, int] = (5, 10)
_INDEXING_TIMEOUT: tuple[int, int] = (10, 60)
_MAX_INDEXING_ATTEMPTS = 4
_MAX_RATE_LIMIT_WAITS = 6
_MAX_RATE_LIMIT_WAIT_SECONDS = 120.0
_DEFAULT_RATE_LIMIT_WAIT_SECONDS = 2.0
_ERROR_DETAIL_CHARS = 500
_REQUEST_EXPAND = "requestType,status,participant"
_ISSUE_SEARCH_FIELDS = "key,created,updated"


class JsmCloudIdError(Exception):
    """The site's ``tenant_info`` JSON holds no Atlassian cloud id: it is not
    an Atlassian Cloud site a scoped token can use."""


class JsmApiError(SourceApiError):
    """A Jira Service Management API call returned an error response, or failed
    to complete."""


class JsmTimeoutError(JsmApiError):
    """A Jira Service Management request timed out."""


class JsmConnectionError(JsmApiError):
    """Onyx could not connect to the Jira Service Management site."""


def is_cloud_credential(credentials: Mapping[str, Any]) -> bool:
    """True when the credential includes an account email (Atlassian Cloud)."""
    email = credentials.get(JIRA_USER_EMAIL_KEY)
    return isinstance(email, str) and bool(email.strip())


def jsm_error_message(text: str | None) -> str | None:
    """Extracts the human-readable error message from a JSM JSON error body."""
    if not text:
        return None
    try:
        payload: Any = json.loads(text)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    error_message = payload.get("errorMessage")
    if isinstance(error_message, str) and error_message.strip():
        return error_message.strip()
    error_messages = payload.get("errorMessages")
    if isinstance(error_messages, list) and error_messages:
        return "; ".join(str(msg) for msg in error_messages)
    message = payload.get("message")
    if isinstance(message, str) and message.strip():
        return message.strip()
    return None


def _build_auth(
    credentials: Mapping[str, Any],
    *,
    experimental_api: bool = True,
) -> tuple[tuple[str, str] | None, dict[str, str]]:
    api_token = credentials.get(JIRA_API_TOKEN_KEY)
    if not isinstance(api_token, str) or not api_token:
        raise ConnectorMissingCredentialError("Jira Service Management")

    headers: dict[str, str] = {
        "Accept": "application/json",
    }
    if experimental_api:
        headers["X-ExperimentalApi"] = "opt-in"
    email = credentials.get(JIRA_USER_EMAIL_KEY)
    if isinstance(email, str) and email.strip():
        return (email.strip(), api_token), headers

    headers["Authorization"] = f"Bearer {api_token}"
    return None, headers


def _retry_after_seconds(response: requests.Response) -> float:
    wait = parse_retry_after_seconds(response.headers.get("Retry-After"))
    if wait is not None:
        return wait
    return _DEFAULT_RATE_LIMIT_WAIT_SECONDS


class JiraServiceManagementSourceOperations(SourceOperations):
    source = DocumentSource.JIRA_SERVICE_MANAGEMENT
    sdk_modules = ("requests",)
    config_keys = frozenset(JiraServiceManagementCredentialBinding.model_fields)

    _cached_api_url: str | None = None

    def _api_url_lock(self) -> threading.Lock:
        return vars(self).setdefault("_url_lock", threading.Lock())

    def _binding(self) -> JiraServiceManagementCredentialBinding:
        return JiraServiceManagementCredentialBinding.model_validate(
            self.connector_specific_config or {}
        )

    def _credentials(self) -> dict[str, Any]:
        return self.credentials_provider.get_credentials()

    def _is_cloud(self) -> bool:
        return is_cloud_credential(self._credentials())

    def _resolve_api_url(self) -> str:
        if self._cached_api_url is not None:
            return self._cached_api_url
        with self._api_url_lock():
            if self._cached_api_url is not None:
                return self._cached_api_url
            binding = self._binding()
            base_url = binding.jira_base_url.rstrip("/")
            if not binding.scoped_token:
                self._cached_api_url = base_url
                return base_url
            try:
                resolved = scoped_url(base_url, "jira", connector_http_session())
            except KeyError as e:
                raise JsmCloudIdError(
                    f"{base_url}/_edge/tenant_info returned no Atlassian cloud id."
                ) from e
            except requests.Timeout as e:
                raise JsmTimeoutError(
                    f"Timed out resolving Atlassian cloud id for {base_url}",
                    status_code=None,
                    method="GET",
                    url=f"{base_url}/_edge/tenant_info",
                ) from e
            except (requests.ConnectionError, HostnameResolutionError) as e:
                raise JsmConnectionError(
                    f"Could not connect to {base_url} while resolving cloud id",
                    status_code=None,
                    method="GET",
                    url=f"{base_url}/_edge/tenant_info",
                ) from e
            except requests.HTTPError as e:
                resp = e.response
                raise JsmApiError(
                    f"HTTP {resp.status_code if resp is not None else 'error'} resolving cloud id",
                    status_code=resp.status_code if resp is not None else None,
                    method="GET",
                    url=resp.url
                    if resp is not None
                    else f"{base_url}/_edge/tenant_info",
                    body=(
                        resp.text[:_ERROR_DETAIL_CHARS] if resp is not None else None
                    ),
                ) from None
            except ValueError as e:
                raise JsmCloudIdError(
                    f"{base_url}/_edge/tenant_info returned invalid JSON."
                ) from e
            self._cached_api_url = resolved.rstrip("/")
            return self._cached_api_url

    def _send_once(
        self,
        url: str,
        *,
        params: dict[str, str | int] | None,
        auth: tuple[str, str] | None,
        headers: dict[str, str],
        timeout: tuple[int, int],
    ) -> requests.Response:
        try:
            return ssrf_safe_request(
                url,
                headers=headers,
                timeout=timeout,
                https_only=auth is not None,
                **connector_outbound_params()._asdict(),
                method="GET",
                params=params,
                auth=auth,
            )
        except HostnameResolutionError as e:
            raise JsmConnectionError(
                f"Could not resolve Jira Service Management host: {e}",
                status_code=None,
                method="GET",
                url=url,
            ) from None
        except requests.Timeout as e:
            raise JsmTimeoutError(
                f"Jira Service Management did not answer within {timeout[1]}s",
                status_code=None,
                method="GET",
                url=url,
            ) from e
        except requests.ConnectionError as e:
            raise JsmConnectionError(
                f"Could not connect to Jira Service Management: {e}",
                status_code=None,
                method="GET",
                url=url,
            ) from None

    def _get_json(
        self,
        path: str,
        *,
        api_prefix: str = _JSM_API_PREFIX,
        params: dict[str, str | int] | None = None,
        fast: bool = False,
    ) -> dict[str, Any]:
        api_url = self._resolve_api_url()
        url = f"{api_url}{api_prefix}{path}"
        auth, headers = _build_auth(
            self._credentials(),
            experimental_api=api_prefix == _JSM_API_PREFIX,
        )
        timeout = _FAST_TIMEOUT if fast else _INDEXING_TIMEOUT
        max_attempts = 1 if fast else _MAX_INDEXING_ATTEMPTS

        failures = 0
        rate_limit_waits = 0
        total_rate_limit_wait = 0.0

        while True:
            is_last_attempt = failures >= max_attempts - 1
            try:
                response = self._send_once(
                    url,
                    params=params,
                    auth=auth,
                    headers=headers,
                    timeout=timeout,
                )
            except (JsmTimeoutError, JsmConnectionError):
                if is_last_attempt:
                    raise
                time.sleep(2.0**failures)
                failures += 1
                continue

            status = response.status_code
            if 200 <= status < 300:
                try:
                    payload = response.json()
                except ValueError as e:
                    raise JsmApiError(
                        "Jira Service Management returned a non-JSON response",
                        status_code=status,
                        method="GET",
                        url=url,
                        body=response.text[:_ERROR_DETAIL_CHARS],
                    ) from e
                if not isinstance(payload, dict):
                    raise JsmApiError(
                        "Jira Service Management returned an unexpected JSON shape",
                        status_code=status,
                        method="GET",
                        url=url,
                    )
                return payload

            if status == 429 and not fast:
                rate_limit_waits += 1
                wait = bound_server_wait(
                    _retry_after_seconds(response), "jira_service_management"
                )
                total_rate_limit_wait += wait
                if (
                    rate_limit_waits <= _MAX_RATE_LIMIT_WAITS
                    and total_rate_limit_wait <= _MAX_RATE_LIMIT_WAIT_SECONDS
                ):
                    time.sleep(wait)
                    continue

            if status >= 500 and not is_last_attempt:
                time.sleep(2.0**failures)
                failures += 1
                continue

            raise JsmApiError(
                f"Jira Service Management HTTP {status}",
                status_code=status,
                method="GET",
                url=url,
                body=response.text[:_ERROR_DETAIL_CHARS] if response.text else None,
            )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_service_desks(
        self, *, start: int = 0, limit: int = 50, fast: bool = False
    ) -> JsmServiceDeskPage:
        """Lists accessible Jira Service Management service desks."""
        payload = self._get_json(
            "/servicedesk",
            params={"start": start, "limit": limit},
            fast=fast,
        )
        return JsmServiceDeskPage.model_validate(payload)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def get_service_desk(
        self, *, project_key_or_id: str, fast: bool = False
    ) -> JsmServiceDesk:
        """Returns one service desk by project key or numeric service desk id."""
        encoded = quote(project_key_or_id.strip(), safe="")
        payload = self._get_json(f"/servicedesk/{encoded}", fast=fast)
        return JsmServiceDesk.model_validate(payload)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def search_project_issues(
        self,
        *,
        jql: str,
        start_at: int = 0,
        next_page_token: str | None = None,
        max_results: int = 50,
        fast: bool = False,
    ) -> JsmProjectIssuePage:
        """Searches project issues via Jira JQL for project-wide enumeration.

        Cloud uses enhanced token-paginated search (``/rest/api/3/search/jql``);
        Server / Data Center uses v2 search (``/rest/api/2/search``).
        """
        if self._is_cloud():
            params: dict[str, str | int] = {
                "jql": jql,
                "maxResults": max_results,
                "fields": _ISSUE_SEARCH_FIELDS,
            }
            if next_page_token is not None:
                params["nextPageToken"] = next_page_token
            payload = self._get_json(
                "/search/jql",
                api_prefix=_JIRA_CLOUD_API_PREFIX,
                params=params,
                fast=fast,
            )
            return JsmProjectIssuePage.model_validate(payload)

        payload = self._get_json(
            "/search",
            api_prefix=_JIRA_SERVER_API_PREFIX,
            params={
                "jql": jql,
                "startAt": start_at,
                "maxResults": max_results,
                "fields": _ISSUE_SEARCH_FIELDS,
            },
            fast=fast,
        )
        return JsmProjectIssuePage.model_validate(payload)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def get_request(
        self,
        *,
        issue_key: str,
        fast: bool = False,
    ) -> JsmCustomerRequest:
        """Returns one customer request with expanded requestType, status, and
        participants."""
        encoded = quote(issue_key.strip(), safe="")
        payload = self._get_json(
            f"/request/{encoded}",
            params={"expand": _REQUEST_EXPAND},
            fast=fast,
        )
        return JsmCustomerRequest.model_validate(payload)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_request_comments(
        self,
        *,
        issue_key: str,
        include_internal: bool = False,
        start: int = 0,
        limit: int = 50,
        fast: bool = False,
    ) -> JsmCommentPage:
        """Lists public (and optionally internal) comments on a JSM ticket."""
        encoded = quote(issue_key.strip(), safe="")
        payload = self._get_json(
            f"/request/{encoded}/comment",
            params={
                "public": "true",
                "internal": "true" if include_internal else "false",
                "start": start,
                "limit": limit,
            },
            fast=fast,
        )
        return JsmCommentPage.model_validate(payload)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_request_slas(
        self,
        *,
        issue_key: str,
        start: int = 0,
        limit: int = 50,
        fast: bool = False,
    ) -> JsmSlaPage:
        """Lists SLA metrics for a JSM ticket."""
        encoded = quote(issue_key.strip(), safe="")
        payload = self._get_json(
            f"/request/{encoded}/sla",
            params={"start": start, "limit": limit},
            fast=fast,
        )
        return JsmSlaPage.model_validate(payload)


def is_cloud_gateway(gateway: JiraServiceManagementSourceOperations) -> bool:
    """True when the gateway's credential uses Atlassian Cloud Basic auth."""
    return gateway._is_cloud()
