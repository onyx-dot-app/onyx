"""Jira Service Management (JSM) connector.

Indexes the requests (tickets) of one JSM service project. Tickets are listed
with Jira's JQL search (so polling only fetches what changed), and the
JSM-specific data that the plain Jira connector does not have comes from the
Service Desk API (``/rest/servicedeskapi``): the customer request type, the
customer portal link and the public / internal flag of every comment.

Works with Jira Cloud (email + API token) and Data Center (personal access
token, no email).
"""

from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import requests

from onyx.configs.app_configs import INDEX_BATCH_SIZE, REQUEST_TIMEOUT_SECONDS
from onyx.configs.constants import DocumentSource
from onyx.connectors.cross_connector_utils.rate_limit_wrapper import (
    wrap_request_to_handle_ratelimiting,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    UnexpectedValidationError,
)
from onyx.connectors.interfaces import (
    GenerateDocumentsOutput,
    GenerateSlimDocumentOutput,
    LoadConnector,
    PollConnector,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.models import (
    BasicExpertInfo,
    ConnectorMissingCredentialError,
    Document,
    HierarchyNode,
    SlimDocument,
    TextSection,
)
from onyx.connectors.outbound_http import connector_http_session
from onyx.file_processing.html_utils import parse_html_page_basic
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder

logger = setup_logger()

_JIRA_USER_EMAIL_KEY = "jira_user_email"
_JIRA_API_TOKEN_KEY = "jira_api_token"

_SEARCH_PAGE_SIZE = 50
_SLIM_PAGE_SIZE = 500
_COMMENT_PAGE_SIZE = 100

# Keeps ids apart from the Jira connector, which uses the bare browse URL.
_JSM_ID_PREFIX = "JIRA_SERVICE_MANAGEMENT_"

_ISSUE_FIELDS = [
    "summary",
    "description",
    "status",
    "priority",
    "reporter",
    "assignee",
    "labels",
    "created",
    "updated",
    "issuetype",
    "resolution",
    "resolutiondate",
]


class JiraServiceManagementApiError(Exception):
    def __init__(self, status_code: int, url: str, body: str) -> None:
        super().__init__(f"Jira Service Management API error {status_code} for {url}")
        self.status_code = status_code
        self.url = url
        self.body = body


# Transient HTTP statuses retried inside `_rate_limited_request`. 401/403/400/404
# are not in this set, so a permanent auth or validation error is not retried.
_RETRYABLE_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})


class JiraServiceManagementRetryableError(JiraServiceManagementApiError):
    """A transient HTTP error; `@retry_builder` retries these only."""


@retry_builder(
    tries=3,
    delay=1,
    backoff=2,
    retry_if=lambda error: isinstance(error, JiraServiceManagementRetryableError),
)
def _rate_limited_request(
    session: requests.Session,
    method: str,
    url: str,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> requests.Response:
    response = wrap_request_to_handle_ratelimiting(session.request)(
        method, url, params=params, json=json_body, timeout=REQUEST_TIMEOUT_SECONDS
    )
    if response.status_code in _RETRYABLE_HTTP_STATUSES:
        raise JiraServiceManagementRetryableError(
            response.status_code, url, response.text[:500]
        )
    return response


def build_jsm_jql(
    project_key: str,
    start: SecondsSinceUnixEpoch | None = None,
    end: SecondsSinceUnixEpoch | None = None,
) -> str:
    """JQL for the project plus the poll window.

    Unquoted epoch-ms so Jira does not reinterpret naive datetimes in the API
    user's profile time zone. The project key is quoted to handle reserved words.
    """
    clauses = [f'project = "{project_key}"']
    if start is not None:
        clauses.append(f"updated >= {int(start * 1000)}")
    if end is not None:
        clauses.append(f"updated <= {int(end * 1000)}")
    return " AND ".join(clauses) + " ORDER BY updated ASC"


def _parse_jira_datetime(raw: str | None) -> datetime | None:
    """Jira timestamps look like ``2024-05-01T10:15:30.123+0000``."""
    if not raw:
        return None
    try:
        parsed = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S.%f%z")
    except ValueError:
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _user_to_expert(user: dict[str, Any] | None) -> BasicExpertInfo | None:
    if not user:
        return None
    display_name = user.get("displayName") or user.get("name")
    email = user.get("emailAddress")
    if not display_name and not email:
        return None
    return BasicExpertInfo(display_name=display_name, email=email)


def _name_of(value: Any) -> str | None:
    if isinstance(value, dict):
        name = value.get("name") or value.get("value") or value.get("displayName")
        return str(name) if name else None
    return None


class JiraServiceManagementConnector(LoadConnector, PollConnector, SlimConnector):
    def __init__(
        self,
        jsm_base_url: str,
        project_key: str,
        include_internal_comments: bool = True,
        comment_email_blacklist: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
    ) -> None:
        self.jsm_base_url = jsm_base_url.strip().rstrip("/")
        self.project_key = project_key.strip()
        self.include_internal_comments = include_internal_comments
        self.comment_email_blacklist = {
            email.strip().lower() for email in comment_email_blacklist or [] if email
        }
        self.batch_size = batch_size

        self._session: requests.Session | None = None
        self._is_cloud = True
        self._service_desk_id: str | None = None

    # ------------------------------------------------------------------ auth

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        api_token = credentials.get(_JIRA_API_TOKEN_KEY)
        email = credentials.get(_JIRA_USER_EMAIL_KEY)
        if not isinstance(api_token, str) or not api_token:
            raise ConnectorMissingCredentialError("Jira Service Management")

        session = connector_http_session()
        session.headers.update({"Accept": "application/json"})
        if isinstance(email, str) and email:
            # Jira Cloud: basic auth with the account email and an API token
            session.auth = (email, api_token)
            self._is_cloud = True
        else:
            # Jira Data Center: personal access token
            session.headers["Authorization"] = f"Bearer {api_token}"
            self._is_cloud = False
        self._session = session
        return None

    @property
    def session(self) -> requests.Session:
        if self._session is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        return self._session

    # ------------------------------------------------------------------ http

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        allow_not_found: bool = False,
    ) -> dict[str, Any] | None:
        url = f"{self.jsm_base_url}{path}"
        response = _rate_limited_request(
            self.session, method, url, params=params, json_body=json_body
        )
        if allow_not_found and response.status_code == 404:
            return None
        if not response.ok:
            raise JiraServiceManagementApiError(
                response.status_code, url, response.text[:500]
            )
        return response.json()

    def _search(
        self, jql: str, fields: list[str], page_size: int, rendered: bool
    ) -> Iterator[dict[str, Any]]:
        """Yields every issue matching ``jql``.

        Cloud uses the token-paginated ``/rest/api/3/search/jql`` (the older
        search endpoints were removed from Cloud) and stops on an empty
        ``nextPageToken``; Data Center uses ``/rest/api/2/search`` with keyset
        paging on the issue key and stops on an empty page.
        """
        if self._is_cloud:
            next_page_token: str | None = None
            while True:
                params: dict[str, Any] = {
                    "jql": jql,
                    "fields": ",".join(fields),
                    "maxResults": page_size,
                }
                if rendered:
                    params["expand"] = "renderedFields"
                if next_page_token:
                    params["nextPageToken"] = next_page_token
                data = self._request("GET", "/rest/api/3/search/jql", params) or {}
                yield from data.get("issues", [])
                # Stop only when the token is missing. A missing `isLast` must
                # not end pagination: pruning would treat unread tickets as gone.
                next_page_token = data.get("nextPageToken")
                if not next_page_token:
                    return
        else:
            # Keyset pagination on `key`. `startAt` plus `ORDER BY updated` skips
            # tickets when a concurrent update moves an earlier row to the end
            # (pruning would then delete the skipped document). Keys do not move.
            last_key: str | None = None
            order_at = jql.upper().rfind(" ORDER BY ")
            base_jql = jql[:order_at] if order_at != -1 else jql
            while True:
                page_jql = base_jql
                if last_key is not None:
                    page_jql += f' AND key > "{last_key}"'
                page_jql += " ORDER BY key ASC"
                params = {
                    "jql": page_jql,
                    "fields": ",".join(fields),
                    "maxResults": page_size,
                }
                if rendered:
                    params["expand"] = "renderedFields"
                data = self._request("GET", "/rest/api/2/search", params) or {}
                issues = data.get("issues", [])
                if not issues:
                    return
                yield from issues
                # Continue from the last key until a page is empty. A short page
                # is not the end: Data Center caps results per request at
                # `jira.search.views.default.max`, which can be below page_size,
                # and stopping early would let pruning delete unread tickets.
                last_key = issues[-1]["key"]

    def _get_request(self, issue_key: str) -> dict[str, Any] | None:
        """The JSM view of the ticket (request type, portal link).
        None for issues that were not created as customer requests."""
        return self._request(
            "GET",
            f"/rest/servicedeskapi/request/{quote(issue_key)}",
            params={"expand": "requestType"},
            allow_not_found=True,
        )

    def _get_comments(self, issue_key: str) -> list[dict[str, Any]]:
        comments: list[dict[str, Any]] = []
        start = 0
        while True:
            data = self._request(
                "GET",
                f"/rest/servicedeskapi/request/{quote(issue_key)}/comment",
                params={
                    "public": "true",
                    "internal": str(self.include_internal_comments).lower(),
                    "start": start,
                    "limit": _COMMENT_PAGE_SIZE,
                },
                allow_not_found=True,
            )
            if data is None:
                return comments
            values = data.get("values", [])
            comments.extend(values)
            if data.get("isLastPage", True) or not values:
                return comments
            start += len(values)

    # ------------------------------------------------------------------ docs

    def _browse_url(self, issue_key: str) -> str:
        return f"{self.jsm_base_url}/browse/{issue_key}"

    def _comment_lines(self, comments: list[dict[str, Any]]) -> list[str]:
        lines: list[str] = []
        for comment in comments:
            author = comment.get("author") or {}
            email = (author.get("emailAddress") or "").lower()
            if email and email in self.comment_email_blacklist:
                continue
            if not comment.get("public", True) and not self.include_internal_comments:
                continue
            body = (comment.get("body") or "").strip()
            if not body:
                continue
            visibility = (
                "public reply" if comment.get("public", True) else "internal note"
            )
            who = author.get("displayName") or author.get("name") or "Unknown"
            created = (comment.get("created") or {}).get("iso8601", "")
            lines.append(f"[{visibility}] {who} ({created}):\n{body}")
        return lines

    def _issue_to_document(
        self,
        issue: dict[str, Any],
        request: dict[str, Any] | None,
        comments: list[dict[str, Any]],
    ) -> Document:
        key: str = issue["key"]
        fields: dict[str, Any] = issue.get("fields") or {}
        rendered: dict[str, Any] = issue.get("renderedFields") or {}
        link = self._browse_url(key)

        description_html = rendered.get("description")
        if description_html:
            description = parse_html_page_basic(description_html)
        else:
            raw_description = fields.get("description")
            # v3 returns ADF when the field is not rendered; v2 returns text
            description = raw_description if isinstance(raw_description, str) else ""

        summary = fields.get("summary") or key
        parts = [f"{key}: {summary}"]
        if description:
            parts.append(description)
        comment_lines = self._comment_lines(comments)
        if comment_lines:
            parts.append("Comments:\n" + "\n\n".join(comment_lines))

        metadata: dict[str, str | list[str]] = {"key": key}
        for name, value in (
            ("status", _name_of(fields.get("status"))),
            ("priority", _name_of(fields.get("priority"))),
            ("issuetype", _name_of(fields.get("issuetype"))),
            ("resolution", _name_of(fields.get("resolution"))),
            ("reporter", _name_of(fields.get("reporter"))),
            ("assignee", _name_of(fields.get("assignee"))),
            ("created", fields.get("created")),
            ("updated", fields.get("updated")),
            ("resolution_date", fields.get("resolutiondate")),
        ):
            if value:
                metadata[name] = str(value)
        if labels := fields.get("labels"):
            metadata["labels"] = [str(label) for label in labels]

        if request:
            request_type = _name_of(request.get("requestType"))
            if request_type:
                metadata["request_type"] = request_type
            portal_link = (request.get("_links") or {}).get("web")
            if portal_link:
                metadata["customer_portal_url"] = str(portal_link)
            if current_status := (request.get("currentStatus") or {}).get("status"):
                metadata["customer_status"] = str(current_status)

        primary_owners = [
            expert
            for expert in [_user_to_expert(fields.get("assignee"))]
            if expert is not None
        ]
        secondary_owners = [
            expert
            for expert in [_user_to_expert(fields.get("reporter"))]
            if expert is not None
        ]

        return Document(
            id=_JSM_ID_PREFIX + link,
            sections=[TextSection(link=link, text="\n\n".join(parts))],
            source=DocumentSource.JIRA_SERVICE_DESK,
            semantic_identifier=f"{key}: {summary}",
            title=f"{key} {summary}",
            metadata=metadata,
            doc_updated_at=_parse_jira_datetime(fields.get("updated")),
            doc_created_at=_parse_jira_datetime(fields.get("created")),
            primary_owners=primary_owners or None,
            secondary_owners=secondary_owners or None,
        )

    def _fetch_documents(
        self,
        start: SecondsSinceUnixEpoch | None,
        end: SecondsSinceUnixEpoch | None,
    ) -> GenerateDocumentsOutput:
        jql = build_jsm_jql(self.project_key, start, end)
        batch: list[Document | HierarchyNode] = []
        try:
            for issue in self._search(
                jql, _ISSUE_FIELDS, _SEARCH_PAGE_SIZE, rendered=True
            ):
                key = issue["key"]
                request = self._get_request(key)
                comments = self._get_comments(key) if request is not None else []
                batch.append(self._issue_to_document(issue, request, comments))
                if len(batch) >= self.batch_size:
                    yield batch
                    batch = []
        except JiraServiceManagementApiError as e:
            _raise_for_api_error(e)
        if batch:
            yield batch

    def load_from_state(self) -> GenerateDocumentsOutput:
        return self._fetch_documents(None, None)

    def poll_source(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        return self._fetch_documents(start, end)

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        # Pruning needs every ticket that still exists, so no time window.
        jql = build_jsm_jql(self.project_key)
        batch: list[SlimDocument | HierarchyNode] = []
        try:
            for issue in self._search(
                jql, ["created"], _SLIM_PAGE_SIZE, rendered=False
            ):
                batch.append(
                    SlimDocument(
                        id=_JSM_ID_PREFIX + self._browse_url(issue["key"]),
                        doc_created_at=_parse_jira_datetime(
                            (issue.get("fields") or {}).get("created")
                        ),
                    )
                )
                if len(batch) >= _SLIM_PAGE_SIZE:
                    yield batch
                    batch = []
                    if callback:
                        if callback.should_stop():
                            raise RuntimeError(
                                "retrieve_all_slim_docs: Stop signal detected"
                            )
                        callback.progress("retrieve_all_slim_docs", 1)
        except JiraServiceManagementApiError as e:
            _raise_for_api_error(e)
        if batch:
            yield batch

    # ------------------------------------------------------------ validation

    def validate_connector_settings(self) -> None:
        """Checks the credential and that the project is a service project the
        credential can read as an agent."""
        try:
            service_desks = self._list_service_desks()
        except JiraServiceManagementApiError as e:
            _raise_for_api_error(e)
            return

        for desk in service_desks:
            if str(desk.get("projectKey", "")).upper() == self.project_key.upper():
                self._service_desk_id = str(desk.get("id"))
                break
        else:
            raise ConnectorValidationError(
                f"No Jira Service Management project with key "
                f"'{self.project_key}' was found. Check the project key and that "
                "the account is an agent on that service project."
            )

        try:
            # one search request proves the account can read the tickets
            next(
                self._search(
                    build_jsm_jql(self.project_key), ["created"], 1, rendered=False
                ),
                None,
            )
        except JiraServiceManagementApiError as e:
            _raise_for_api_error(e)

    def _list_service_desks(self) -> list[dict[str, Any]]:
        desks: list[dict[str, Any]] = []
        start = 0
        while True:
            data = (
                self._request(
                    "GET",
                    "/rest/servicedeskapi/servicedesk",
                    params={"start": start, "limit": 100},
                )
                or {}
            )
            values = data.get("values", [])
            desks.extend(values)
            if data.get("isLastPage", True) or not values:
                return desks
            start += len(values)


def _raise_for_api_error(e: JiraServiceManagementApiError) -> None:
    if e.status_code == 401:
        raise CredentialExpiredError(
            "Jira Service Management credential is invalid or expired."
        ) from e
    if e.status_code == 403:
        raise InsufficientPermissionsError(
            "The Jira Service Management account is missing permissions for this "
            "project (it must be an agent on the service project)."
        ) from e
    if e.status_code in (400, 404):
        raise ConnectorValidationError(
            f"Jira Service Management rejected the request ({e.status_code}): "
            f"{e.body[:200]}"
        ) from e
    raise UnexpectedValidationError(
        f"Unexpected Jira Service Management error ({e.status_code})."
    ) from e


if __name__ == "__main__":
    import os
    import time

    connector = JiraServiceManagementConnector(
        jsm_base_url=os.environ["JSM_BASE_URL"],
        project_key=os.environ["JSM_PROJECT_KEY"],
    )
    connector.load_credentials(
        {
            _JIRA_USER_EMAIL_KEY: os.environ.get("JSM_USER_EMAIL", ""),
            _JIRA_API_TOKEN_KEY: os.environ["JSM_API_TOKEN"],
        }
    )
    connector.validate_connector_settings()
    for docs in connector.poll_source(0, time.time()):
        for doc in docs:
            if isinstance(doc, Document):
                print(doc.semantic_identifier, doc.metadata)
