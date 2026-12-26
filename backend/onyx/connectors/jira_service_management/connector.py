import copy
import io
import time
from collections.abc import Iterator, Mapping
from datetime import datetime, timezone
from typing import Any

import requests
from pydantic import BaseModel
from typing_extensions import override

from onyx.configs.app_configs import INDEX_BATCH_SIZE, REQUEST_TIMEOUT_SECONDS
from onyx.configs.constants import DocumentSource
from onyx.connectors.cross_connector_utils.miscellaneous_utils import (
    scoped_url,
    time_str_to_utc,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    UnexpectedValidationError,
)
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointOutput,
    GenerateSlimDocumentOutput,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.jira.utils import (
    best_effort_basic_expert_info,
    build_jira_url,
    rich_text,
)
from onyx.connectors.models import (
    BasicExpertInfo,
    ConnectorCheckpoint,
    ConnectorFailure,
    ConnectorMissingCredentialError,
    Document,
    DocumentFailure,
    HierarchyNode,
    SlimDocument,
    TextSection,
)
from onyx.connectors.outbound_http import connector_http_session
from onyx.db.enums import HierarchyNodeType
from onyx.file_processing.extract_file_text import extract_file_text
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException

logger = setup_logger()

JSM_USER_EMAIL_KEY = "jsm_user_email"
JSM_API_TOKEN_KEY = "jsm_api_token"

_JSM_API_PREFIX = "/rest/servicedeskapi"
_PAGE_LIMIT = 50
_MAX_RETRIES = 4
_INITIAL_BACKOFF_SECONDS = 1.0
_MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024  # 25 MiB safety cap per attachment

_FATAL_HTTP_STATUS_CODES = frozenset({401, 403})
_TRANSIENT_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class JiraServiceManagementApiError(Exception):
    """Raised when the Jira Service Management REST API returns an error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        body: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class ServiceDeskRef(BaseModel):
    id: str
    project_key: str
    project_name: str


class JiraServiceManagementCheckpoint(ConnectorCheckpoint):
    service_desks: list[ServiceDeskRef] | None = None
    current_desk: ServiceDeskRef | None = None
    start_offset: int = 0
    emitted_hierarchy_keys: list[str] = []


def _parse_jsm_timestamp(raw: Any) -> datetime | None:
    """Parse a JSM timestamp object (epochMillis / iso8601) or ISO string to UTC."""
    if raw is None:
        return None
    if isinstance(raw, dict):
        epoch_millis = raw.get("epochMillis")
        if isinstance(epoch_millis, (int, float)):
            return datetime.fromtimestamp(epoch_millis / 1000.0, tz=timezone.utc)
        iso_val = raw.get("iso8601") or raw.get("jira")
        if isinstance(iso_val, str) and iso_val.strip():
            return _parse_iso_str(iso_val)
        return None
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw / 1000.0, tz=timezone.utc)
    if isinstance(raw, str) and raw.strip():
        return _parse_iso_str(raw)
    return None


def _parse_iso_str(value: str) -> datetime | None:
    try:
        return time_str_to_utc(value)
    except Exception:
        try:
            dt = datetime.fromisoformat(value)
            return (
                dt.replace(tzinfo=timezone.utc)
                if dt.tzinfo is None
                else dt.astimezone(timezone.utc)
            )
        except ValueError:
            return None


def _render_field_value(value: Any) -> str:
    """Convert a JSM requestFieldValues entry value into readable plain text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        if value.get("type") == "doc" and isinstance(value.get("content"), list):
            return rich_text(value).strip()
        for key in ("displayName", "name", "value", "label", "key"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return ""
    if isinstance(value, list):
        rendered_items = [
            rendered for item in value if (rendered := _render_field_value(item))
        ]
        return ", ".join(rendered_items)
    return str(value).strip()


def _extract_request_fields(
    request_data: Mapping[str, Any],
) -> tuple[str, str, list[tuple[str, str]]]:
    """Extract (summary, description, extra_fields) from requestFieldValues."""
    summary = ""
    description = ""
    extra_fields: list[tuple[str, str]] = []

    field_values = request_data.get("requestFieldValues")
    if not isinstance(field_values, list):
        return summary, description, extra_fields

    for field in field_values:
        if not isinstance(field, dict):
            continue
        field_id = str(field.get("fieldId") or "").strip().lower()
        label = str(field.get("label") or field.get("fieldId") or "").strip()
        rendered_value = field.get("renderedValue")
        raw_value = field.get("value")

        text = (
            _render_field_value(raw_value)
            if raw_value is not None
            else _render_field_value(rendered_value)
        )
        if not text:
            continue

        if field_id == "summary" and not summary:
            summary = text
        elif field_id == "description" and not description:
            description = text
        elif label:
            extra_fields.append((label, text))

    return summary, description, extra_fields


def _extract_sla_metadata(
    request_data: Mapping[str, Any],
) -> dict[str, str | list[str]]:
    """Extract SLA names and breach status from expanded SLA data."""
    sla_block = request_data.get("sla")
    if not isinstance(sla_block, dict):
        return {}
    values = sla_block.get("values")
    if not isinstance(values, list) or not values:
        return {}

    sla_names: list[str] = []
    any_breached = False

    for sla in values:
        if not isinstance(sla, dict):
            continue
        name = sla.get("name")
        if isinstance(name, str) and name.strip():
            sla_names.append(name.strip())

        ongoing = sla.get("ongoingCycle")
        if isinstance(ongoing, dict) and ongoing.get("breached") is True:
            any_breached = True

        completed = sla.get("completedCycles")
        if isinstance(completed, list):
            for cycle in completed:
                if isinstance(cycle, dict) and cycle.get("breached") is True:
                    any_breached = True

    metadata: dict[str, str | list[str]] = {}
    if sla_names:
        metadata["sla_names"] = sla_names
        metadata["sla_breached"] = "true" if any_breached else "false"
    return metadata


def _extract_participants(request_data: Mapping[str, Any]) -> list[BasicExpertInfo]:
    participant_block = request_data.get("participant")
    if not isinstance(participant_block, dict):
        return []
    values = participant_block.get("values")
    if not isinstance(values, list):
        return []

    experts: list[BasicExpertInfo] = []
    for entry in values:
        expert = best_effort_basic_expert_info(entry)
        if expert is not None:
            experts.append(expert)
    return experts


def _extract_request_type_name(request_data: Mapping[str, Any]) -> str | None:
    req_type = request_data.get("requestType")
    if isinstance(req_type, dict):
        name = req_type.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def _build_ticket_doc_id(jsm_base_url: str, issue_key: str) -> str:
    return build_jira_url(jsm_base_url, issue_key)


def _build_attachment_doc_id(ticket_doc_id: str, attachment_id: str) -> str:
    return f"{ticket_doc_id}#attachment:{attachment_id}"


def _build_project_hierarchy_node(
    jsm_base_url: str, desk: ServiceDeskRef
) -> HierarchyNode:
    return HierarchyNode(
        raw_node_id=desk.project_key,
        raw_parent_id=None,
        display_name=desk.project_name or desk.project_key,
        link=f"{jsm_base_url}/projects/{desk.project_key}",
        node_type=HierarchyNodeType.PROJECT,
    )


class JiraServiceManagementConnector(
    CheckpointedConnector[JiraServiceManagementCheckpoint], SlimConnector
):
    """Connector for Atlassian Jira Service Management (Cloud and Data Center).

    Indexes customer requests (tickets), request field values, public and
    optional internal comments, SLA metadata, and optional attachments from
    one or all accessible Jira Service Management service desks.
    """

    def __init__(
        self,
        jsm_base_url: str,
        project_key: str | None = None,
        service_desk_id: str | None = None,
        include_internal_comments: bool = True,
        include_attachments: bool = False,
        comment_email_blacklist: list[str] | None = None,
        scoped_token: bool = False,
        batch_size: int = INDEX_BATCH_SIZE,
    ) -> None:
        self.jsm_base_url = jsm_base_url.strip().rstrip("/")
        self.project_key = (
            project_key.strip() if project_key and project_key.strip() else None
        )
        self.service_desk_id = (
            service_desk_id.strip()
            if service_desk_id and service_desk_id.strip()
            else None
        )
        self.include_internal_comments = include_internal_comments
        self.include_attachments = include_attachments
        self.comment_email_blacklist: frozenset[str] = frozenset(
            email.strip().lower()
            for email in (comment_email_blacklist or [])
            if email and email.strip()
        )
        self.scoped_token = scoped_token
        self.batch_size = batch_size

        self._user_email: str | None = None
        self._api_token: str | None = None
        self._session: requests.Session | None = None
        self._resolved_api_base_url: str | None = None

    @override
    def load_credentials(self, credentials: dict[str, Any]) -> None:
        api_token = credentials.get(JSM_API_TOKEN_KEY)
        if not isinstance(api_token, str) or not api_token.strip():
            raise ConnectorMissingCredentialError(
                "Jira Service Management API token is required"
            )

        raw_email = credentials.get(JSM_USER_EMAIL_KEY)
        user_email = (
            raw_email.strip()
            if isinstance(raw_email, str) and raw_email.strip()
            else None
        )

        self._user_email = user_email
        self._api_token = api_token.strip()
        self._session = connector_http_session()
        self._resolved_api_base_url = None

    def _get_session(self) -> requests.Session:
        if self._session is None or self._api_token is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        return self._session

    def _get_api_base_url(self) -> str:
        if self._resolved_api_base_url is not None:
            return self._resolved_api_base_url

        if not self.scoped_token:
            self._resolved_api_base_url = self.jsm_base_url
            return self._resolved_api_base_url

        session = self._get_session()
        try:
            self._resolved_api_base_url = scoped_url(
                self.jsm_base_url, "jira", session
            ).rstrip("/")
        except KeyError as e:
            raise ConnectorValidationError(
                f"{self.jsm_base_url}/_edge/tenant_info returned no Atlassian cloud ID."
            ) from e
        except requests.RequestException as e:
            raise ConnectorValidationError(
                f"Failed to resolve Atlassian Cloud ID for scoped token: {e}"
            ) from e
        return self._resolved_api_base_url

    def _build_request_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "application/json",
            "X-ExperimentalApi": "opt-in",
        }
        if self._user_email is None and self._api_token is not None:
            headers["Authorization"] = f"Bearer {self._api_token}"
        return headers

    def _build_basic_auth(self) -> tuple[str, str] | None:
        if self._user_email is not None and self._api_token is not None:
            return (self._user_email, self._api_token)
        return None

    def _request_raw(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> requests.Response:
        session = self._get_session()
        headers = self._build_request_headers()
        if extra_headers:
            headers.update(extra_headers)
        auth = self._build_basic_auth()

        backoff = _INITIAL_BACKOFF_SECONDS
        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                response = session.get(
                    url,
                    params=params,
                    headers=headers,
                    auth=auth,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                )
            except SSRFException:
                raise
            except requests.RequestException as e:
                if attempt == _MAX_RETRIES:
                    raise JiraServiceManagementApiError(
                        f"Network error contacting Jira Service Management: {e}"
                    ) from e
                time.sleep(backoff)
                backoff *= 2
                continue

            if response.status_code in _TRANSIENT_HTTP_STATUS_CODES:
                if attempt == _MAX_RETRIES:
                    raise JiraServiceManagementApiError(
                        f"Jira Service Management returned HTTP {response.status_code}",
                        status_code=response.status_code,
                        body=response.text,
                    )
                retry_after = response.headers.get("Retry-After")
                sleep_seconds = backoff
                if retry_after is not None:
                    try:
                        sleep_seconds = max(0.0, float(retry_after))
                    except ValueError:
                        sleep_seconds = backoff
                logger.warning(
                    "JSM API HTTP %s on %s; retrying in %.1fs (attempt %d/%d)",
                    response.status_code,
                    url,
                    sleep_seconds,
                    attempt,
                    _MAX_RETRIES,
                )
                time.sleep(sleep_seconds)
                backoff *= 2
                continue

            if response.status_code >= 400:
                raise JiraServiceManagementApiError(
                    f"Jira Service Management API error HTTP {response.status_code}",
                    status_code=response.status_code,
                    body=response.text,
                )

            return response

        raise JiraServiceManagementApiError(
            "Exhausted retries contacting Jira Service Management"
        )

    def _api_get(
        self, path: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        api_base = self._get_api_base_url()
        url = f"{api_base}{_JSM_API_PREFIX}{path}"
        response = self._request_raw(url, params=params)
        try:
            payload = response.json()
        except ValueError as e:
            raise JiraServiceManagementApiError(
                f"Invalid JSON from Jira Service Management endpoint {path}: {e}",
                status_code=response.status_code,
                body=response.text,
            ) from e
        if not isinstance(payload, dict):
            raise JiraServiceManagementApiError(
                f"Unexpected response shape from Jira Service Management endpoint {path}",
                status_code=response.status_code,
                body=response.text,
            )
        return payload

    def _paginate_values(
        self, path: str, params: dict[str, Any] | None = None
    ) -> Iterator[dict[str, Any]]:
        start = 0
        while True:
            page_params = {**(params or {}), "start": start, "limit": _PAGE_LIMIT}
            data = self._api_get(path, params=page_params)
            values = data.get("values")
            if not isinstance(values, list) or not values:
                break

            for item in values:
                if isinstance(item, dict):
                    yield item

            if data.get("isLastPage") is True:
                break

            step = len(values)
            if step <= 0:
                break
            start += step

    def _resolve_service_desks(self) -> list[ServiceDeskRef]:
        desks: list[ServiceDeskRef] = []
        for raw in self._paginate_values("/servicedesk"):
            desk_id = str(raw.get("id") or "").strip()
            proj_key = str(raw.get("projectKey") or "").strip()
            proj_name = str(raw.get("projectName") or proj_key).strip()
            if not desk_id or not proj_key:
                continue
            desks.append(
                ServiceDeskRef(
                    id=desk_id,
                    project_key=proj_key,
                    project_name=proj_name,
                )
            )

        if self.service_desk_id:
            desks = [d for d in desks if d.id == self.service_desk_id]
        if self.project_key:
            target_key = self.project_key.lower()
            desks = [d for d in desks if d.project_key.lower() == target_key]

        if (self.project_key or self.service_desk_id) and not desks:
            criteria = ", ".join(
                part
                for part in (
                    f"project_key='{self.project_key}'" if self.project_key else "",
                    (
                        f"service_desk_id='{self.service_desk_id}'"
                        if self.service_desk_id
                        else ""
                    ),
                )
                if part
            )
            raise ConnectorValidationError(
                f"No Jira Service Management service desk matched {criteria}."
            )

        return desks

    def _fetch_request_page(
        self, service_desk_id: str, start: int
    ) -> tuple[list[dict[str, Any]], bool]:
        params: dict[str, Any] = {
            "serviceDeskId": service_desk_id,
            "requestOwnership": "ALL_REQUESTS",
            "requestStatus": "ALL_REQUESTS",
            "expand": "participant,status,sla,requestType",
            "start": start,
            "limit": _PAGE_LIMIT,
        }
        data = self._api_get("/request", params=params)
        raw_values = data.get("values")
        values = (
            [item for item in raw_values if isinstance(item, dict)]
            if isinstance(raw_values, list)
            else []
        )
        is_last_page = bool(data.get("isLastPage", len(values) < _PAGE_LIMIT))
        return values, is_last_page

    def _fetch_request_comments(self, issue_key: str) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "public": "true",
            "internal": "true" if self.include_internal_comments else "false",
        }
        return list(self._paginate_values(f"/request/{issue_key}/comment", params))

    def _fetch_request_attachments(self, issue_key: str) -> list[dict[str, Any]]:
        return list(self._paginate_values(f"/request/{issue_key}/attachment"))

    def _format_comments(
        self, comments: list[dict[str, Any]]
    ) -> tuple[list[str], datetime | None]:
        formatted: list[str] = []
        latest_comment_at: datetime | None = None

        for comment in comments:
            is_public = comment.get("public", True)
            if not is_public and not self.include_internal_comments:
                continue

            created_dt = _parse_jsm_timestamp(comment.get("created"))
            if created_dt is not None and (
                latest_comment_at is None or created_dt > latest_comment_at
            ):
                latest_comment_at = created_dt

            author = comment.get("author") or {}
            if isinstance(author, dict):
                author_email = str(author.get("emailAddress") or "").strip().lower()
                if author_email and author_email in self.comment_email_blacklist:
                    continue
                author_name = str(
                    author.get("displayName")
                    or author.get("name")
                    or author_email
                    or "Unknown"
                ).strip()
            else:
                author_name = "Unknown"

            body_text = rich_text(comment.get("body")).strip()
            if not body_text:
                continue

            visibility = "Public" if is_public else "Internal"
            formatted.append(f"[{visibility}] {author_name}: {body_text}")

        return formatted, latest_comment_at

    def _build_ticket_document(
        self,
        request_data: dict[str, Any],
        desk: ServiceDeskRef,
        comments: list[dict[str, Any]],
    ) -> tuple[Document, datetime | None]:
        issue_key = str(
            request_data.get("issueKey") or request_data.get("issueId") or ""
        ).strip()
        if not issue_key:
            raise ValueError("JSM request payload is missing both issueKey and issueId")

        summary, description, extra_fields = _extract_request_fields(request_data)
        comment_lines, latest_comment_at = self._format_comments(comments)

        created_at = _parse_jsm_timestamp(request_data.get("createdDate"))
        current_status = request_data.get("currentStatus")
        status_name: str | None = None
        status_category: str | None = None
        status_date: datetime | None = None
        if isinstance(current_status, dict):
            raw_status = current_status.get("status")
            if isinstance(raw_status, str) and raw_status.strip():
                status_name = raw_status.strip()
            raw_cat = current_status.get("statusCategory")
            if isinstance(raw_cat, str) and raw_cat.strip():
                status_category = raw_cat.strip()
            status_date = _parse_jsm_timestamp(current_status.get("statusDate"))

        candidates = [
            dt for dt in (created_at, status_date, latest_comment_at) if dt is not None
        ]
        updated_at = max(candidates) if candidates else None

        links = request_data.get("_links")
        ticket_link = _build_ticket_doc_id(self.jsm_base_url, issue_key)
        if isinstance(links, dict):
            agent_link = links.get("agent")
            web_link = links.get("web")
            if isinstance(agent_link, str) and agent_link.strip():
                ticket_link = agent_link.strip()
            elif isinstance(web_link, str) and web_link.strip():
                ticket_link = web_link.strip()

        doc_id = _build_ticket_doc_id(self.jsm_base_url, issue_key)
        title = f"{issue_key}: {summary}" if summary else issue_key

        text_parts: list[str] = [title]
        if description:
            text_parts.append(description)
        for label, value in extra_fields:
            text_parts.append(f"{label}: {value}")
        if comment_lines:
            text_parts.append("Comments:\n" + "\n\n".join(comment_lines))

        metadata: dict[str, str | list[str]] = {
            "issue_key": issue_key,
            "service_desk_id": desk.id,
            "project_key": desk.project_key,
            "project_name": desk.project_name,
        }
        if status_name:
            metadata["status"] = status_name
        if status_category:
            metadata["status_category"] = status_category
        if request_type_name := _extract_request_type_name(request_data):
            metadata["request_type"] = request_type_name
        if created_at is not None:
            metadata["created_at"] = created_at.isoformat()

        reporter = best_effort_basic_expert_info(request_data.get("reporter"))
        if reporter is not None:
            if reporter.display_name:
                metadata["reporter"] = reporter.display_name
            if reporter.email:
                metadata["reporter_email"] = reporter.email

        participants = _extract_participants(request_data)
        participant_names = [
            p.display_name or p.email
            for p in participants
            if (p.display_name or p.email)
        ]
        if participant_names:
            metadata["participants"] = [str(n) for n in participant_names]

        metadata.update(_extract_sla_metadata(request_data))

        doc = Document(
            id=doc_id,
            sections=[TextSection(link=ticket_link, text="\n\n".join(text_parts))],
            source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
            semantic_identifier=title,
            title=title,
            metadata=metadata,
            primary_owners=[reporter] if reporter is not None else None,
            secondary_owners=participants or None,
            doc_updated_at=updated_at,
            doc_created_at=created_at,
            parent_hierarchy_raw_node_id=desk.project_key,
        )
        return doc, updated_at

    def _build_attachment_document(
        self,
        attachment: dict[str, Any],
        ticket_doc: Document,
        desk: ServiceDeskRef,
    ) -> Document | None:
        links = attachment.get("_links")
        content_url = (
            links.get("content")
            if isinstance(links, dict) and isinstance(links.get("content"), str)
            else None
        )
        if not content_url:
            return None

        filename = str(attachment.get("filename") or "attachment").strip()
        attachment_id = str(attachment.get("id") or filename).strip()
        att_doc_id = _build_attachment_doc_id(ticket_doc.id, attachment_id)

        size = attachment.get("size")
        if isinstance(size, int) and size > _MAX_ATTACHMENT_BYTES:
            logger.warning(
                "Skipping JSM attachment %s (%s bytes > limit)",
                filename,
                size,
            )
            return None

        response = self._request_raw(content_url, extra_headers={"Accept": "*/*"})
        if len(response.content) > _MAX_ATTACHMENT_BYTES:
            logger.warning(
                "Skipping JSM attachment %s (downloaded %s bytes > limit)",
                filename,
                len(response.content),
            )
            return None

        extracted_text = extract_file_text(
            file=io.BytesIO(response.content),
            file_name=filename,
            break_on_unprocessable=False,
        )
        if not extracted_text or not extracted_text.strip():
            return None

        att_created = _parse_jsm_timestamp(attachment.get("created"))
        att_title = f"{ticket_doc.semantic_identifier} - {filename}"
        return Document(
            id=att_doc_id,
            sections=[TextSection(link=content_url, text=extracted_text)],
            source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
            semantic_identifier=att_title,
            title=att_title,
            metadata={
                "parent_ticket": ticket_doc.metadata.get("issue_key", ""),
                "project_key": desk.project_key,
                "service_desk_id": desk.id,
                "filename": filename,
                "mime_type": str(attachment.get("mimeType") or ""),
            },
            doc_updated_at=att_created or ticket_doc.doc_updated_at,
            doc_created_at=att_created or ticket_doc.doc_created_at,
            parent_hierarchy_raw_node_id=desk.project_key,
        )

    def _raise_mapped_api_error(self, e: JiraServiceManagementApiError) -> None:
        if e.status_code == 401:
            raise CredentialExpiredError(
                "Jira Service Management credential appears to be expired or invalid (HTTP 401)."
            ) from e
        if e.status_code == 403:
            raise InsufficientPermissionsError(
                "Your Jira Service Management token does not have sufficient permissions (HTTP 403)."
            ) from e
        if e.status_code == 429:
            raise ConnectorValidationError(
                "Jira Service Management rate limit exceeded (HTTP 429). Please try again later."
            ) from e
        raise ConnectorValidationError(
            f"Jira Service Management API error (HTTP {e.status_code}): {e}"
        ) from e

    def _yield_ticket_attachments(
        self,
        issue_key: str,
        ticket_doc: Document,
        desk: ServiceDeskRef,
    ) -> Iterator[Document | ConnectorFailure]:
        try:
            attachments = self._fetch_request_attachments(issue_key)
        except JiraServiceManagementApiError as e:
            if e.status_code in _FATAL_HTTP_STATUS_CODES:
                self._raise_mapped_api_error(e)
            yield ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=ticket_doc.id, document_link=ticket_doc.id
                ),
                failure_message=(
                    f"Failed to list attachments for JSM ticket {issue_key}: {e}"
                ),
                exception=e,
            )
            return

        for attachment in attachments:
            att_id = str(
                attachment.get("id") or attachment.get("filename") or "attachment"
            )
            att_doc_id = _build_attachment_doc_id(ticket_doc.id, att_id)
            try:
                att_doc = self._build_attachment_document(attachment, ticket_doc, desk)
                if att_doc is not None:
                    yield att_doc
            except SSRFException:
                raise
            except Exception as e:
                logger.warning(
                    "Failed to process attachment %s on JSM ticket %s: %s",
                    att_id,
                    issue_key,
                    e,
                )
                yield ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=att_doc_id,
                        document_link=ticket_doc.id,
                    ),
                    failure_message=(
                        f"Failed to process attachment {att_id} on {issue_key}: {e}"
                    ),
                    exception=e,
                )

    def _process_request(
        self,
        req: dict[str, Any],
        desk: ServiceDeskRef,
        start: SecondsSinceUnixEpoch,
        start_dt: datetime,
        end_dt: datetime,
    ) -> Iterator[Document | ConnectorFailure]:
        issue_key = str(req.get("issueKey") or req.get("issueId") or "unknown")
        doc_id = _build_ticket_doc_id(self.jsm_base_url, issue_key)
        try:
            comments = self._fetch_request_comments(issue_key)
            ticket_doc, updated_at = self._build_ticket_document(req, desk, comments)
        except JiraServiceManagementApiError as e:
            if e.status_code in _FATAL_HTTP_STATUS_CODES:
                self._raise_mapped_api_error(e)
            yield ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=doc_id, document_link=doc_id
                ),
                failure_message=f"Failed to fetch JSM ticket {issue_key}: {e}",
                exception=e,
            )
            return
        except SSRFException:
            raise
        except Exception as e:
            logger.exception("Failed to process JSM ticket %s", issue_key)
            yield ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=doc_id, document_link=doc_id
                ),
                failure_message=f"Failed to process JSM ticket {issue_key}: {e}",
                exception=e,
            )
            return

        if updated_at is not None and (
            (start > 0 and updated_at < start_dt) or updated_at > end_dt
        ):
            return

        yield ticket_doc
        if self.include_attachments:
            yield from self._yield_ticket_attachments(issue_key, ticket_doc, desk)

    @override
    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: JiraServiceManagementCheckpoint,
    ) -> CheckpointOutput[JiraServiceManagementCheckpoint]:
        checkpoint = copy.deepcopy(checkpoint)
        start_dt = datetime.fromtimestamp(start, tz=timezone.utc)
        end_dt = datetime.fromtimestamp(end, tz=timezone.utc)

        if checkpoint.service_desks is None and checkpoint.current_desk is None:
            try:
                desks = self._resolve_service_desks()
            except JiraServiceManagementApiError as e:
                self._raise_mapped_api_error(e)
            checkpoint.service_desks = desks

        if checkpoint.current_desk is None:
            if not checkpoint.service_desks:
                checkpoint.has_more = False
                return checkpoint
            checkpoint.current_desk = checkpoint.service_desks.pop(0)
            checkpoint.start_offset = 0

        desk = checkpoint.current_desk
        if desk.project_key not in checkpoint.emitted_hierarchy_keys:
            yield _build_project_hierarchy_node(self.jsm_base_url, desk)
            checkpoint.emitted_hierarchy_keys.append(desk.project_key)

        try:
            requests_page, is_last_page = self._fetch_request_page(
                desk.id, checkpoint.start_offset
            )
        except JiraServiceManagementApiError as e:
            if e.status_code in _FATAL_HTTP_STATUS_CODES:
                self._raise_mapped_api_error(e)
            raise

        for req in requests_page:
            yield from self._process_request(req, desk, start, start_dt, end_dt)

        if is_last_page or not requests_page:
            checkpoint.current_desk = None
            checkpoint.start_offset = 0
            if not checkpoint.service_desks:
                checkpoint.has_more = False
        else:
            checkpoint.start_offset += len(requests_page)

        return checkpoint

    @override
    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        try:
            desks = self._resolve_service_desks()
        except JiraServiceManagementApiError as e:
            self._raise_mapped_api_error(e)

        slim_batch: list[SlimDocument | HierarchyNode] = []
        emitted_projects: set[str] = set()

        for desk in desks:
            if desk.project_key not in emitted_projects:
                slim_batch.append(
                    _build_project_hierarchy_node(self.jsm_base_url, desk)
                )
                emitted_projects.add(desk.project_key)

            offset = 0
            while True:
                if callback and callback.should_stop():
                    return
                requests_page, is_last_page = self._fetch_request_page(desk.id, offset)
                if not requests_page:
                    break

                for req in requests_page:
                    issue_key = str(
                        req.get("issueKey") or req.get("issueId") or ""
                    ).strip()
                    if not issue_key:
                        continue
                    doc_id = _build_ticket_doc_id(self.jsm_base_url, issue_key)
                    created_at = _parse_jsm_timestamp(req.get("createdDate"))
                    slim_batch.append(
                        SlimDocument(
                            id=doc_id,
                            parent_hierarchy_raw_node_id=desk.project_key,
                            doc_created_at=created_at,
                        )
                    )

                    if self.include_attachments:
                        for attachment in self._fetch_request_attachments(issue_key):
                            att_id = str(
                                attachment.get("id") or attachment.get("filename") or ""
                            ).strip()
                            if not att_id:
                                continue
                            att_created = _parse_jsm_timestamp(
                                attachment.get("created")
                            )
                            slim_batch.append(
                                SlimDocument(
                                    id=_build_attachment_doc_id(doc_id, att_id),
                                    parent_hierarchy_raw_node_id=desk.project_key,
                                    doc_created_at=att_created or created_at,
                                )
                            )

                    if len(slim_batch) >= self.batch_size:
                        yield slim_batch
                        slim_batch = []

                if is_last_page:
                    break
                offset += len(requests_page)

        if slim_batch:
            yield slim_batch

    @override
    def validate_connector_settings(self) -> None:
        if self._session is None or self._api_token is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        try:
            self._resolve_service_desks()
        except (
            ConnectorValidationError,
            CredentialExpiredError,
            InsufficientPermissionsError,
            SSRFException,
        ):
            raise
        except JiraServiceManagementApiError as e:
            self._raise_mapped_api_error(e)
        except Exception as e:
            raise UnexpectedValidationError(
                f"Unexpected Jira Service Management validation error: {e}"
            ) from e

    @override
    def build_dummy_checkpoint(self) -> JiraServiceManagementCheckpoint:
        return JiraServiceManagementCheckpoint(has_more=True)

    @override
    def validate_checkpoint_json(
        self, checkpoint_json: str
    ) -> JiraServiceManagementCheckpoint:
        return JiraServiceManagementCheckpoint.model_validate_json(checkpoint_json)
