"""The Jira source-operations gateway: every Jira API call goes through here.

A credential with an account email is a Cloud credential (basic auth, REST v3).
A credential with a token only is a Server / Data Center personal access token
(bearer auth, REST v2). A scoped API token reaches Cloud through
``api.atlassian.com``.

Operations return the raw JSON of the Jira API. They raise ``JiraApiError`` for
an error response, so callers never handle ``jira`` SDK exceptions.

Capability checks call operations with ``fast=True``: a separate client with a
request timeout and no retries, so a slow or unreachable Jira cannot hold a
check. Indexing and permission sync use the default client: no timeout, the
SDK's retries, and retries of server errors.
"""

import contextlib
import threading
from collections.abc import Iterator, Mapping
from http import HTTPStatus
from typing import Any

import requests
from jira import JIRA
from jira.exceptions import JIRAError
from more_itertools import chunked
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from onyx.configs.constants import DocumentSource
from onyx.connectors.capabilities import CredentialCapability
from onyx.connectors.cross_connector_utils.miscellaneous_utils import scoped_url
from onyx.connectors.exceptions import SourceApiError
from onyx.connectors.jira.config import JiraCredentialBinding
from onyx.connectors.jira.models import JiraGroupPage, JiraIssueIdPage
from onyx.connectors.jira.utils import JIRA_CLOUD_API_VERSION, JIRA_SERVER_API_VERSION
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

_MAX_RESULTS_FETCH_IDS = 5000
# https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issues/
_JIRA_BULK_FETCH_LIMIT = 100
_GROUP_PICKER_MAX_RESULTS = 9999
# Connect and read timeout of each request of the ``fast=True`` client.
_FAST_TIMEOUT_SECONDS = 10
# The SDK's defaults, which indexing keeps: no timeout, 3 retries.
_INDEXING_TIMEOUT_SECONDS: int | None = None
_INDEXING_MAX_RETRIES = 3


class _ServerErrorRetry(Retry):
    """Retries only the statuses that the SDK does not. The SDK retries a 429,
    and a 503 with a Retry-After, and both layers together would multiply the
    requests."""

    def is_retry(
        self, method: str, status_code: int, has_retry_after: bool = False
    ) -> bool:
        if status_code == HTTPStatus.SERVICE_UNAVAILABLE and has_retry_after:
            return False
        return super().is_retry(method, status_code, has_retry_after)


# Every call only reads, so a repeated POST is safe. The waits are 0, 2 and 4
# seconds: a Retry-After on these statuses could hold a worker for hours.
_SERVER_ERROR_RETRY = _ServerErrorRetry(
    total=3,
    connect=0,
    read=False,
    backoff_factor=1,
    status_forcelist=[500, 502, 503, 504],
    allowed_methods=["GET", "POST"],
    respect_retry_after_header=False,
    raise_on_status=False,
)


class JiraCloudIdError(Exception):
    """The site's ``tenant_info`` JSON holds no Atlassian cloud id: it is not
    a Jira Cloud site a scoped token can use."""


class JiraApiError(SourceApiError):
    """A Jira API call returned an error response, or (``JiraTimeoutError``)
    no answer in time. ``status_code`` is None when the error has no HTTP
    status, and ``body`` when it has no body."""


class JiraTimeoutError(JiraApiError):
    """A ``fast=True`` call got no answer within its request timeout."""


def rest_api_version(credentials: Mapping[str, Any]) -> str:
    """The REST API version a credential uses: Cloud with an account email,
    Server / Data Center without one."""
    if JIRA_USER_EMAIL_KEY in credentials:
        return JIRA_CLOUD_API_VERSION
    return JIRA_SERVER_API_VERSION


def is_cloud_credential(credentials: Mapping[str, Any]) -> bool:
    """True when the credential uses the Cloud APIs (enhanced search, bulk
    fetch, account ids)."""
    return rest_api_version(credentials) == JIRA_CLOUD_API_VERSION


def _error_text(error: Exception) -> str | None:
    if isinstance(error, JIRAError):
        text: Any = error.text
        return text if isinstance(text, str) or text is None else str(text)
    if isinstance(error, requests.HTTPError) and error.response is not None:
        return error.response.text
    return None


@contextlib.contextmanager
def _translate_errors(*, fast: bool = False) -> Iterator[None]:
    """Raises ``JiraApiError`` for SDK and HTTP error responses, and, when
    ``fast``, ``JiraTimeoutError`` for a request timeout."""
    try:
        yield
    except JIRAError as e:
        # ``str(e)`` prints the request and response headers, which hold the
        # credential (Basic auth) and session cookies. So the message is not
        # ``str(e)``, and ``from None`` keeps the SDK error, with its text,
        # out of the stored stack trace.
        raise JiraApiError(
            f"JiraError HTTP {e.status_code}",
            status_code=e.status_code,
            method=(
                e.response.request.method
                if e.response is not None and e.response.request is not None
                else None
            ),
            url=e.url,
            body=_error_text(e),
        ) from None
    except requests.HTTPError as e:
        raise JiraApiError(
            str(e),
            status_code=e.response.status_code if e.response is not None else None,
            method=e.request.method if e.request is not None else None,
            url=e.response.url if e.response is not None else None,
            body=_error_text(e),
        ) from e
    except requests.Timeout as e:
        if not fast:
            raise
        raise JiraTimeoutError(
            f"Jira did not answer within {_FAST_TIMEOUT_SECONDS}s: {e}",
            status_code=None,
            method=e.request.method if e.request is not None else None,
            url=e.request.url if e.request is not None else None,
        ) from e


def _bulk_fetch_request(
    client: JIRA, issue_ids: list[str], fields: str | None
) -> list[dict[str, Any]]:
    """Raw POST to the bulkfetch endpoint. Returns the list of raw issue dicts."""
    payload: dict[str, Any] = {
        "issueIdsOrKeys": issue_ids,
        "fields": fields.split(",") if fields else ["*all"],
    }
    resp: requests.Response = client._session.post(  # ty: ignore[unresolved-attribute]
        client._get_url("issue/bulkfetch"), json=payload
    )
    body: dict[str, Any] = resp.json()
    issue_errors: Any = body.get("issueErrors")
    if issue_errors:
        logger.warning(
            "Jira bulk fetch reported errors for %s issue(s): %s",
            len(issue_errors),
            issue_errors,
        )
    return body["issues"]


def _bulk_fetch_batch(
    client: JIRA, issue_ids: list[str], fields: str | None
) -> list[dict[str, Any]]:
    """Fetches one batch (at most ``_JIRA_BULK_FETCH_LIMIT`` issues). On a
    JSONDecodeError, bisects until it succeeds or reaches size 1."""
    try:
        return _bulk_fetch_request(client, issue_ids, fields)
    except requests.exceptions.JSONDecodeError:
        if len(issue_ids) <= 1:
            logger.exception(
                "Jira bulk-fetch response for issue(s) %s could not be decoded as JSON (response too large or truncated).",
                issue_ids,
            )
            raise

        mid: int = len(issue_ids) // 2
        logger.warning(
            "Jira bulk-fetch JSON decode failed for batch of %s issues. Splitting into sub-batches of %s and %s.",
            len(issue_ids),
            mid,
            len(issue_ids) - mid,
        )
        left: list[dict[str, Any]] = _bulk_fetch_batch(client, issue_ids[:mid], fields)
        right: list[dict[str, Any]] = _bulk_fetch_batch(client, issue_ids[mid:], fields)
        return left + right


# The Service Desk API lives outside the versioned Jira REST root
# (``{server}/rest/servicedeskapi/...``), so the SDK default
# ``{server}/rest/{rest_path}/{rest_api_version}/{path}`` cannot reach it.
# For scoped (OAuth 2.0) tokens the client server is already the
# ``api.atlassian.com/ex/jira/{cloudId}`` gateway, under which the Service
# Desk API is exposed as well.
_SERVICEDESK_BASE_URL = "{server}/rest/servicedeskapi/{path}"


class JiraSourceOperations(SourceOperations):
    source = DocumentSource.JIRA
    sdk_modules = ("jira",)
    # The gateway reads only the credential-bound fields (site URL, scoped
    # token).
    config_keys = frozenset(JiraCredentialBinding.model_fields)

    _cached_client: JIRA | None = None
    _cached_fast_client: JIRA | None = None

    def _client_build_lock(self) -> threading.Lock:
        """This gateway's lock against duplicate builds; a build makes remote
        calls (serverInfo, and tenant_info for scoped tokens)."""
        return vars(self).setdefault("_build_lock", threading.Lock())

    def _binding(self) -> JiraCredentialBinding:
        return JiraCredentialBinding.model_validate(
            self.connector_specific_config or {}
        )

    def _credentials(self) -> dict[str, Any]:
        return self.credentials_provider.get_credentials()

    def _is_cloud(self) -> bool:
        return is_cloud_credential(self._credentials())

    def _api_url(self) -> str:
        """The URL the client calls. Scoped tokens go through
        ``api.atlassian.com``; resolving its cloud id (``tenant_info``) raises
        ``requests.HTTPError`` on an error response, ``ValueError`` on an
        answer that is not JSON, and ``JiraCloudIdError`` when the JSON holds
        no cloud id."""
        binding: JiraCredentialBinding = self._binding()
        jira_base: str = binding.jira_base_url.rstrip("/")
        if not binding.scoped_token:
            return jira_base
        try:
            return scoped_url(jira_base, "jira", connector_http_session())
        except KeyError as e:
            raise JiraCloudIdError(
                f"{jira_base}/_edge/tenant_info returned no Atlassian cloud id."
            ) from e

    def _build_client(self, api_url: str, *, fast: bool) -> JIRA:
        credentials: dict[str, Any] = self._credentials()
        api_token: str = credentials[JIRA_API_TOKEN_KEY]
        options: dict[str, str | bool | Any] = {
            "rest_api_version": rest_api_version(credentials)
        }
        # The SDK retries a connection error, 429 and 503 with sleeps of up to
        # a minute; the fast client raises at once.
        timeout: int | None = (
            _FAST_TIMEOUT_SECONDS if fast else _INDEXING_TIMEOUT_SECONDS
        )
        max_retries: int = 0 if fast else _INDEXING_MAX_RETRIES
        auth: dict[str, Any] = (
            {"basic_auth": (credentials[JIRA_USER_EMAIL_KEY], api_token)}
            if JIRA_USER_EMAIL_KEY in credentials
            else {"token_auth": api_token}
        )
        # The SDK sends its serverInfo request from the constructor, so the
        # client is built without it, guarded, and then reads it.
        client = JIRA(
            server=api_url,
            options=options,
            timeout=timeout,
            max_retries=max_retries,
            get_server_info=False,
            **auth,
        )
        if not fast:
            client._session.mount(  # ty: ignore[unresolved-attribute]
                api_url, HTTPAdapter(max_retries=_SERVER_ERROR_RETRY)
            )
        connector_http_session(client._session)
        server_info: dict[str, Any] = client.server_info()
        client._version = tuple(server_info["versionNumbers"])
        client.deploymentType = server_info.get("deploymentType")
        return client

    def _client(self, *, fast: bool = False) -> JIRA:
        cached: JIRA | None = self._cached_fast_client if fast else self._cached_client
        if cached is not None:
            return cached
        with self._client_build_lock():
            cached = self._cached_fast_client if fast else self._cached_client
            if cached is None:
                api_url: str = self._api_url()
                with _translate_errors(fast=fast):
                    cached = self._build_client(api_url, fast=fast)
                if fast:
                    self._cached_fast_client = cached
                else:
                    self._cached_client = cached
        return cached

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_myself(self, *, fast: bool = False) -> dict[str, Any]:
        """Returns the user the credential acts as (``myself``)."""
        with _translate_errors(fast=fast):
            return self._client(fast=fast).myself()

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_projects(self, *, fast: bool = False) -> list[dict[str, Any]]:
        """Returns the projects the credential can browse."""
        with _translate_errors(fast=fast):
            return [project.raw for project in self._client(fast=fast).projects()]

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def get_project(self, *, project_key: str, fast: bool = False) -> dict[str, Any]:
        """Returns one project. Raises ``JiraApiError`` (404) when it does not
        exist or the credential cannot browse it."""
        with _translate_errors(fast=fast):
            return self._client(fast=fast).project(project_key).raw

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
        """Cloud only: one page of issue ids from the enhanced JQL search
        (``search/jql``). The SDK does not support this endpoint."""
        # https://community.atlassian.com/forums/Jira-articles/
        # Avoiding-Pitfalls-A-Guide-to-Smooth-Migration-to-Enhanced-JQL/ba-p/2985433
        client: JIRA = self._client(fast=fast)
        params: dict[str, str | int | None] = {
            "jql": jql,
            "maxResults": max_results,
            "nextPageToken": next_page_token,
            "fields": "id",
        }
        with _translate_errors(fast=fast):
            response: requests.Response = client._session.get(  # ty: ignore[unresolved-attribute]
                client._get_url("search/jql"), params=params
            )
            response.raise_for_status()
            response_json: dict[str, Any] = response.json()
        return JiraIssueIdPage(
            issue_ids=[str(issue["id"]) for issue in response_json["issues"]],
            next_page_token=response_json.get("nextPageToken"),
        )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.BOTH,
    )
    def bulk_fetch_issues(
        self, *, issue_ids: list[str], fields: str | None = None, fast: bool = False
    ) -> list[dict[str, Any]]:
        """Cloud only: the raw issues for these ids (``issue/bulkfetch``), in
        batches of at most 100. ``fields`` is a comma-separated list; None
        fetches all fields."""
        client: JIRA = self._client(fast=fast)
        raw_issues: list[dict[str, Any]] = []
        for batch in chunked(issue_ids, _JIRA_BULK_FETCH_LIMIT):
            try:
                with _translate_errors(fast=fast):
                    raw_issues.extend(_bulk_fetch_batch(client, list(batch), fields))
            except Exception as e:
                logger.error("Error fetching issues: %s", e)
                raise
        returned_ids: set[str] = {str(issue.get("id")) for issue in raw_issues}
        missing_ids: list[str] = [
            issue_id for issue_id in issue_ids if issue_id not in returned_ids
        ]
        if missing_ids:
            # The search matched these issues, but they were deleted, moved, or
            # made unreadable before the fetch. This run indexes none of them.
            logger.warning(
                "Jira bulk fetch returned %s of %s requested issues; skipped ids: %s",
                len(raw_issues),
                len(issue_ids),
                missing_ids,
            )
        return raw_issues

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
        """Server / Data Center only: one offset page of raw issues from the v2
        JQL search. Cloud removed this API."""
        logger.debug(
            "Fetching Jira issues with JQL: %s, starting at %s, max results: %s",
            jql,
            start_at,
            max_results,
        )
        with _translate_errors(fast=fast):
            issues: Any = self._client(fast=fast).search_issues(
                jql_str=jql,
                startAt=start_at,
                maxResults=max_results,
                fields=fields,
            )
        raw_issues: list[dict[str, Any]] = []
        for issue in issues:
            if not isinstance(issue.raw, dict):
                raise RuntimeError(f"Found Jira object not of type Issue: {issue}")
            raw_issues.append(issue.raw)
        return raw_issues

    @source_operation(
        capabilities={CredentialCapability.DOC_PERMISSION_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_project_permission_scheme(
        self, *, project_key: str, fast: bool = False
    ) -> dict[str, Any]:
        """Returns the permission scheme of a project with its grants and
        expanded users. Needs the Administer Projects permission on the
        project, or Administer Jira."""
        with _translate_errors(fast=fast):
            return (
                self._client(fast=fast)
                .project_permissionscheme(project=project_key)
                .raw
            )

    @source_operation(
        capabilities={CredentialCapability.DOC_PERMISSION_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_project_role(
        self, *, project_key: str, role_id: str, fast: bool = False
    ) -> dict[str, Any]:
        """Returns a project role with its actors (users and groups)."""
        with _translate_errors(fast=fast):
            return (
                self._client(fast=fast)
                .project_role(project=project_key, id=role_id)
                .raw
            )

    @source_operation(
        capabilities={CredentialCapability.DOC_PERMISSION_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_user(self, *, user_id: str, fast: bool = False) -> dict[str, Any]:
        """Returns a user: ``user_id`` is the accountId on Cloud and the
        username on Server / Data Center."""
        with _translate_errors(fast=fast):
            return self._client(fast=fast).user(id=user_id).raw

    @source_operation(
        capabilities={CredentialCapability.EXTERNAL_GROUP_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def list_groups(self, *, fast: bool = False) -> JiraGroupPage:
        """Returns the group names from ``groups/picker``, sorted."""
        with _translate_errors(fast=fast):
            # The public ``JIRA.groups()`` drops ``total``, which shows whether
            # the listing was cut off.
            response: dict[str, Any] = self._client(fast=fast)._get_json(
                "groups/picker", params={"maxResults": _GROUP_PICKER_MAX_RESULTS}
            )
        return JiraGroupPage(
            group_names=sorted(group["name"] for group in response["groups"]),
            total=response.get("total"),
        )

    @source_operation(
        capabilities={CredentialCapability.EXTERNAL_GROUP_SYNC},
        consumes=OperationConsumes.CREDENTIAL,
    )
    def get_group_members_page(
        self,
        *,
        group_name: str,
        start_at: int,
        max_results: int,
        fast: bool = False,
    ) -> dict[str, Any]:
        """Returns one page of the active members of a group
        (``group/member``, Jira 6.0+). The deprecated ``GET /group`` that the SDK
        uses is gone in Jira Server 10.3+
        (https://github.com/pycontribs/jira/pull/2356)."""
        with _translate_errors(fast=fast):
            return self._client(fast=fast)._get_json(
                "group/member",
                params={
                    "groupname": group_name,
                    "includeInactiveUsers": "false",
                    "startAt": start_at,
                    "maxResults": max_results,
                },
            )

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested="JSM portal enrichment is exercised by the Jira Service "
        "Management connector's unit tests, not by a capability check.",
    )
    def get_service_desk_request(
        self, *, issue_key: str, fast: bool = True
    ) -> dict[str, Any] | None:
        """Returns the Jira Service Management customer-request view of an
        issue (``servicedeskapi/request``), or ``None`` when the issue is not
        a service desk request or JSM is not reachable with this credential.
        Best effort by design: enrichment must never fail an indexing run."""
        try:
            with _translate_errors(fast=fast):
                payload = self._client(fast=fast)._get_json(
                    f"request/{issue_key}",
                    # Without the expand the response carries only
                    # requestTypeId, not the requestType object.
                    params={"expand": "requestType"},
                    base=_SERVICEDESK_BASE_URL,
                )
        # JiraCloudIdError (tenant_info without a cloud id) and ValueError
        # (tenant_info answer that is not JSON) come from the cloud-id lookup
        # inside _api_url, which _translate_errors does not convert.
        except (
            JiraApiError,
            JiraCloudIdError,
            ValueError,
            JIRAError,
            requests.RequestException,
        ):
            return None
        return dict(payload) if isinstance(payload, Mapping) else None

    @source_operation(
        capabilities={CredentialCapability.INDEXING},
        consumes=OperationConsumes.CREDENTIAL,
        untested="JSM SLA enrichment is exercised by the Jira Service "
        "Management connector's unit tests, not by a capability check.",
    )
    def get_service_desk_sla(
        self, *, issue_key: str, fast: bool = True
    ) -> dict[str, Any] | None:
        """Returns the paginated SLA information of a service desk request
        (``servicedeskapi/request/{key}/sla``), or ``None`` when unavailable.
        On partial pagination failures, returns collected values with
        ``isLastPage=False`` so callers know the result is incomplete."""
        all_values: list[Any] = []
        start = 0

        for page_num in range(_MAX_SERVICE_DESK_SLA_PAGES):
            try:
                with _translate_errors(fast=fast):
                    client = self._client(fast=fast)
                    if start == 0:
                        page = client._get_json(
                            f"request/{issue_key}/sla", base=_SERVICEDESK_BASE_URL
                        )
                    else:
                        page = client._get_json(
                            f"request/{issue_key}/sla",
                            params={"start": start},
                            base=_SERVICEDESK_BASE_URL,
                        )
            except (
                JiraApiError,
                JiraCloudIdError,
                ValueError,
                JIRAError,
                requests.RequestException,
            ):
                if page_num == 0:
                    return None
                return {"values": all_values, "isLastPage": False}

            if not isinstance(page, Mapping):
                if page_num == 0:
                    return None
                return {"values": all_values, "isLastPage": False}

            page_values = page.get("values")
            if not isinstance(page_values, list):
                if page_num == 0 and not sla_payload_has_more_pages(page):
                    return dict(page)
                return {"values": all_values, "isLastPage": False}

            raw_start = page.get("start")
            page_start = (
                raw_start
                if isinstance(raw_start, int) and not isinstance(raw_start, bool)
                else start
            )
            if page_start < start:
                return {"values": all_values, "isLastPage": False}

            all_values.extend(page_values)
            if not sla_payload_has_more_pages(page):
                return {"values": all_values, "isLastPage": True}

            if not page_values:
                return {"values": all_values, "isLastPage": False}

            next_start = page_start + len(page_values)
            if next_start <= start:
                return {"values": all_values, "isLastPage": False}
            start = next_start

        return {"values": all_values, "isLastPage": False}


_MAX_SERVICE_DESK_SLA_PAGES = 100


def sla_payload_has_more_pages(sla_payload: Mapping[str, Any]) -> bool:
    """Returns True when a JSM SLA payload indicates additional unfetched pages."""
    is_last_page = sla_payload.get("isLastPage")
    if is_last_page is not None:
        return not bool(is_last_page)
    links = sla_payload.get("_links")
    return isinstance(links, Mapping) and bool(links.get("next"))


def is_cloud_gateway(gateway: JiraSourceOperations) -> bool:
    """True when the gateway's credential uses the Cloud APIs."""
    return gateway._is_cloud()
