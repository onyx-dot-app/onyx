"""The Jira Service Management source-operations gateway: every servicedeskapi
call goes through here, and the Jira REST calls compose the Jira gateway.

A JSM request is a Jira issue, so JQL search and bulk fetch run through a
``JiraSourceOperations`` built from the same credential and config. The
servicedeskapi endpoints (service desks, request comments, attachments) are
plain REST calls with the same basic or bearer auth.

Operations return the raw JSON of the API. They raise ``JsmApiError`` for an
error response, so callers never handle ``requests`` exceptions. A Jira
delegating operation raises the JSM twin of the Jira gateway's error, keeping
the status, method, URL, and body.
"""

import contextlib
import threading
from collections.abc import Iterator, Mapping
from typing import Any
from urllib.parse import urlparse

import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.cross_connector_utils.miscellaneous_utils import scoped_url
from onyx.connectors.exceptions import SourceApiError
from onyx.connectors.jira.models import JiraIssueIdPage, JiraSampledIssue
from onyx.connectors.jira.source_operations import (
    JiraApiError,
    JiraSourceOperations,
    JiraTimeoutError,
    is_cloud_gateway,
)
from onyx.connectors.jsm.config import JsmCredentialBinding
from onyx.connectors.jsm.models import (
    JsmAttachmentPage,
    JsmCommentPage,
    JsmServiceDeskPage,
)
from onyx.connectors.outbound_http import connector_http_session
from onyx.connectors.source_operations import (
    OperationConsumes,
    SourceOperations,
    source_operation,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()

JIRA_USER_EMAIL_KEY = "jira_user_email"
JIRA_API_TOKEN_KEY = "jira_api_token"

# servicedeskapi paging caps.
_SERVICEDESKAPI_MAX_LIMIT = 100
_COMMENT_PAGE_SIZE = 50
_ATTACHMENT_PAGE_SIZE = 100
# Matches the Jira connector's enhanced-search id cap.
_MAX_RESULTS_FETCH_IDS = 5000
# Issue ids the sample search reads, like the Jira connector's. An issue can
# leave the scope between the search and the fetch, so the sample fetches a
# few and reads the first.
_SAMPLE_ISSUE_IDS = 5
# Connect and read timeout of every servicedeskapi request.
_REQUEST_TIMEOUT_SECONDS = (10, 60)
# Connect and read timeout of each request of the ``fast=True`` client.
_FAST_TIMEOUT_SECONDS = 10


class JsmApiError(SourceApiError):
    """A Jira Service Management call returned an error response.
    ``status_code`` is None when the error has no HTTP status, and ``body``
    when it has no body."""


class JsmTimeoutError(JsmApiError):
    """A ``fast=True`` call got no answer within its request timeout."""


class JsmUnencryptedSiteError(JsmApiError):
    """The site URL is not HTTPS, so the credential would travel in the
    clear. The request stops before it attaches the authentication."""


def _unencrypted_site_error(jsm_base_url: str) -> JsmUnencryptedSiteError:
    return JsmUnencryptedSiteError(
        f"Jira Service Management site URL is not HTTPS, so the credential "
        f"would be sent in the clear: {jsm_base_url}. Use an HTTPS site URL.",
        status_code=None,
        url=jsm_base_url,
    )


def _translate_jira_error(error: JiraApiError) -> JsmApiError:
    """Re-raises a delegated Jira error as its JSM twin, keeping the status,
    method, URL, body, and the timeout subtype."""
    jsm_error: type[JsmApiError] = (
        JsmTimeoutError if isinstance(error, JiraTimeoutError) else JsmApiError
    )
    raise jsm_error(
        str(error),
        status_code=error.status_code,
        method=error.method,
        url=error.url,
        body=error.body,
    ) from error


def _error_text(error: Exception) -> str | None:
    if isinstance(error, requests.HTTPError) and error.response is not None:
        return error.response.text
    return None


def _issue_label(issue: dict[str, Any]) -> str:
    return str(issue.get("key") or issue.get("id") or "?")


@contextlib.contextmanager
def _translate_errors(*, fast: bool = False) -> Iterator[None]:
    """Raises ``JsmApiError`` for HTTP error responses and, when ``fast``,
    ``JsmTimeoutError`` for a request timeout."""
    try:
        yield
    except requests.HTTPError as e:
        raise JsmApiError(
            str(e),
            status_code=e.response.status_code if e.response is not None else None,
            method=e.request.method if e.request is not None else None,
            url=e.response.url if e.response is not None else None,
            body=_error_text(e),
        ) from e
    except requests.Timeout as e:
        if not fast:
            raise
        raise JsmTimeoutError(
            f"Jira Service Management did not answer within "
            f"{_FAST_TIMEOUT_SECONDS}s: {e}",
            status_code=None,
            method=e.request.method if e.request is not None else None,
            url=e.request.url if e.request is not None else None,
        ) from e


@contextlib.contextmanager
def _translate_jira_errors() -> Iterator[None]:
    """Raises the JSM twin of a delegated Jira API error: ``JsmApiError``,
    or ``JsmTimeoutError`` for the timeout subtype, keeping the status,
    method, URL, and body."""
    try:
        yield
    except JiraApiError as e:
        _translate_jira_error(e)


class JsmSourceOperations(SourceOperations):
    source = DocumentSource.JSM
    # The gateway composes the Jira gateway, which owns the ``jira`` SDK.
    sdk_modules = ("jira",)
    # The gateway reads only the credential-bound fields (site URL, scoped
    # token).
    config_keys = frozenset(JsmCredentialBinding.model_fields)

    _cached_jira: JiraSourceOperations | None = None
    _cached_session: requests.Session | None = None

    def _build_lock(self) -> threading.Lock:
        """This gateway's lock against duplicate builds. The instance key
        differs from the method name: ``vars`` shadows the method when both
        share the name."""
        return vars(self).setdefault("_build_guard", threading.Lock())

    def _binding(self) -> JsmCredentialBinding:
        return JsmCredentialBinding.model_validate(self.connector_specific_config or {})

    def _credentials(self) -> dict[str, Any]:
        return self.credentials_provider.get_credentials()

    def _api_url(self) -> str:
        """The URL the servicedeskapi calls use. Scoped tokens go through
        ``api.atlassian.com``; resolving its cloud id raises
        ``requests.HTTPError`` on an error response and ``ValueError`` on an
        answer that is not JSON. A non-HTTPS site stops here: the credential
        would travel in the clear."""
        binding: JsmCredentialBinding = self._binding()
        jsm_base: str = binding.jsm_base_url.rstrip("/")
        if urlparse(jsm_base).scheme != "https":
            raise _unencrypted_site_error(jsm_base)
        if not binding.scoped_token:
            return jsm_base
        return scoped_url(jsm_base, "jira", connector_http_session())

    def _session(self) -> requests.Session:
        cached: requests.Session | None = self._cached_session
        if cached is not None:
            return cached
        with self._build_lock():
            cached = self._cached_session
            if cached is None:
                session = connector_http_session(requests.Session())
                self._cached_session = session
                return session
            return cached

    def _request(
        self, path: str, params: Mapping[str, Any], *, fast: bool = False
    ) -> dict[str, Any]:
        """GET ``{api_url}/rest/servicedeskapi/{path}`` with the credential's
        auth and return the JSON body."""
        credentials: dict[str, Any] = self._credentials()
        api_token: str = credentials[JIRA_API_TOKEN_KEY]
        # Basic auth for a Cloud credential (account email), bearer token for
        # a Server / Data Center personal access token. The fast request
        # holds only a connect and read timeout, so a slow or unreachable JSM
        # cannot hold a capability check.
        timeout: tuple[int, int] | int = (
            _FAST_TIMEOUT_SECONDS if fast else _REQUEST_TIMEOUT_SECONDS
        )
        request_kwargs: dict[str, Any] = {
            "params": dict(params),
            "timeout": timeout,
        }
        if JIRA_USER_EMAIL_KEY in credentials:
            request_kwargs["auth"] = (credentials[JIRA_USER_EMAIL_KEY], api_token)
        else:
            request_kwargs["headers"] = {"Authorization": f"Bearer {api_token}"}
        with _translate_errors(fast=fast):
            # The URL resolves inside the translation context: a scoped
            # token's cloud-id lookup can raise an HTTP error response.
            url = f"{self._api_url()}/rest/servicedeskapi/{path.lstrip('/')}"
            response: requests.Response = self._session().get(url, **request_kwargs)
            response.raise_for_status()
            body: dict[str, Any] = response.json()
        return body

    def _get_page(
        self, path: str, *, start: int, limit: int, fast: bool = False
    ) -> dict[str, Any]:
        """One page of a servicedeskapi listing: the raw JSON body with its
        ``values`` and ``isLastPage``."""
        return self._request(path, {"start": start, "limit": limit}, fast=fast)

    def _jira_operations(self) -> JiraSourceOperations:
        cached: JiraSourceOperations | None = self._cached_jira
        if cached is not None:
            return cached
        with self._build_lock():
            cached = self._cached_jira
            if cached is None:
                binding: JsmCredentialBinding = self._binding()
                # The Jira gateway binds its site under jira_base_url, the JSM
                # credential names it jsm_base_url. Translate at the seam.
                cached = JiraSourceOperations(
                    credentials_provider=self.credentials_provider,
                    connector_specific_config={
                        "jira_base_url": binding.jsm_base_url,
                        "scoped_token": binding.scoped_token,
                    },
                )
                self._cached_jira = cached
        return cached

    def _delegated(self) -> JiraSourceOperations:
        """The composed Jira gateway for the Jira REST operations. A
        non-HTTPS site stops here: the credential would travel in the clear,
        before the gateway builds its client."""
        jsm_base: str = self._binding().jsm_base_url
        if urlparse(jsm_base).scheme != "https":
            raise _unencrypted_site_error(jsm_base)
        return self._jira_operations()

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_service_desks(
        self,
        *,
        start: int = 0,
        limit: int = _SERVICEDESKAPI_MAX_LIMIT,
        fast: bool = False,
    ) -> JsmServiceDeskPage:
        """One page of the service desks the credential can see
        (``GET /rest/servicedeskapi/servicedesk``)."""
        body: dict[str, Any] = self._get_page(
            "servicedesk", start=start, limit=limit, fast=fast
        )
        desks: Any = body.get("values", [])
        return JsmServiceDeskPage(
            desks=[desk for desk in desks if isinstance(desk, dict)],
            is_last_page=bool(body.get("isLastPage", True)),
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_service_desk_project_keys(self, *, fast: bool = False) -> list[str]:
        """Every project key behind a service desk the credential can see,
        de-duplicated, in listing order."""
        keys: list[str] = []
        seen: set[str] = set()
        start = 0
        while True:
            page: JsmServiceDeskPage = self.list_service_desks(
                start=start, limit=_SERVICEDESKAPI_MAX_LIMIT, fast=fast
            )
            for desk in page.desks:
                project_key: Any = desk.get("projectKey")
                if isinstance(project_key, str) and project_key not in seen:
                    seen.add(project_key)
                    keys.append(project_key)
            if page.is_last_page:
                break
            start += len(page.desks)
        return keys

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_request_comments(
        self,
        *,
        request_key: str,
        start: int = 0,
        limit: int = _COMMENT_PAGE_SIZE,
        fast: bool = False,
    ) -> JsmCommentPage:
        """One page of a request's comments
        (``GET /rest/servicedeskapi/request/{issueIdOrKey}/comment``), which
        include the internal comments the Jira issue view hides."""
        body: dict[str, Any] = self._get_page(
            f"request/{request_key}/comment", start=start, limit=limit, fast=fast
        )
        comments: Any = body.get("values", [])
        return JsmCommentPage(
            comments=[comment for comment in comments if isinstance(comment, dict)],
            is_last_page=bool(body.get("isLastPage", True)),
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_request_attachments(
        self,
        *,
        request_key: str,
        start: int = 0,
        limit: int = _ATTACHMENT_PAGE_SIZE,
        fast: bool = False,
    ) -> JsmAttachmentPage:
        """One page of a request's attachment metadata
        (``GET /rest/servicedeskapi/request/{issueIdOrKey}/attachment``)."""
        body: dict[str, Any] = self._get_page(
            f"request/{request_key}/attachment", start=start, limit=limit, fast=fast
        )
        attachments: Any = body.get("values", [])
        return JsmAttachmentPage(
            attachments=[
                attachment for attachment in attachments if isinstance(attachment, dict)
            ],
            is_last_page=bool(body.get("isLastPage", True)),
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def list_request_types(
        self, *, service_desk_id: str, start: int = 0, fast: bool = False
    ) -> list[dict[str, Any]]:
        """Every request type of a service desk
        (``GET /rest/servicedeskapi/servicedesk/{serviceDeskId}/requesttype``)."""
        types: list[dict[str, Any]] = []
        while True:
            body: dict[str, Any] = self._get_page(
                f"servicedesk/{service_desk_id}/requesttype",
                start=start,
                limit=_SERVICEDESKAPI_MAX_LIMIT,
                fast=fast,
            )
            values: Any = body.get("values", [])
            types.extend(value for value in values if isinstance(value, dict))
            if body.get("isLastPage", True):
                break
            start += len(values)
        return types

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def is_cloud(self, *, fast: bool = False) -> bool:  # noqa: ARG002
        """True when the credential uses the Jira Cloud APIs, so the JQL
        search takes the enhanced-search path. The flag exists so the checks
        can call every operation the same way; the answer reads the
        credential, not the network."""
        return is_cloud_gateway(self._jira_operations())

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def search_issue_ids(
        self,
        *,
        jql: str,
        next_page_token: str | None = None,
        max_results: int = _MAX_RESULTS_FETCH_IDS,
        fast: bool = False,
    ) -> JiraIssueIdPage:
        """One page of issue ids from the Cloud enhanced JQL search
        (``search/jql``), through the composed Jira gateway."""
        jira: JiraSourceOperations = self._delegated()
        with _translate_jira_errors():
            return jira.search_issue_ids(
                jql=jql,
                next_page_token=next_page_token,
                max_results=max_results,
                fast=fast,
            )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def sample_issue(
        self, *, jql: str, max_results: int = _SAMPLE_ISSUE_IDS, fast: bool = False
    ) -> JiraSampledIssue:
        """The first issue the JQL query matches, through the API family the
        credential uses. None when the query matches no issue. ``issue`` is
        None when the fetch returned none of the matched ids."""
        if self.is_cloud(fast=fast):
            page: JiraIssueIdPage = self.search_issue_ids(
                jql=jql, max_results=max_results, fast=fast
            )
            if not page.issue_ids:
                return JiraSampledIssue(issue=None, issue_ids=[])
            issues: list[dict[str, Any]] = self.bulk_fetch_issues(
                issue_ids=page.issue_ids, fast=fast
            )
            return JiraSampledIssue(
                issue=issues[0] if issues else None, issue_ids=page.issue_ids
            )
        issues = self.search_issues(jql=jql, start_at=0, max_results=1, fast=fast)
        return JiraSampledIssue(
            issue=issues[0] if issues else None,
            issue_ids=[_issue_label(issues[0])] if issues else [],
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def bulk_fetch_issues(
        self,
        *,
        issue_ids: list[str],
        fields: str | None = None,
        fast: bool = False,
    ) -> list[dict[str, Any]]:
        """The raw issues for these ids (``issue/bulkfetch``), through the
        composed Jira gateway."""
        jira: JiraSourceOperations = self._delegated()
        with _translate_jira_errors():
            return jira.bulk_fetch_issues(issue_ids=issue_ids, fields=fields, fast=fast)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def search_issues(
        self,
        *,
        jql: str,
        start_at: int,
        max_results: int,
        fields: str | None = None,
        fast: bool = False,
    ) -> list[dict[str, Any]]:
        """One offset page of raw issues from the v2 JQL search (Server /
        Data Center), through the composed Jira gateway."""
        jira: JiraSourceOperations = self._delegated()
        with _translate_jira_errors():
            return jira.search_issues(
                jql=jql,
                start_at=start_at,
                max_results=max_results,
                fields=fields,
                fast=fast,
            )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def get_project(self, *, project_key: str, fast: bool = False) -> dict[str, Any]:
        """One project, through the composed Jira gateway."""
        jira: JiraSourceOperations = self._delegated()
        with _translate_jira_errors():
            return jira.get_project(project_key=project_key, fast=fast)

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_projects(self, *, fast: bool = False) -> list[dict[str, Any]]:
        """The projects the credential can browse, through the composed Jira
        gateway."""
        jira: JiraSourceOperations = self._delegated()
        with _translate_jira_errors():
            return jira.list_projects(fast=fast)
