import copy
import hashlib
import io
import re
import time
from collections.abc import Generator, Iterator, Mapping
from datetime import datetime, timezone
from typing import Any, NoReturn
from urllib.parse import urlparse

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
    RateLimitedValidationError,
    SourceApiError,
    TimedOutValidationError,
    UnexpectedValidationError,
    UnreachableValidationError,
)
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointOutput,
    GenerateSlimDocumentOutput,
    Resolver,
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
_JIRA_ISSUE_API_PREFIX = "/rest/api/2"
_ATLASSIAN_GATEWAY_ORIGIN = ("https", "api.atlassian.com", 443)
_ATTACHMENT_LINK_ID_RE = re.compile(r"/attachment/(?:(?:content|thumbnail)/)?([^/?#]+)")
_PAGE_LIMIT = 50
_SLIM_PAGE_OVERLAP = 5
_MAX_RETRIES = 4
_INITIAL_BACKOFF_SECONDS = 1.0
_MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024  # 25 MiB safety cap per attachment

_FATAL_HTTP_STATUS_CODES = frozenset({401, 403})
_TRANSIENT_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class JiraServiceManagementApiError(SourceApiError):
    """Raised when the Jira Service Management REST API returns an error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        method: str | None = None,
        url: str | None = None,
        body: str | None = None,
        is_timeout: bool = False,
        is_network_error: bool = False,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            method=method,
            url=url,
            body=body,
        )
        self.is_timeout = is_timeout
        self.is_network_error = is_network_error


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


def _render_field_value(value: object) -> str:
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
            candidate: object = value.get(key)
            if isinstance(candidate, str):
                stripped = candidate.strip()
                if stripped:
                    return stripped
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
    req_type: object = request_data.get("requestType")
    if isinstance(req_type, dict):
        name: object = req_type.get("name")
        if isinstance(name, str):
            stripped = name.strip()
            if stripped:
                return stripped
    return None


def _extract_status_fields(
    request_data: Mapping[str, Any],
) -> tuple[str | None, str | None]:
    current_status: object = request_data.get("currentStatus")
    if not isinstance(current_status, dict):
        return None, None
    status_name: str | None = None
    status_category: str | None = None
    raw_status: object = current_status.get("status")
    if isinstance(raw_status, str):
        stripped_status = raw_status.strip()
        if stripped_status:
            status_name = stripped_status
    raw_cat: object = current_status.get("statusCategory")
    if isinstance(raw_cat, str):
        stripped_cat = raw_cat.strip()
        if stripped_cat:
            status_category = stripped_cat
    return status_name, status_category


def _extract_ticket_link(
    request_data: Mapping[str, Any], jsm_base_url: str, issue_key: str
) -> str:
    links: object = request_data.get("_links")
    if isinstance(links, dict):
        for key in ("agent", "web"):
            raw_link: object = links.get(key)
            if isinstance(raw_link, str):
                stripped = raw_link.strip()
                if stripped:
                    return stripped
    return build_jira_url(jsm_base_url, issue_key)


def _normalized_https_origin(url: str) -> tuple[str, str, int] | None:
    """Return normalized (scheme, host, port) for an HTTPS URL, or None."""
    parsed = urlparse(url.strip())
    hostname = parsed.hostname
    if parsed.scheme.lower() != "https" or hostname is None or not hostname:
        return None
    try:
        port = parsed.port or 443
    except ValueError:
        return None
    return ("https", hostname.lower(), port)


def _build_ticket_doc_id(jsm_base_url: str, issue_key: str) -> str:
    # Namespace JSM document IDs separately from the classic Jira connector
    # (which uses the bare browse URL) so dual-indexed issues never overwrite
    # each other's content or merge access grants across connector pairs.
    return f"jsm:{build_jira_url(jsm_base_url, issue_key)}"


def _extract_attachment_id(attachment: Mapping[str, Any]) -> str | None:
    """Derive a stable, unique attachment identifier without falling back to filename."""
    raw_id: object = attachment.get("id")
    if raw_id is not None:
        cleaned = str(raw_id).strip()
        if cleaned:
            return cleaned

    links: object = attachment.get("_links")
    if isinstance(links, Mapping):
        for link_key in ("jiraRest", "content", "self", "thumbnail"):
            raw_link: object = links.get(link_key)
            if not isinstance(raw_link, str) or not raw_link.strip():
                continue
            link_url = raw_link.strip()
            parsed = urlparse(link_url)
            match = _ATTACHMENT_LINK_ID_RE.search(parsed.path)
            if match is not None:
                segment = str(match.group(1)).strip()
                if segment:
                    return segment
            digest = hashlib.sha256(link_url.encode("utf-8")).hexdigest()[:16]
            return f"link-{digest}"

    return None


def _build_attachment_doc_id(ticket_doc_id: str, attachment_id: str) -> str:
    return f"{ticket_doc_id}#attachment:{attachment_id}"


def _parse_jsm_doc_id(jsm_base_url: str, doc_id: str) -> tuple[str, str | None] | None:
    """Parse ``jsm:<base>/browse/<issueKey>[#attachment:<attachmentId>]``."""
    prefix = f"jsm:{jsm_base_url.rstrip('/')}/browse/"
    if not doc_id.startswith(prefix):
        return None
    remainder = doc_id[len(prefix) :]
    if "#attachment:" in remainder:
        issue_key, attachment_id = remainder.split("#attachment:", 1)
        if not attachment_id or attachment_id.strip() != attachment_id:
            return None
    else:
        issue_key, attachment_id = remainder, None

    if (
        not issue_key
        or issue_key in (".", "..")
        or issue_key.strip() != issue_key
        or any(ch in issue_key for ch in ("/", "?", "#", "\\"))
        or any(ch.isspace() for ch in issue_key)
    ):
        return None
    return issue_key, attachment_id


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
    CheckpointedConnector[JiraServiceManagementCheckpoint], SlimConnector, Resolver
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
        include_internal_comments: bool = False,
        include_attachments: bool = False,
        comment_email_blacklist: list[str] | None = None,
        scoped_token: bool = False,
        batch_size: int = INDEX_BATCH_SIZE,
    ) -> None:
        self.jsm_base_url = jsm_base_url.strip().rstrip("/")
        self.project_key = (
            project_key.strip()
            if project_key is not None and project_key.strip()
            else None
        )
        self.service_desk_id = (
            service_desk_id.strip()
            if service_desk_id is not None and service_desk_id.strip()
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
        self._issue_updated_endpoint_unsupported: bool = False

    def _allowed_credential_origins(self) -> set[tuple[str, str, int]]:
        base_origin = _normalized_https_origin(self.jsm_base_url)
        if base_origin is None:
            raise ConnectorValidationError(
                "Jira Service Management requires an https:// base URL for credential-bearing requests."
            )
        origins: set[tuple[str, str, int]] = {base_origin}
        if self.scoped_token:
            origins.add(_ATLASSIAN_GATEWAY_ORIGIN)
        if self._resolved_api_base_url is not None:
            resolved_origin = _normalized_https_origin(self._resolved_api_base_url)
            if resolved_origin is not None:
                origins.add(resolved_origin)
        return origins

    def _validate_credential_url(self, url: str) -> None:
        origin = _normalized_https_origin(url)
        if origin is None:
            raise ConnectorValidationError(
                "Jira Service Management requires HTTPS for credential-bearing requests."
            )
        allowed = self._allowed_credential_origins()
        if origin not in allowed:
            raise ConnectorValidationError(
                f"Refusing to send Jira Service Management credentials to untrusted origin: {origin[0]}://{origin[1]}:{origin[2]}"
            )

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

        self._validate_credential_url(self.jsm_base_url)
        if not self.scoped_token:
            self._resolved_api_base_url = self.jsm_base_url
            return self._resolved_api_base_url

        session = self._get_session()
        try:
            resolved = scoped_url(self.jsm_base_url, "jira", session).rstrip("/")
        except KeyError as e:
            raise ConnectorValidationError(
                f"{self.jsm_base_url}/_edge/tenant_info returned no Atlassian cloud ID."
            ) from e
        except requests.Timeout as e:
            raise TimedOutValidationError(
                f"Timed out resolving Atlassian Cloud ID for scoped token: {e}"
            ) from e
        except requests.RequestException as e:
            raise UnreachableValidationError(
                f"Failed to resolve Atlassian Cloud ID for scoped token: {e}"
            ) from e
        self._validate_credential_url(resolved)
        self._resolved_api_base_url = resolved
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
        self._validate_credential_url(url)
        session = self._get_session()
        headers = self._build_request_headers()
        if extra_headers is not None:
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
            except requests.Timeout as e:
                if attempt == _MAX_RETRIES:
                    raise JiraServiceManagementApiError(
                        f"Timed out contacting Jira Service Management: {e}",
                        status_code=None,
                        method="GET",
                        url=url,
                        is_timeout=True,
                        is_network_error=True,
                    ) from e
                time.sleep(backoff)
                backoff *= 2
                continue
            except requests.RequestException as e:
                if attempt == _MAX_RETRIES:
                    raise JiraServiceManagementApiError(
                        f"Network error contacting Jira Service Management: {e}",
                        status_code=None,
                        method="GET",
                        url=url,
                        is_network_error=True,
                    ) from e
                time.sleep(backoff)
                backoff *= 2
                continue

            if response.status_code in _TRANSIENT_HTTP_STATUS_CODES:
                if attempt == _MAX_RETRIES:
                    raise JiraServiceManagementApiError(
                        f"Jira Service Management returned HTTP {response.status_code}",
                        status_code=response.status_code,
                        method="GET",
                        url=url,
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
                    method="GET",
                    url=url,
                    body=response.text,
                )

            return response

        raise JiraServiceManagementApiError(
            "Exhausted retries contacting Jira Service Management",
            status_code=None,
            method="GET",
            url=url,
            is_network_error=True,
        )

    def _api_get_url(
        self, url: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        response = self._request_raw(url, params=params)
        try:
            payload = response.json()
        except ValueError as e:
            raise JiraServiceManagementApiError(
                f"Invalid JSON from Jira Service Management endpoint {url}: {e}",
                status_code=response.status_code,
                method="GET",
                url=url,
                body=response.text,
            ) from e
        if not isinstance(payload, dict):
            raise JiraServiceManagementApiError(
                f"Unexpected response shape from Jira Service Management endpoint {url}",
                status_code=response.status_code,
                method="GET",
                url=url,
                body=response.text,
            )
        return payload

    def _api_get(
        self, path: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        api_base = self._get_api_base_url()
        url = f"{api_base}{_JSM_API_PREFIX}{path}"
        return self._api_get_url(url, params=params)

    def _paginate_values(
        self, path: str, params: dict[str, Any] | None = None
    ) -> Iterator[dict[str, Any]]:
        start = 0
        while True:
            page_params = {**(params or {}), "start": start, "limit": _PAGE_LIMIT}
            data = self._api_get(path, params=page_params)
            values = data.get("values")
            if not isinstance(values, list):
                raise JiraServiceManagementApiError(
                    f"Unexpected 'values' field from Jira Service Management endpoint {path}",
                    status_code=200,
                    method="GET",
                    url=path,
                )
            if not values:
                if data.get("isLastPage") is False:
                    raise JiraServiceManagementApiError(
                        f"Empty non-final page returned by Jira Service Management endpoint {path} at start={start}",
                        status_code=200,
                        method="GET",
                        url=path,
                    )
                break

            for item in values:
                if not isinstance(item, dict):
                    raise JiraServiceManagementApiError(
                        f"Unusable record returned by Jira Service Management endpoint {path}",
                        status_code=200,
                        method="GET",
                        url=path,
                    )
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

        if self.service_desk_id is not None:
            desks = [d for d in desks if d.id == self.service_desk_id]
        if self.project_key is not None:
            target_key = self.project_key.lower()
            desks = [d for d in desks if d.project_key.lower() == target_key]

        if (
            self.project_key is not None or self.service_desk_id is not None
        ) and not desks:
            criteria = ", ".join(
                part
                for part in (
                    f"project_key='{self.project_key}'"
                    if self.project_key is not None
                    else "",
                    (
                        f"service_desk_id='{self.service_desk_id}'"
                        if self.service_desk_id is not None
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
        if not isinstance(raw_values, list):
            raise JiraServiceManagementApiError(
                f"Unexpected 'values' field from Jira Service Management /request endpoint for service desk {service_desk_id}",
                status_code=200,
                method="GET",
                url="/request",
            )
        if any(not isinstance(item, dict) for item in raw_values):
            raise JiraServiceManagementApiError(
                f"Unusable request record from Jira Service Management /request endpoint for service desk {service_desk_id} at start={start}",
                status_code=200,
                method="GET",
                url="/request",
            )
        values: list[dict[str, Any]] = raw_values
        is_last_page = bool(data.get("isLastPage", len(raw_values) < _PAGE_LIMIT))
        if not is_last_page and not values:
            raise JiraServiceManagementApiError(
                f"Empty non-final request page for service desk {service_desk_id} at start={start}",
                status_code=200,
                method="GET",
                url="/request",
            )
        return values, is_last_page

    def _fetch_single_request(self, issue_key: str) -> dict[str, Any]:
        return self._api_get(
            f"/request/{issue_key}",
            params={"expand": "participant,status,sla,requestType"},
        )

    def _fetch_request_comments(self, issue_key: str) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "public": "true",
            "internal": "true" if self.include_internal_comments else "false",
        }
        return list(self._paginate_values(f"/request/{issue_key}/comment", params))

    def _fetch_request_attachments(self, issue_key: str) -> list[dict[str, Any]]:
        return list(self._paginate_values(f"/request/{issue_key}/attachment"))

    def _fetch_issue_updated_at(
        self, issue_key: str, request_data: Mapping[str, Any]
    ) -> datetime | None:
        """Fetch the issue's authoritative modification timestamp from Jira.

        The JSM ``/request`` payload only carries ``createdDate`` and
        ``currentStatus.statusDate``; editing a ticket's summary, description,
        custom fields, comments, or attachments updates the underlying Jira
        issue's ``fields.updated`` timestamp. If the Jira issue endpoint is not
        accessible to the token (e.g., JSM-only scoped token returning 403/404),
        return ``None`` so the caller leaves ``doc_updated_at`` unset and relies
        on Onyx's content-hash change detection instead of suppressing edits.
        """
        for key in ("updatedDate", "updated"):
            if (parsed := _parse_jsm_timestamp(request_data.get(key))) is not None:
                return parsed

        if self._issue_updated_endpoint_unsupported:
            return None

        api_base = self._get_api_base_url()
        issue_url = f"{api_base}{_JIRA_ISSUE_API_PREFIX}/issue/{issue_key}"
        try:
            payload = self._api_get_url(issue_url, params={"fields": "updated"})
        except JiraServiceManagementApiError as e:
            if e.status_code == 401:
                self._raise_mapped_api_error(e)
            if e.status_code in (403, 404):
                logger.info(
                    "Jira issue updated timestamp endpoint unavailable (HTTP %s); "
                    "falling back to content-hash change detection for JSM tickets.",
                    e.status_code,
                )
                self._issue_updated_endpoint_unsupported = True
                return None
            logger.warning(
                "Could not fetch authoritative updated timestamp for JSM ticket %s: %s",
                issue_key,
                e,
            )
            return None

        fields = payload.get("fields")
        if isinstance(fields, Mapping):
            return _parse_jsm_timestamp(fields.get("updated"))
        return None

    def _format_comments(self, comments: list[dict[str, Any]]) -> list[str]:
        formatted: list[str] = []

        for comment in comments:
            is_public = comment.get("public", True)
            if not is_public and not self.include_internal_comments:
                continue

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

        return formatted

    def _build_ticket_document(
        self,
        request_data: dict[str, Any],
        desk: ServiceDeskRef,
        comments: list[dict[str, Any]],
        *,
        authoritative_updated_at: datetime | None = None,
    ) -> tuple[Document, datetime | None]:
        issue_key = str(
            request_data.get("issueKey") or request_data.get("issueId") or ""
        ).strip()
        if not issue_key:
            raise ValueError("JSM request payload is missing both issueKey and issueId")

        summary, description, extra_fields = _extract_request_fields(request_data)
        comment_lines = self._format_comments(comments)

        created_at = _parse_jsm_timestamp(request_data.get("createdDate"))
        status_name, status_category = _extract_status_fields(request_data)

        # Only populate doc_updated_at when an authoritative modification
        # timestamp covering all indexed content is available; otherwise leave
        # it None so Onyx's indexing pipeline falls through to content-hash
        # comparison rather than skipping edited descriptions/fields.
        updated_at = authoritative_updated_at

        ticket_link = _extract_ticket_link(request_data, self.jsm_base_url, issue_key)

        doc_id = _build_ticket_doc_id(self.jsm_base_url, issue_key)
        title = f"{issue_key}: {summary}" if summary else issue_key

        text_parts: list[str] = [title]
        if description:
            text_parts.append(description)
        for label, value in extra_fields:
            text_parts.append(f"{label}: {value}")
        sla_metadata = _extract_sla_metadata(request_data)
        request_type_name = _extract_request_type_name(request_data)
        if status_name is not None:
            status_line = (
                f"Status: {status_name} ({status_category})"
                if status_category is not None
                else f"Status: {status_name}"
            )
            text_parts.append(status_line)
        if request_type_name is not None:
            text_parts.append(f"Request Type: {request_type_name}")
        if "sla_names" in sla_metadata:
            sla_list = sla_metadata["sla_names"]
            sla_text = ", ".join(sla_list) if isinstance(sla_list, list) else sla_list
            text_parts.append(
                f"SLA: {sla_text} (breached: {sla_metadata.get('sla_breached', 'false')})"
            )
        if comment_lines:
            text_parts.append("Comments:\n" + "\n\n".join(comment_lines))

        metadata: dict[str, str | list[str]] = {
            "issue_key": issue_key,
            "service_desk_id": desk.id,
            "project_key": desk.project_key,
            "project_name": desk.project_name,
        }
        if status_name is not None:
            metadata["status"] = status_name
        if status_category is not None:
            metadata["status_category"] = status_category
        if request_type_name is not None:
            metadata["request_type"] = request_type_name
        if created_at is not None:
            metadata["created_at"] = created_at.isoformat()

        reporter = best_effort_basic_expert_info(request_data.get("reporter"))
        if reporter is not None:
            if reporter.display_name is not None and reporter.display_name:
                metadata["reporter"] = reporter.display_name
            if reporter.email is not None and reporter.email:
                metadata["reporter_email"] = reporter.email

        participants = _extract_participants(request_data)
        participant_names: list[str] = []
        for p in participants:
            if p.display_name is not None and p.display_name:
                participant_names.append(p.display_name)
            elif p.email is not None and p.email:
                participant_names.append(p.email)
        if participant_names:
            metadata["participants"] = participant_names

        metadata.update(sla_metadata)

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

    def _resolve_attachment_download_url(self, content_url: str) -> str:
        """Route site-host attachment links through the Atlassian gateway for scoped tokens."""
        if not self.scoped_token:
            return content_url
        base_origin = _normalized_https_origin(self.jsm_base_url)
        content_origin = _normalized_https_origin(content_url)
        if base_origin is None or content_origin != base_origin:
            return content_url
        parsed_base = urlparse(self.jsm_base_url)
        parsed_content = urlparse(content_url)
        base_path = parsed_base.path.rstrip("/")
        rel_path = parsed_content.path
        if base_path and rel_path.startswith(base_path):
            rel_path = rel_path[len(base_path) :]
        gateway_url = f"{self._get_api_base_url()}{rel_path}"
        if parsed_content.query:
            gateway_url = f"{gateway_url}?{parsed_content.query}"
        return gateway_url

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
        attachment_id = _extract_attachment_id(attachment)
        if attachment_id is None:
            return None
        att_doc_id = _build_attachment_doc_id(ticket_doc.id, attachment_id)

        size = attachment.get("size")
        if isinstance(size, int) and size > _MAX_ATTACHMENT_BYTES:
            logger.warning(
                "Skipping JSM attachment %s (%s bytes > limit)",
                filename,
                size,
            )
            return None

        download_url = self._resolve_attachment_download_url(content_url)
        response = self._request_raw(download_url, extra_headers={"Accept": "*/*"})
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

    def _raise_mapped_api_error(self, e: JiraServiceManagementApiError) -> NoReturn:
        if e.status_code == 401:
            raise CredentialExpiredError(
                "Jira Service Management credential appears to be expired or invalid (HTTP 401)."
            ) from e
        if e.status_code == 403:
            raise InsufficientPermissionsError(
                "Your Jira Service Management token does not have sufficient permissions (HTTP 403)."
            ) from e
        if e.status_code == 429:
            raise RateLimitedValidationError(
                "Jira Service Management rate limit exceeded (HTTP 429). Please try again later."
            ) from e
        if e.is_timeout:
            raise TimedOutValidationError(
                f"Timed out contacting Jira Service Management: {e}"
            ) from e
        if e.is_network_error:
            raise UnreachableValidationError(
                f"Unable to reach Jira Service Management: {e}"
            ) from e
        if e.status_code is not None and e.status_code >= 500:
            raise UnexpectedValidationError(
                f"Jira Service Management server error (HTTP {e.status_code}): {e}"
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
        ticket_link = build_jira_url(self.jsm_base_url, issue_key)
        try:
            attachments = self._fetch_request_attachments(issue_key)
        except JiraServiceManagementApiError as e:
            if e.status_code in _FATAL_HTTP_STATUS_CODES:
                self._raise_mapped_api_error(e)
            yield ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=ticket_doc.id, document_link=ticket_link
                ),
                failure_message=(
                    f"Failed to list attachments for JSM ticket {issue_key}: {e}"
                ),
                exception=e,
            )
            return

        for attachment in attachments:
            att_id = _extract_attachment_id(attachment)
            if att_id is None:
                continue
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
                        document_link=ticket_link,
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
        ticket_link = build_jira_url(self.jsm_base_url, issue_key)
        try:
            authoritative_updated_at = self._fetch_issue_updated_at(issue_key, req)
            if authoritative_updated_at is not None and (
                (start > 0 and authoritative_updated_at < start_dt)
                or authoritative_updated_at > end_dt
            ):
                return
            comments = self._fetch_request_comments(issue_key)
            ticket_doc, updated_at = self._build_ticket_document(
                req,
                desk,
                comments,
                authoritative_updated_at=authoritative_updated_at,
            )
        except JiraServiceManagementApiError as e:
            if e.status_code in _FATAL_HTTP_STATUS_CODES:
                self._raise_mapped_api_error(e)
            yield ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=doc_id, document_link=ticket_link
                ),
                failure_message=f"Failed to fetch JSM ticket {issue_key}: {e}",
                exception=e,
            )
            return
        except (SSRFException, CredentialExpiredError, InsufficientPermissionsError):
            raise
        except Exception as e:
            logger.exception("Failed to process JSM ticket %s", issue_key)
            yield ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=doc_id, document_link=ticket_link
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
            if checkpoint.service_desks is None or not checkpoint.service_desks:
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
            if checkpoint.service_desks is None or not checkpoint.service_desks:
                checkpoint.has_more = False
        else:
            checkpoint.start_offset += len(requests_page)

        return checkpoint

    def _iter_desk_requests_for_slim(
        self,
        desk: ServiceDeskRef,
        callback: IndexingHeartbeatInterface | None,
    ) -> Iterator[dict[str, Any]]:
        """Walk requests for one desk while absorbing small shifts and aborting on drift."""
        offset = 0
        pages_read = 0
        seen_keys: set[str] = set()
        initial_head_keys: list[str] | None = None
        expected_overlap_keys: set[str] = set()

        while True:
            if callback is not None and callback.should_stop():
                raise RuntimeError(
                    "Jira Service Management slim retrieval: stop signal detected"
                )
            requests_page, is_last_page = self._fetch_request_page(desk.id, offset)
            if not requests_page:
                if not is_last_page:
                    raise RuntimeError(
                        f"Jira Service Management slim retrieval: empty non-final request page for service desk {desk.id} at offset {offset}"
                    )
                break

            page_keys = [
                str(req.get("issueKey") or req.get("issueId") or "").strip()
                for req in requests_page
            ]
            if pages_read == 0:
                initial_head_keys = page_keys
            elif expected_overlap_keys and not any(
                key in expected_overlap_keys for key in page_keys if key
            ):
                raise RuntimeError(
                    f"Jira Service Management slim retrieval: pagination shift detected for service desk {desk.id} at offset {offset}"
                )

            pages_read += 1
            for req, issue_key in zip(requests_page, page_keys, strict=True):
                if not issue_key or issue_key in seen_keys:
                    continue
                seen_keys.add(issue_key)
                yield req

            if is_last_page:
                break

            overlap = (
                min(_SLIM_PAGE_OVERLAP, len(requests_page) // 2)
                if len(requests_page) >= 2
                else 0
            )
            if overlap > 0:
                expected_overlap_keys = {k for k in page_keys[-overlap:] if k}
                offset += len(requests_page) - overlap
            else:
                expected_overlap_keys = set()
                offset += len(requests_page)

        if pages_read > 1 and initial_head_keys is not None:
            if callback is not None and callback.should_stop():
                raise RuntimeError(
                    "Jira Service Management slim retrieval: stop signal detected"
                )
            post_page, _ = self._fetch_request_page(desk.id, 0)
            post_head_keys = [
                str(req.get("issueKey") or req.get("issueId") or "").strip()
                for req in post_page
            ]
            if post_head_keys != initial_head_keys:
                raise RuntimeError(
                    f"Jira Service Management slim retrieval: request ordering shifted during multi-page traversal for service desk {desk.id}"
                )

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
            # A partial slim listing would be interpreted as deleted tickets,
            # so a stop signal must abort with an exception rather than ending
            # the generator normally.
            if callback is not None and callback.should_stop():
                raise RuntimeError(
                    "Jira Service Management slim retrieval: stop signal detected"
                )
            if desk.project_key not in emitted_projects:
                slim_batch.append(
                    _build_project_hierarchy_node(self.jsm_base_url, desk)
                )
                emitted_projects.add(desk.project_key)

            for req in self._iter_desk_requests_for_slim(desk, callback):
                issue_key = str(req.get("issueKey") or req.get("issueId") or "").strip()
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
                        att_id = _extract_attachment_id(attachment)
                        if att_id is None:
                            continue
                        att_created = _parse_jsm_timestamp(attachment.get("created"))
                        slim_batch.append(
                            SlimDocument(
                                id=_build_attachment_doc_id(doc_id, att_id),
                                parent_hierarchy_raw_node_id=desk.project_key,
                                doc_created_at=att_created or created_at,
                            )
                        )

                if len(slim_batch) >= self.batch_size:
                    batch_len = len(slim_batch)
                    yield slim_batch
                    slim_batch = []
                    if callback is not None:
                        if callback.should_stop():
                            raise RuntimeError(
                                "Jira Service Management slim retrieval: stop signal detected"
                            )
                        callback.progress("jsm_slim_retrieval", batch_len)

        if slim_batch:
            if callback is not None and callback.should_stop():
                raise RuntimeError(
                    "Jira Service Management slim retrieval: stop signal detected"
                )
            yield slim_batch

    def _parse_reindex_targets(
        self, errors: list[ConnectorFailure]
    ) -> tuple[dict[str, list[tuple[str, str | None]]], list[ConnectorFailure]]:
        requested_by_issue: dict[str, list[tuple[str, str | None]]] = {}
        invalid_failures: list[ConnectorFailure] = []
        seen_doc_ids: set[str] = set()

        for failure in errors:
            if failure.failed_document is None:
                continue
            doc_id = failure.failed_document.document_id
            if doc_id in seen_doc_ids:
                continue
            seen_doc_ids.add(doc_id)

            parsed = _parse_jsm_doc_id(self.jsm_base_url, doc_id)
            if parsed is None:
                invalid_failures.append(
                    ConnectorFailure(
                        failed_document=DocumentFailure(
                            document_id=doc_id,
                            document_link=failure.failed_document.document_link
                            or doc_id,
                        ),
                        failure_message=(
                            f"'{doc_id}' is not a Jira Service Management document ID "
                            f"of the form jsm:{self.jsm_base_url}/browse/<ISSUE-KEY>"
                        ),
                    )
                )
                continue

            issue_key, attachment_id = parsed
            requested_by_issue.setdefault(issue_key, []).append((doc_id, attachment_id))

        return requested_by_issue, invalid_failures

    @staticmethod
    def _make_reindex_failures(
        doc_ids: list[str],
        ticket_link: str,
        message: str,
        exception: Exception | None = None,
    ) -> list[ConnectorFailure]:
        return [
            ConnectorFailure(
                failed_document=DocumentFailure(
                    document_id=doc_id, document_link=ticket_link
                ),
                failure_message=message,
                exception=exception,
            )
            for doc_id in doc_ids
        ]

    def _reindex_requested_attachments(
        self,
        issue_key: str,
        ticket_doc: Document,
        desk: ServiceDeskRef,
        pending_atts: list[tuple[str, str]],
        ticket_link: str,
    ) -> Generator[Document | ConnectorFailure, None, None]:
        pending_doc_ids = [doc_id for doc_id, _ in pending_atts]
        if not self.include_attachments:
            yield from self._make_reindex_failures(
                pending_doc_ids,
                ticket_link,
                "Attachment indexing is disabled on this Jira Service Management connector",
            )
            return

        try:
            attachments = self._fetch_request_attachments(issue_key)
        except JiraServiceManagementApiError as e:
            if e.status_code in _FATAL_HTTP_STATUS_CODES:
                self._raise_mapped_api_error(e)
            yield from self._make_reindex_failures(
                pending_doc_ids,
                ticket_link,
                f"Failed to list attachments for JSM ticket {issue_key}: {e}",
                e,
            )
            return

        att_by_id: dict[str, dict[str, Any]] = {}
        for att in attachments:
            extracted_id = _extract_attachment_id(att)
            if extracted_id is not None and extracted_id not in att_by_id:
                att_by_id[extracted_id] = att

        for doc_id, att_id in pending_atts:
            att_record = att_by_id.get(att_id)
            if att_record is None:
                yield from self._make_reindex_failures(
                    [doc_id],
                    ticket_link,
                    f"Attachment {att_id} was not found on JSM ticket {issue_key}",
                )
                continue
            try:
                att_doc = self._build_attachment_document(att_record, ticket_doc, desk)
            except SSRFException:
                raise
            except Exception as e:
                yield from self._make_reindex_failures(
                    [doc_id],
                    ticket_link,
                    f"Failed to process attachment {att_id} on {issue_key}: {e}",
                    e,
                )
                continue

            if att_doc is None:
                yield from self._make_reindex_failures(
                    [doc_id],
                    ticket_link,
                    f"Attachment {att_id} on JSM ticket {issue_key} was skipped "
                    "(unsupported, empty, or over size limit)",
                )
                continue
            yield att_doc

    def _verify_credential_access_after_ticket_403(self) -> None:
        """Probe a credential-wide endpoint to separate ticket-level 403 from revoked access."""
        try:
            self._api_get("/servicedesk", params={"start": 0, "limit": 1})
        except JiraServiceManagementApiError as probe_err:
            if probe_err.status_code in _FATAL_HTTP_STATUS_CODES:
                self._raise_mapped_api_error(probe_err)

    def _fetch_reindex_ticket(
        self,
        issue_key: str,
        desks_by_id: dict[str, ServiceDeskRef],
        wants_ticket: bool,
        target_doc_ids: list[str],
        ticket_link: str,
    ) -> tuple[Document, ServiceDeskRef] | list[ConnectorFailure]:
        try:
            req = self._fetch_single_request(issue_key)
        except JiraServiceManagementApiError as e:
            if e.status_code == 401:
                self._raise_mapped_api_error(e)
            if e.status_code == 403:
                self._verify_credential_access_after_ticket_403()
            return self._make_reindex_failures(
                target_doc_ids,
                ticket_link,
                f"Failed to fetch JSM ticket {issue_key}: {e}",
                e,
            )
        except (
            SSRFException,
            CredentialExpiredError,
            InsufficientPermissionsError,
        ):
            raise
        except Exception as e:
            logger.exception("Failed to fetch JSM ticket %s for reindex", issue_key)
            return self._make_reindex_failures(
                target_doc_ids,
                ticket_link,
                f"Failed to fetch JSM ticket {issue_key}: {e}",
                e,
            )

        desk = desks_by_id.get(str(req.get("serviceDeskId") or "").strip())
        if desk is None:
            return self._make_reindex_failures(
                target_doc_ids,
                ticket_link,
                f"JSM ticket {issue_key} is outside the connector's "
                "configured service desk or project scope",
            )

        try:
            comments = self._fetch_request_comments(issue_key) if wants_ticket else []
            authoritative_updated_at = self._fetch_issue_updated_at(issue_key, req)
            ticket_doc, _ = self._build_ticket_document(
                req,
                desk,
                comments,
                authoritative_updated_at=authoritative_updated_at,
            )
            return ticket_doc, desk
        except JiraServiceManagementApiError as e:
            if e.status_code in _FATAL_HTTP_STATUS_CODES:
                self._raise_mapped_api_error(e)
            return self._make_reindex_failures(
                target_doc_ids,
                ticket_link,
                f"Failed to fetch JSM ticket {issue_key}: {e}",
                e,
            )
        except (
            SSRFException,
            CredentialExpiredError,
            InsufficientPermissionsError,
        ):
            raise
        except Exception as e:
            logger.exception("Failed to process JSM ticket %s for reindex", issue_key)
            return self._make_reindex_failures(
                target_doc_ids,
                ticket_link,
                f"Failed to process JSM ticket {issue_key}: {e}",
                e,
            )

    def _reindex_single_issue(
        self,
        issue_key: str,
        targets: list[tuple[str, str | None]],
        desks_by_id: dict[str, ServiceDeskRef],
        emitted_projects: set[str],
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        ticket_link = build_jira_url(self.jsm_base_url, issue_key)
        wants_ticket = any(att_id is None for _, att_id in targets)
        target_doc_ids = [doc_id for doc_id, _ in targets]

        fetched = self._fetch_reindex_ticket(
            issue_key, desks_by_id, wants_ticket, target_doc_ids, ticket_link
        )
        if isinstance(fetched, list):
            yield from fetched
            return

        ticket_doc, desk = fetched
        if desk.project_key not in emitted_projects:
            yield _build_project_hierarchy_node(self.jsm_base_url, desk)
            emitted_projects.add(desk.project_key)

        handled_att_doc_ids: set[str] = set()
        if wants_ticket:
            yield ticket_doc
            if self.include_attachments:
                for item in self._yield_ticket_attachments(issue_key, ticket_doc, desk):
                    if isinstance(item, Document):
                        handled_att_doc_ids.add(item.id)
                    elif item.failed_document is not None:
                        handled_att_doc_ids.add(item.failed_document.document_id)
                    yield item

        pending_atts = [
            (doc_id, att_id)
            for doc_id, att_id in targets
            if att_id is not None and doc_id not in handled_att_doc_ids
        ]
        if pending_atts:
            yield from self._reindex_requested_attachments(
                issue_key, ticket_doc, desk, pending_atts, ticket_link
            )

    @override
    def reindex(
        self,
        errors: list[ConnectorFailure],
        include_permissions: bool = False,  # noqa: ARG002
    ) -> Generator[Document | ConnectorFailure | HierarchyNode, None, None]:
        requested_by_issue, invalid_failures = self._parse_reindex_targets(errors)
        yield from invalid_failures

        if not requested_by_issue:
            return

        try:
            desks = self._resolve_service_desks()
        except JiraServiceManagementApiError as e:
            self._raise_mapped_api_error(e)

        desks_by_id: dict[str, ServiceDeskRef] = {d.id: d for d in desks}
        emitted_projects: set[str] = set()

        for issue_key, targets in requested_by_issue.items():
            self.report_reindex_progress()
            yield from self._reindex_single_issue(
                issue_key, targets, desks_by_id, emitted_projects
            )

    @override
    def validate_connector_settings(self) -> None:
        if self._session is None or self._api_token is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        try:
            self._resolve_service_desks()
        except (
            ConnectorValidationError,
            UnexpectedValidationError,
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
