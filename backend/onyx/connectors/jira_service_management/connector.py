"""Connector for Jira Service Management (JSM) service desk requests.

Indexes every service desk request (ticket) of one JSM project: the request
description, its comments, the requester, the assignee, the status and the
lifecycle dates. Document ids are the request browse URLs, so update runs
re-index changed requests and prune removed ones.

Authentication mirrors the Jira connector:
- a credential with an account email is Jira Cloud classic (Basic auth,
  Jira REST v3, Service Management REST 3.0);
- a token-only credential is Jira Server / Data Center (token auth,
  Jira REST v2, Service Management REST 1.0);
- a scoped API token (scoped_token on) is Jira Cloud (token auth,
  Jira REST v3, Service Management REST 3.0).
"""

from collections.abc import Generator
from typing import Any, Optional

import requests

from onyx.configs.app_configs import INDEX_BATCH_SIZE, REQUEST_TIMEOUT_SECONDS
from onyx.configs.constants import DocumentSource
from onyx.connectors.cross_connector_utils.miscellaneous_utils import (
    time_str_to_utc,
)
from onyx.connectors.cross_connector_utils.rate_limit_wrapper import (
    rate_limit_builder,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.interfaces import GenerateDocumentsOutput, LoadConnector
from onyx.connectors.jira_service_management.utils import (
    best_effort_basic_expert_info,
    build_jira_url,
    get_comment_strs,
    get_issue_field,
    get_named_field,
    rich_text,
)
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    TextSection,
)
from onyx.connectors.outbound_http import validate_connector_url
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder
from onyx.utils.url import SSRFException

logger = setup_logger()

_JSM_PAGE_SIZE = 50


def _is_transient(error: BaseException) -> bool:
    """Retry rate limits, server errors and network failures. Other client
    errors (bad token, missing resource) fail at once."""
    if isinstance(error, requests.exceptions.HTTPError):
        status_code: int | None = (
            error.response.status_code if error.response is not None else None
        )
        return status_code is None or status_code == 429 or status_code >= 500
    return isinstance(error, requests.exceptions.RequestException)


def _person_name(person: Any) -> str:
    """The display name of a raw Jira user, or an empty string."""
    if isinstance(person, dict):
        return str(person.get("displayName") or person.get("name") or "")
    name = getattr(person, "displayName", "")  # ods: ignore[getattr] SDK object
    return str(name or "")


class JiraServiceManagementConnector(LoadConnector):
    def __init__(
        self,
        jira_base_url: str,
        project_key: str,
        comment_email_blacklist: Optional[list[str]] = None,
        batch_size: int = INDEX_BATCH_SIZE,
        scoped_token: bool = False,
    ) -> None:
        self.jira_base_url = jira_base_url.rstrip("/")
        self.project_key = project_key.upper()
        self.comment_email_blacklist = comment_email_blacklist or []
        self.batch_size = batch_size
        self.scoped_token = scoped_token

        self.user_email: Optional[str] = None
        self.api_token: Optional[str] = None

    def load_credentials(self, credentials: dict) -> None:
        self.user_email = credentials.get("jira_user_email")
        self.api_token = credentials.get("jira_api_token")
        if self.api_token is None:
            raise ConnectorMissingCredentialError("Jira Service Management")

    # --- API access ---

    @property
    def _is_cloud(self) -> bool:
        return self.user_email is not None or self.scoped_token

    @property
    def _jira_api_version(self) -> str:
        return "3" if self._is_cloud else "2"

    @property
    def _service_manager_api_version(self) -> str:
        return "3.0" if self._is_cloud else "1.0"

    def _auth_headers(self) -> dict[str, str]:
        if self.user_email is None and self.api_token is not None:
            return {"Authorization": f"Bearer {self.api_token}"}
        return {}

    @retry_builder(retry_if=_is_transient)
    @rate_limit_builder(max_calls=500, period=60)
    def _make_request(
        self,
        method: str,
        url: str,
        params: Optional[dict[str, Any]] = None,
    ) -> requests.Response:
        if self.api_token is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        response = requests.request(
            method,
            url,
            params=params,
            headers=self._auth_headers(),
            auth=(self.user_email, self.api_token)
            if self.user_email is not None
            else None,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        self._handle_api_error(response)
        return response

    def _handle_api_error(self, response: requests.Response) -> None:
        if response.status_code == 400:
            raise ConnectorValidationError(
                f"Jira Service Management request failed (HTTP 400): "
                f"{response.text[:200]}"
            )
        if response.status_code == 401:
            raise CredentialExpiredError(
                "Jira Service Management credentials are expired or invalid (HTTP 401)."
            )
        if response.status_code == 403:
            raise InsufficientPermissionsError(
                "The Jira Service Management account cannot access this "
                "project (HTTP 403)."
            )
        response.raise_for_status()

    def _check_site_url(self) -> None:
        try:
            validate_connector_url(self.jira_base_url)
        except (ValueError, SSRFException) as e:
            raise ConnectorValidationError(
                f"The Jira site URL is not valid: {self.jira_base_url}"
            ) from e

    def _list_request_keys(self) -> Generator[str, None, None]:
        start_at = 0
        while True:
            url = (
                f"{self.jira_base_url}/rest/servicemanager/"
                f"{self._service_manager_api_version}/project/"
                f"{self.project_key}/request"
            )
            data = self._make_request(
                "GET",
                url,
                params={"startAt": start_at, "maxResults": _JSM_PAGE_SIZE},
            ).json()
            issues = data.get("issues", [])
            for issue in issues:
                key = issue.get("key")
                if isinstance(key, str):
                    yield key
            start_at += len(issues)
            if not issues or start_at >= int(data.get("total", 0)):
                return

    def _get_request_detail(self, key: str) -> Optional[dict[str, Any]]:
        url = f"{self.jira_base_url}/rest/jira/{self._jira_api_version}/issue/{key}"
        try:
            response = self._make_request("GET", url)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                # The request was deleted between the listing and the fetch;
                # the index prunes it on the next run.
                logger.warning("JSM request %s is gone; skipping it.", key)
                return None
            raise
        return response.json()

    # --- Documents ---

    def _process_request(self, issue: dict[str, Any]) -> Optional[Document]:
        key = str(issue.get("key", ""))
        if not key:
            logger.warning("Skipping a JSM request without a key.")
            return None

        summary = str(get_issue_field(issue, "summary") or "")
        url = build_jira_url(self.jira_base_url, key)

        description = rich_text(get_issue_field(issue, "description"))
        comments = get_comment_strs(issue, tuple(self.comment_email_blacklist))

        text_parts: list[str] = []
        if description:
            text_parts.append(description)
        text_parts.extend(f"Comment: {comment}" for comment in comments if comment)

        reporter = get_issue_field(issue, "reporter")
        assignee = get_issue_field(issue, "assignee")
        people = [
            best_effort_basic_expert_info(reporter),
            best_effort_basic_expert_info(assignee),
        ]
        primary_owners = [p for p in people if p is not None] or None

        created = get_issue_field(issue, "created")
        updated = get_issue_field(issue, "updated")
        request_type_id = get_issue_field(issue, "requestTypeId")

        metadata: dict[str, str | list[str]] = {
            "key": key,
            "status": get_named_field(issue, "status") or "",
            "priority": get_named_field(issue, "priority") or "",
            "resolution": get_named_field(issue, "resolution") or "",
            "request_type_id": (
                str(request_type_id) if request_type_id is not None else ""
            ),
            "created": str(created or ""),
            "updated": str(updated or ""),
            "reporter": _person_name(reporter),
            "reporter_email": (
                str(reporter.get("emailAddress") or "")
                if isinstance(reporter, dict)
                else ""
            ),
            "assignee": _person_name(assignee),
            "assignee_email": (
                str(assignee.get("emailAddress") or "")
                if isinstance(assignee, dict)
                else ""
            ),
            "project": self.project_key,
        }

        return Document(
            id=url,
            source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
            semantic_identifier=f"{key}: {summary}",
            title=f"{key} {summary}" if summary else key,
            sections=[TextSection(link=url, text="\n".join(text_parts))],
            doc_created_at=time_str_to_utc(created) if created else None,
            doc_updated_at=time_str_to_utc(updated) if updated else None,
            primary_owners=primary_owners,
            metadata=metadata,
        )

    def load_from_state(self) -> GenerateDocumentsOutput:
        if self.api_token is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        self._check_site_url()

        batch: list[Document | HierarchyNode] = []
        for key in self._list_request_keys():
            issue = self._get_request_detail(key)
            if issue is None:
                continue
            document = self._process_request(issue)
            if document is None:
                continue
            batch.append(document)
            if len(batch) >= self.batch_size:
                yield batch
                batch = []
        if batch:
            yield batch

    def validate_connector_settings(self) -> None:
        if self.api_token is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        self._check_site_url()

        url = (
            f"{self.jira_base_url}/rest/jira/"
            f"{self._jira_api_version}/project/{self.project_key}"
        )
        try:
            self._make_request("GET", url)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                raise ConnectorValidationError(
                    f"Project '{self.project_key}' was not found, or the "
                    "Jira account cannot see it."
                ) from e
            raise
