"""Connector for Atlassian Jira Service Management (JSM) Cloud / Server."""

from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import requests
from typing_extensions import override

from onyx.configs.app_configs import INDEX_BATCH_SIZE, REQUEST_TIMEOUT_SECONDS
from onyx.configs.constants import DocumentSource
from onyx.connectors.cross_connector_utils.miscellaneous_utils import time_str_to_utc
from onyx.connectors.cross_connector_utils.rate_limit_wrapper import (
    wrap_request_to_handle_ratelimiting,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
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
from onyx.db.enums import HierarchyNodeType
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger
from onyx.utils.retry_wrapper import retry_builder

logger = setup_logger()

_JSM_PAGE_LIMIT = 50
_JSM_HEADERS = {
    "Accept": "application/json",
    "X-ExperimentalApi": "opt-in",
}


@retry_builder(tries=3, delay=1, backoff=2)
def _rate_limited_jsm_get(
    session: requests.Session,
    url: str,
    auth: tuple[str, str],
    params: dict[str, Any] | None = None,
) -> requests.Response:
    return wrap_request_to_handle_ratelimiting(session.get)(
        url,
        auth=auth,
        headers=_JSM_HEADERS,
        params=params,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )


def _parse_jsm_date(date_obj: Any) -> datetime | None:
    """Parse an Atlassian JSM date object (iso8601 or epochMillis) to UTC."""
    if not isinstance(date_obj, dict):
        return None
    iso_val = date_obj.get("iso8601")
    if isinstance(iso_val, str) and iso_val.strip():
        try:
            return time_str_to_utc(iso_val)
        except Exception:
            pass
    epoch_ms = date_obj.get("epochMillis")
    if isinstance(epoch_ms, (int, float)):
        return datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc)
    return None


def _stringify_field_value(value: Any) -> str:
    """Convert a JSM requestFieldValues item value into readable text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, dict):
        for key in ("name", "value", "displayName", "label"):
            val = value.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""
    if isinstance(value, list):
        parts = [_stringify_field_value(item) for item in value]
        return ", ".join(p for p in parts if p)
    return str(value).strip()


def _extract_ticket_url(base_url: str, request_data: dict[str, Any]) -> str:
    issue_key = str(request_data.get("issueKey") or "").strip()
    links = request_data.get("_links") or {}
    if isinstance(links, dict):
        agent_link = links.get("agent")
        if isinstance(agent_link, str) and agent_link.strip():
            return agent_link.strip()
    if issue_key:
        return f"{base_url}/browse/{issue_key}"
    if isinstance(links, dict):
        web_link = links.get("web")
        if isinstance(web_link, str) and web_link.strip():
            return web_link.strip()
    issue_id = str(request_data.get("issueId") or "unknown")
    return f"{base_url}/browse/{issue_id}"


def _extract_reporter(request_data: dict[str, Any]) -> BasicExpertInfo | None:
    reporter = request_data.get("reporter")
    if not isinstance(reporter, dict):
        return None
    display_name = reporter.get("displayName")
    email = reporter.get("emailAddress")
    if not display_name and not email:
        return None
    return BasicExpertInfo(
        display_name=display_name if isinstance(display_name, str) else None,
        email=email if isinstance(email, str) else None,
    )


class JiraServiceManagementConnector(LoadConnector, PollConnector, SlimConnector):
    """Connector that indexes tickets from a Jira Service Management project."""

    def __init__(
        self,
        jsm_base_url: str,
        project_key: str | None = None,
        include_internal_comments: bool = False,
        comment_email_blacklist: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
    ) -> None:
        self.jsm_base_url = jsm_base_url.strip().rstrip("/")
        self.project_key = (project_key or "").strip() or None
        self.include_internal_comments = include_internal_comments
        self._comment_email_blacklist = {
            email.strip().lower()
            for email in (comment_email_blacklist or [])
            if email and email.strip()
        }
        self.batch_size = batch_size

        self._user_email: str | None = None
        self._api_token: str | None = None
        self._session: requests.Session = connector_http_session()

    def _require_auth(self) -> tuple[str, str]:
        if not self._user_email or not self._api_token:
            raise ConnectorMissingCredentialError("Jira Service Management")
        return (self._user_email, self._api_token)

    def _get(
        self, path: str, params: dict[str, Any] | None = None
    ) -> requests.Response:
        auth = self._require_auth()
        url = f"{self.jsm_base_url}{path}"
        return _rate_limited_jsm_get(self._session, url, auth=auth, params=params)

    def _paginate(
        self, path: str, params: dict[str, Any] | None = None
    ) -> Iterator[dict[str, Any]]:
        start = 0
        base_params = dict(params or {})
        while True:
            page_params = {**base_params, "start": start, "limit": _JSM_PAGE_LIMIT}
            response = self._get(path, params=page_params)
            response.raise_for_status()
            payload = response.json()
            values = payload.get("values") or []
            if not values:
                break
            for item in values:
                if isinstance(item, dict):
                    yield item
            if payload.get("isLastPage", True):
                break
            start += len(values)

    def _resolve_service_desks(self) -> list[dict[str, Any]]:
        desks = list(self._paginate("/rest/servicedeskapi/servicedesk"))
        if self.project_key is None:
            return desks
        target = self.project_key.lower()
        matched = [
            desk
            for desk in desks
            if str(desk.get("projectKey") or "").strip().lower() == target
        ]
        if not matched:
            raise ConnectorValidationError(
                f"Jira Service Management project '{self.project_key}' was not found "
                "or is not accessible with the provided credentials."
            )
        return matched

    def _fetch_comments(self, issue_key: str) -> list[dict[str, Any]]:
        comments: list[dict[str, Any]] = []
        for comment in self._paginate(
            f"/rest/servicedeskapi/request/{issue_key}/comment"
        ):
            is_public = bool(comment.get("public", True))
            if not is_public and not self.include_internal_comments:
                continue
            author = comment.get("author") or {}
            author_email = (
                str(author.get("emailAddress") or "").strip().lower()
                if isinstance(author, dict)
                else ""
            )
            if author_email and author_email in self._comment_email_blacklist:
                continue
            comments.append(comment)
        return comments

    def _build_document(
        self,
        request_data: dict[str, Any],
        service_desk: dict[str, Any],
        comments: list[dict[str, Any]],
    ) -> Document:
        issue_key = str(
            request_data.get("issueKey") or request_data.get("issueId") or ""
        )
        project_key = str(service_desk.get("projectKey") or self.project_key or "")
        project_name = str(service_desk.get("projectName") or project_key)
        service_desk_id = str(
            service_desk.get("id") or request_data.get("serviceDeskId") or ""
        )
        ticket_url = _extract_ticket_url(self.jsm_base_url, request_data)

        summary = ""
        description = ""
        extra_fields: list[str] = []
        for field in request_data.get("requestFieldValues") or []:
            if not isinstance(field, dict):
                continue
            field_id = str(field.get("fieldId") or "").strip().lower()
            label = str(field.get("label") or field_id).strip()
            rendered = _stringify_field_value(field.get("value"))
            if not rendered:
                continue
            if field_id == "summary":
                summary = rendered
            elif field_id == "description":
                description = rendered
            else:
                extra_fields.append(f"{label}: {rendered}")

        title = f"{issue_key}: {summary}" if summary else issue_key

        current_status = request_data.get("currentStatus") or {}
        status_name = (
            str(current_status.get("status") or "")
            if isinstance(current_status, dict)
            else ""
        )
        status_category = (
            str(current_status.get("statusCategory") or "")
            if isinstance(current_status, dict)
            else ""
        )

        created_dt = _parse_jsm_date(request_data.get("createdDate"))
        status_dt = (
            _parse_jsm_date(current_status.get("statusDate"))
            if isinstance(current_status, dict)
            else None
        )

        candidate_dates = [dt for dt in (created_dt, status_dt) if dt is not None]
        comment_lines: list[str] = []
        for comment in comments:
            body = str(comment.get("body") or "").strip()
            if not body:
                continue
            author = comment.get("author") or {}
            author_name = (
                str(
                    author.get("displayName") or author.get("emailAddress") or "Unknown"
                )
                if isinstance(author, dict)
                else "Unknown"
            )
            visibility = "Public" if comment.get("public", True) else "Internal"
            comment_dt = _parse_jsm_date(comment.get("created"))
            if comment_dt is not None:
                candidate_dates.append(comment_dt)
            ts_str = f" ({comment_dt.isoformat()})" if comment_dt else ""
            comment_lines.append(f"[{visibility}] {author_name}{ts_str}: {body}")

        updated_dt = (
            max(candidate_dates) if candidate_dates else datetime.now(timezone.utc)
        )

        text_parts = [title]
        if description:
            text_parts.append(description)
        if extra_fields:
            text_parts.append("\n".join(extra_fields))
        if comment_lines:
            text_parts.append("Comments:\n" + "\n".join(comment_lines))

        reporter = _extract_reporter(request_data)
        metadata: dict[str, str | list[str]] = {
            "key": issue_key,
            "project": project_key,
            "project_name": project_name,
            "service_desk_id": service_desk_id,
        }
        if status_name:
            metadata["status"] = status_name
        if status_category:
            metadata["status_category"] = status_category
        request_type_id = request_data.get("requestTypeId")
        if request_type_id is not None:
            metadata["request_type_id"] = str(request_type_id)
        if reporter and (reporter.display_name or reporter.email):
            metadata["reporter"] = reporter.display_name or reporter.email or ""
        if created_dt is not None:
            metadata["created"] = created_dt.isoformat()
        metadata["updated"] = updated_dt.isoformat()

        return Document(
            id=ticket_url,
            sections=[TextSection(text="\n\n".join(text_parts), link=ticket_url)],
            source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
            semantic_identifier=title,
            title=title,
            metadata=metadata,
            primary_owners=[reporter] if reporter else None,
            doc_updated_at=updated_dt,
            parent_hierarchy_raw_node_id=project_key or None,
        )

    def _fetch_documents(
        self,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
    ) -> GenerateDocumentsOutput:
        self._require_auth()
        service_desks = self._resolve_service_desks()
        batch: list[Document | HierarchyNode] = []

        for desk in service_desks:
            desk_id = str(desk.get("id") or "")
            project_key = str(desk.get("projectKey") or "")
            project_name = str(desk.get("projectName") or project_key)
            if project_key:
                batch.append(
                    HierarchyNode(
                        raw_node_id=project_key,
                        raw_parent_id=None,
                        display_name=project_name,
                        link=f"{self.jsm_base_url}/projects/{project_key}",
                        node_type=HierarchyNodeType.FOLDER,
                    )
                )

            for req in self._paginate(
                "/rest/servicedeskapi/request",
                params={
                    "serviceDeskId": desk_id,
                    "requestStatus": "ALL_REQUESTS",
                },
            ):
                issue_key = str(req.get("issueKey") or "")
                comments = self._fetch_comments(issue_key) if issue_key else []
                doc = self._build_document(req, desk, comments)
                if start_dt is not None and doc.doc_updated_at is not None:
                    if doc.doc_updated_at < start_dt:
                        continue
                if end_dt is not None and doc.doc_updated_at is not None:
                    if doc.doc_updated_at > end_dt:
                        continue
                batch.append(doc)
                if len(batch) >= self.batch_size:
                    yield batch
                    batch = []

        if batch:
            yield batch

    @override
    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        user_email = credentials.get("jsm_user_email") or credentials.get(
            "jira_user_email"
        )
        api_token = credentials.get("jsm_api_token") or credentials.get(
            "jira_api_token"
        )
        if not user_email or not api_token:
            raise ConnectorMissingCredentialError("Jira Service Management")
        self._user_email = str(user_email).strip()
        self._api_token = str(api_token).strip()
        return None

    @override
    def validate_connector_settings(self) -> None:
        parsed = urlparse(self.jsm_base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ConnectorValidationError(
                f"Invalid Jira Service Management base URL: '{self.jsm_base_url}'"
            )
        self._require_auth()
        try:
            self._resolve_service_desks()
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status == 401:
                raise CredentialExpiredError(
                    "Invalid or expired Jira Service Management credentials."
                ) from exc
            if status == 403:
                raise InsufficientPermissionsError(
                    "Insufficient permissions to access Jira Service Management API."
                ) from exc
            raise ConnectorValidationError(
                f"Failed to validate Jira Service Management settings (HTTP {status})."
            ) from exc

    @override
    def load_from_state(self) -> GenerateDocumentsOutput:
        yield from self._fetch_documents()

    @override
    def poll_source(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        start_dt = datetime.fromtimestamp(start, tz=timezone.utc)
        end_dt = datetime.fromtimestamp(end, tz=timezone.utc)
        yield from self._fetch_documents(start_dt=start_dt, end_dt=end_dt)

    @override
    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        self._require_auth()
        service_desks = self._resolve_service_desks()
        slim_batch: list[SlimDocument | HierarchyNode] = []

        for desk in service_desks:
            desk_id = str(desk.get("id") or "")
            for req in self._paginate(
                "/rest/servicedeskapi/request",
                params={
                    "serviceDeskId": desk_id,
                    "requestStatus": "ALL_REQUESTS",
                },
            ):
                ticket_url = _extract_ticket_url(self.jsm_base_url, req)
                slim_batch.append(SlimDocument(id=ticket_url))
                if len(slim_batch) >= self.batch_size:
                    if callback:
                        callback.progress("retrieve_all_slim_docs", len(slim_batch))
                    yield slim_batch
                    slim_batch = []

        if slim_batch:
            if callback:
                callback.progress("retrieve_all_slim_docs", len(slim_batch))
            yield slim_batch
