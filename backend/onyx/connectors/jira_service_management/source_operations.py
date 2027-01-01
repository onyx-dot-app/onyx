"""Jira Service Management source-operations gateway.

Every JSM REST call lives here. Cloud credentials send the account email and
API token (HTTP basic). Data Center / Server credentials send a personal
access token (bearer). A scoped Cloud token reaches the site through
``api.atlassian.com``.

The JSM API path is ``/rest/servicedeskapi`` on Cloud and on Data Center.
"""

from collections.abc import Iterator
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
    CredentialInvalidError,
    InsufficientPermissionsError,
)
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementCredentialBinding,
)
from onyx.connectors.jira_service_management.models import (
    JsmComment,
    JsmPage,
    JsmRequest,
    JsmServiceDesk,
    JsmStatus,
)
from onyx.connectors.models import ConnectorMissingCredentialError
from onyx.connectors.outbound_http import (
    connector_http_session,
    validate_connector_url,
)
from onyx.connectors.source_operations import (
    OperationConsumes,
    SourceOperations,
    source_operation,
)
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException

logger = setup_logger()

_TIMEOUT_SECONDS: int = 60
PAGE_SIZE: int = 50
_MAX_PAGES: int = 100_000
JIRA_USER_EMAIL_KEY = "jira_user_email"
JIRA_API_TOKEN_KEY = "jira_api_token"


class _BoundedRetry(Retry):
    def get_retry_after(self, response: BaseHTTPResponse) -> float | None:
        retry_after = super().get_retry_after(response)
        if retry_after is None:
            return None
        return bound_server_wait(retry_after, "jira_service_management")


_RETRY: Retry = _BoundedRetry(
    total=8,
    backoff_factor=2,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
)


class JsmRequestError(RuntimeError):
    """JSM answered with an error status, or retries ran out."""

    def __init__(self, status_code: int | None, detail: str) -> None:
        super().__init__(
            f"Jira Service Management request failed ({status_code}): {detail}"
        )
        self.status_code = status_code


class JsmCloudIdError(ConnectorValidationError):
    """The site's tenant_info JSON holds no Atlassian cloud id."""


def validate_base_url(base_url: str) -> None:
    try:
        validate_connector_url(base_url, https_only=True)
    except (SSRFException, ValueError) as e:
        raise ConnectorValidationError(
            f"Invalid Jira Service Management URL '{base_url}': {e}"
        ) from e


def _error_detail(response: requests.Response) -> str:
    try:
        body: Any = response.json()
    except ValueError:
        return response.text[:500]
    if isinstance(body, dict):
        messages = body.get("errorMessages") or body.get("message") or body
        return str(messages)[:500]
    return str(body)[:500]


class JiraServiceManagementSourceOperations(SourceOperations):
    source = DocumentSource.JIRA_SERVICE_MANAGEMENT
    sdk_modules = ("requests",)
    config_keys = frozenset(JiraServiceManagementCredentialBinding.model_fields)

    _session_cache: tuple[requests.Session, str, str] | None = None
    _site_api_base_cache: str | None = None
    _logged_issue_updated_unavailable: bool = False

    def _binding(self) -> JiraServiceManagementCredentialBinding:
        return JiraServiceManagementCredentialBinding.model_validate(
            self.connector_specific_config or {}
        )

    def _credentials(self) -> dict[str, Any]:
        return self.credentials_provider.get_credentials()

    def _site_url(self) -> str:
        return self._binding().jira_base_url.rstrip("/")

    def _site_api_base(self) -> str:
        if self._site_api_base_cache is not None:
            return self._site_api_base_cache
        binding = self._binding()
        jira_base = binding.jira_base_url.rstrip("/")
        if not binding.scoped_token:
            self._site_api_base_cache = jira_base
            return jira_base
        try:
            resolved = scoped_url(jira_base, "jira", connector_http_session()).rstrip(
                "/"
            )
        except KeyError as e:
            raise JsmCloudIdError(
                f"{jira_base}/_edge/tenant_info returned no Atlassian cloud id."
            ) from e
        self._site_api_base_cache = resolved
        return resolved

    def _api_root(self) -> str:
        return f"{self._site_api_base()}/rest/servicedeskapi"

    def _jira_issue_root(self) -> str:
        version = "3" if self._credentials().get(JIRA_USER_EMAIL_KEY) else "2"
        return f"{self._site_api_base()}/rest/api/{version}"

    def _session(self) -> tuple[requests.Session, str, str]:
        if self._session_cache is not None:
            return self._session_cache
        binding = self._binding()
        validate_base_url(binding.jira_base_url)
        credentials = self._credentials()
        token = credentials.get(JIRA_API_TOKEN_KEY)
        if not token:
            raise ConnectorMissingCredentialError("Jira Service Management")
        api_root = self._api_root()
        session = requests.Session()
        session.headers.update({"Accept": "application/json"})
        email = credentials.get(JIRA_USER_EMAIL_KEY)
        if email:
            session.auth = (email, token)
        else:
            session.headers["Authorization"] = f"Bearer {token}"
        retry = HTTPAdapter(max_retries=_RETRY)
        session.mount(api_root, retry)
        session.mount(self._jira_issue_root(), retry)
        connector_http_session(session)
        self._session_cache = (session, api_root, self._site_url())
        return self._session_cache

    def _get_url(self, url: str, params: dict[str, str | int] | None = None) -> Any:
        session, _api_root, _site = self._session()
        try:
            response = session.get(
                url, params=params, timeout=_TIMEOUT_SECONDS, allow_redirects=False
            )
        except requests.exceptions.RetryError as e:
            raise JsmRequestError(None, f"retries exhausted on {url}") from e
        return self._read_response(response, url)

    def _get(self, path: str, params: dict[str, str | int] | None = None) -> Any:
        _session, api_root, _site = self._session()
        return self._get_url(f"{api_root}{path}", params)

    def _read_response(self, response: requests.Response, url: str) -> Any:
        if response.status_code == 401:
            raise CredentialInvalidError(
                "Jira Service Management rejected the credential. Check the "
                "account email and API token, or the personal access token."
            )
        if response.status_code == 403:
            raise InsufficientPermissionsError(
                f"The Jira Service Management account cannot read {url}: "
                f"{_error_detail(response)}"
            )
        if response.status_code == 404:
            raise JsmRequestError(404, _error_detail(response) or url)
        if response.status_code == 429:
            raise JsmRequestError(429, _error_detail(response) or "rate limited")
        if response.is_redirect:
            location = response.headers.get("Location", "")
            raise ConnectorValidationError(
                f"Jira Service Management redirected {url} to "
                f"{urlsplit(location).netloc or location}. Check the site URL."
            )
        if not response.ok:
            raise JsmRequestError(response.status_code, _error_detail(response))
        return response.json()

    def _pages(
        self, path: str, params: dict[str, str | int] | None = None
    ) -> Iterator[JsmPage]:
        start = 0
        query = dict(params or {})
        for _ in range(_MAX_PAGES):
            page = JsmPage.model_validate(
                self._get(path, {**query, "start": start, "limit": PAGE_SIZE})
            )
            yield page
            if page.is_last_page or not page.values:
                return
            start += page.limit or PAGE_SIZE
        raise RuntimeError(
            f"Jira Service Management kept paging {path} past {_MAX_PAGES} pages"
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_service_desks(self) -> list[JsmServiceDesk]:
        """Every service desk this credential can see."""
        desks: list[JsmServiceDesk] = []
        for page in self._pages("/servicedesk"):
            desks.extend(JsmServiceDesk.model_validate(raw) for raw in page.values)
        return desks

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def find_service_desk(self, project_key: str) -> JsmServiceDesk:
        """The service desk for ``project_key``. Raises when none matches."""
        wanted = project_key.strip().lower()
        for desk in self.list_service_desks():
            if (desk.project_key or "").lower() == wanted or desk.id == project_key:
                return desk
        raise ConnectorValidationError(
            f"No Jira Service Management project with key '{project_key}' is "
            "visible to this account. Check the project key, or give the "
            "account access to the service desk."
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_requests(
        self, service_desk_id: str, start: int = 0, limit: int = PAGE_SIZE
    ) -> JsmPage:
        """One page of customer requests in a service desk."""
        return JsmPage.model_validate(
            self._get(
                "/request",
                {
                    "serviceDeskId": service_desk_id,
                    "start": start,
                    "limit": limit,
                },
            )
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_request(self, issue_id_or_key: str) -> JsmRequest:
        return JsmRequest.model_validate(self._get(f"/request/{issue_id_or_key}"))

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_request_comments(self, issue_id_or_key: str) -> list[JsmComment]:
        comments: list[JsmComment] = []
        for page in self._pages(f"/request/{issue_id_or_key}/comment"):
            comments.extend(JsmComment.model_validate(raw) for raw in page.values)
        return comments

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_issue_updated(self, issue_id_or_key: str) -> str | None:
        """Jira's issue ``updated`` timestamp, or None when it cannot be read.

        A JSM-only scoped token can read service desk requests and still be
        refused by the core Jira issue API. That refusal is not a failed
        index: the caller keeps the request and skips the tighter time filter.
        """
        try:
            body = self._get_url(
                f"{self._jira_issue_root()}/issue/{issue_id_or_key}",
                {"fields": "updated"},
            )
        except InsufficientPermissionsError:
            self._log_issue_updated_unavailable()
            return None
        except JsmRequestError as e:
            if e.status_code != 404:
                raise
            self._log_issue_updated_unavailable()
            return None
        fields = body.get("fields") if isinstance(body, dict) else None
        if not isinstance(fields, dict):
            return None
        updated = fields.get("updated")
        return updated if isinstance(updated, str) and updated else None

    def _log_issue_updated_unavailable(self) -> None:
        if self._logged_issue_updated_unavailable:
            return
        self._logged_issue_updated_unavailable = True
        logger.info(
            "Jira issue updated time is unavailable to this credential. "
            "Incremental runs keep requests whose update time cannot be read."
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_request_status(self, issue_id_or_key: str) -> JsmStatus | None:
        page = JsmPage.model_validate(
            self._get(f"/request/{issue_id_or_key}/status", {"start": 0, "limit": 1})
        )
        if not page.values:
            return None
        return JsmStatus.model_validate(page.values[0])
