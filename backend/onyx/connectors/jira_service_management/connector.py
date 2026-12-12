"""Jira Service Management connector for Onyx.

Indexes customer requests, portal form fields, request types, statuses, and
public (or optionally internal) comments from Atlassian Jira Service Management.
Issues are enumerated project-wide via Jira's JQL search API so agents index all
accessible tickets in selected Service Desk projects, and JSM-specific customer
request details and public/internal comments are hydrated from
``/rest/servicedeskapi/``.
"""

from __future__ import annotations

import copy
import time
from collections.abc import Generator
from datetime import datetime, timedelta
from typing import Any

from typing_extensions import override

from onyx.configs.app_configs import (
    INDEX_BATCH_SIZE,
    JIRA_CONNECTOR_MAX_TICKET_SIZE,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.connector_config import site_url_key
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointOutput,
    GenerateDocumentsOutput,
    GenerateSlimDocumentOutput,
    LoadConnector,
    PollConnector,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.jira.utils import build_jira_url, rich_text
from onyx.connectors.jira_service_management.client import (
    JSM_API_TOKEN_KEY,
    JSM_USER_EMAIL_KEY,
    JsmApiError,
    JsmClient,
)
from onyx.connectors.jira_service_management.models import (
    JsmComment,
    JsmCustomerRequest,
    JsmFieldValue,
    JsmRequestType,
    JsmServiceDesk,
    JsmUser,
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
from onyx.db.enums import HierarchyNodeType
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger
from onyx.utils.url import SSRFException

logger = setup_logger()

_JSM_PAGE_SIZE = 50
_ONE_DAY_SECONDS = timedelta(hours=24).total_seconds()
_RUN_FAILING_STATUS_CODES = frozenset({401, 403, 429})


def _fails_the_whole_run(error: Exception) -> bool:
    if isinstance(
        error, (CredentialExpiredError, InsufficientPermissionsError, SSRFException)
    ):
        return True
    return (
        isinstance(error, JsmApiError)
        and error.status_code in _RUN_FAILING_STATUS_CODES
    )


def _format_field_value(value: Any) -> str:
    """Convert any JSM requestFieldValue payload into clean plain text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        # Atlassian Document Format (Cloud v3 rich text)
        if value.get("type") == "doc" and isinstance(value.get("content"), list):
            return rich_text(value).strip()
        # Select / priority / user / option objects returned by JSM portal fields
        for key in ("value", "name", "displayName", "label", "emailAddress"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return ""
    if isinstance(value, list):
        parts = [_format_field_value(item) for item in value]
        return ", ".join(part for part in parts if part)
    return str(value).strip()


def _user_to_expert(user: JsmUser | None) -> BasicExpertInfo | None:
    if user is None:
        return None
    display_name = user.display_name or user.name
    email = user.email_address
    if not display_name and not email:
        return None
    return BasicExpertInfo(display_name=display_name, email=email)


def _service_desk_node_id(site_base_url: str, service_desk_id: str) -> str:
    """Site-qualified hierarchy node ID so separate JSM sites never collide."""
    return f"jsm:{site_url_key(site_base_url)}:servicedesk:{service_desk_id}"


def _request_type_node_id(
    site_base_url: str, service_desk_id: str, request_type_id: str
) -> str:
    """Site-qualified hierarchy node ID for a Service Desk Request Type."""
    return f"jsm:{site_url_key(site_base_url)}:requesttype:{service_desk_id}:{request_type_id}"


def _request_timestamps(
    request: JsmCustomerRequest, comments: list[JsmComment]
) -> tuple[datetime | None, datetime | None]:
    """Return ``(created_at, updated_at)`` in UTC for a JSM customer request.

    Considers the Jira issue's actual ``updated`` field alongside
    ``createdDate``, ``currentStatus.statusDate``, and comment timestamps so
    field/description edits without status transitions are never missed.
    """
    created_at = (
        request.created_date.to_utc_datetime() if request.created_date else None
    )
    candidates: list[datetime] = []
    if created_at is not None:
        candidates.append(created_at)
    if request.issue_updated is not None:
        issue_updated_dt = request.issue_updated.to_utc_datetime()
        if issue_updated_dt is not None:
            candidates.append(issue_updated_dt)
    if request.current_status and request.current_status.status_date:
        status_dt = request.current_status.status_date.to_utc_datetime()
        if status_dt is not None:
            candidates.append(status_dt)
    for comment in comments:
        if comment.created:
            comment_dt = comment.created.to_utc_datetime()
            if comment_dt is not None:
                candidates.append(comment_dt)

    updated_at = max(candidates) if candidates else created_at
    return created_at, updated_at


def _in_time_window(
    timestamp: datetime | None,
    start: SecondsSinceUnixEpoch,
    end: SecondsSinceUnixEpoch,
) -> bool:
    if timestamp is None:
        return True
    epoch = timestamp.timestamp()
    return start <= epoch <= end


def _extract_summary_description_and_fields(
    field_values: list[JsmFieldValue],
) -> tuple[str, str, list[tuple[str, str]]]:
    summary = ""
    description = ""
    extra_fields: list[tuple[str, str]] = []

    for field in field_values:
        rendered = _format_field_value(field.value)
        if not rendered:
            rendered = _format_field_value(field.rendered_value)
        if not rendered:
            continue

        fid = field.field_id.lower()
        if fid == "summary":
            summary = rendered
        elif fid == "description":
            description = rendered
        else:
            label = (field.label or field.field_id).strip()
            extra_fields.append((label, rendered))

    return summary, description, extra_fields


def _format_comment_lines(
    comments: list[JsmComment],
    *,
    include_internal: bool,
    comment_email_blacklist: frozenset[str],
) -> list[str]:
    lines: list[str] = []
    for comment in comments:
        if not include_internal and not comment.public:
            continue
        author_email = (
            (comment.author.email_address or "").strip().lower()
            if comment.author
            else ""
        )
        if author_email and author_email in comment_email_blacklist:
            continue

        body_text = _format_field_value(comment.body)
        if not body_text:
            continue

        author_name = (
            comment.author.display_name or comment.author.name or author_email
            if comment.author
            else ""
        )
        visibility_tag = "[Public Comment]" if comment.public else "[Internal Note]"
        prefix = (
            f"{visibility_tag} {author_name}: " if author_name else f"{visibility_tag} "
        )
        lines.append(f"{prefix}{body_text}")
    return lines


def process_jsm_request(
    *,
    site_base_url: str,
    service_desk: JsmServiceDesk,
    request: JsmCustomerRequest,
    request_type: JsmRequestType | None,
    comments: list[JsmComment],
    include_internal_comments: bool = False,
    comment_email_blacklist: frozenset[str] = frozenset(),
    parent_hierarchy_raw_node_id: str | None = None,
) -> Document | None:
    issue_key = request.issue_key
    summary, description, extra_fields = _extract_summary_description_and_fields(
        request.request_field_values
    )
    comment_lines = _format_comment_lines(
        comments,
        include_internal=include_internal_comments,
        comment_email_blacklist=comment_email_blacklist,
    )

    body_parts: list[str] = []
    if description:
        body_parts.append(description)
    if extra_fields:
        body_parts.append("\n".join(f"{label}: {val}" for label, val in extra_fields))
    if comment_lines:
        body_parts.append("\n".join(comment_lines))

    ticket_content = "\n\n".join(body_parts)
    if len(ticket_content.encode("utf-8")) > JIRA_CONNECTOR_MAX_TICKET_SIZE:
        logger.info(
            "Skipping JSM request %s because it exceeds max size (%s bytes).",
            issue_key,
            JIRA_CONNECTOR_MAX_TICKET_SIZE,
        )
        return None

    agent_url = (
        request.links.agent
        if request.links and request.links.agent
        else build_jira_url(site_base_url, issue_key)
    )
    portal_url = request.links.web if request.links and request.links.web else None
    doc_id = build_jira_url(site_base_url, issue_key)

    created_at, updated_at = _request_timestamps(request, comments)

    metadata: dict[str, str | list[str]] = {
        "key": issue_key,
        "service_desk_id": service_desk.id,
        "project": service_desk.project_key,
    }
    if service_desk.project_name:
        metadata["project_name"] = service_desk.project_name
    if request_type is not None:
        metadata["request_type"] = request_type.name
        metadata["request_type_id"] = request_type.id
    elif request.request_type_id:
        metadata["request_type_id"] = request.request_type_id

    if request.current_status:
        if request.current_status.status:
            metadata["status"] = request.current_status.status
        if request.current_status.status_category:
            metadata["status_category"] = request.current_status.status_category

    if portal_url:
        metadata["portal_url"] = portal_url
    if created_at is not None:
        metadata["created"] = created_at.isoformat()
    if updated_at is not None:
        metadata["updated"] = updated_at.isoformat()

    owners: list[BasicExpertInfo] = []
    if reporter_info := _user_to_expert(request.reporter):
        owners.append(reporter_info)
        metadata["reporter"] = reporter_info.get_semantic_name()
        if reporter_email := reporter_info.get_email():
            metadata["reporter_email"] = reporter_email

    display_summary = summary or issue_key
    return Document(
        id=doc_id,
        sections=[TextSection(link=agent_url, text=ticket_content)],
        source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
        semantic_identifier=f"{issue_key}: {display_summary}",
        title=f"{issue_key} {display_summary}",
        doc_updated_at=updated_at,
        doc_created_at=created_at,
        primary_owners=owners or None,
        metadata=metadata,
        parent_hierarchy_raw_node_id=parent_hierarchy_raw_node_id,
    )


class JiraServiceManagementCheckpoint(ConnectorCheckpoint):
    service_desk_ids: list[str] | None = None
    current_service_desk_index: int = 0
    start_offset: int = 0
    next_page_token: str | None = None
    seen_hierarchy_node_ids: list[str] = []


class JiraServiceManagementConnector(
    CheckpointedConnector[JiraServiceManagementCheckpoint],
    LoadConnector,
    PollConnector,
    SlimConnector,
):
    # Slim mode does not fetch per-issue comments, so it lists all live requests
    # in scope rather than filtering by indexing_start. This guarantees pruning
    # never drops tickets that were only updated by a comment inside the window.
    slim_listing_honors_indexing_start = False

    def __init__(
        self,
        jsm_base_url: str,
        service_desk_ids: list[str] | None = None,
        project_keys: list[str] | None = None,
        request_type_names: list[str] | None = None,
        include_internal_comments: bool = False,
        comment_email_blacklist: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
        scoped_token: bool = False,
    ) -> None:
        self.jsm_base_url = jsm_base_url.strip().rstrip("/")
        self.service_desk_ids = [
            s.strip() for s in (service_desk_ids or []) if s.strip()
        ] or None
        self.project_keys = [
            k.strip() for k in (project_keys or []) if k.strip()
        ] or None
        self.request_type_names = [
            n.strip() for n in (request_type_names or []) if n.strip()
        ] or None
        self.include_internal_comments = include_internal_comments
        self.comment_email_blacklist = comment_email_blacklist
        self.batch_size = batch_size
        self.scoped_token = scoped_token
        self._client: JsmClient | None = None
        self._service_desk_cache: dict[str, JsmServiceDesk] = {}
        self._request_types_cache: dict[str, dict[str, JsmRequestType]] = {}

    @property
    def client(self) -> JsmClient:
        if self._client is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        return self._client

    @property
    def _blacklist_set(self) -> frozenset[str]:
        return frozenset(
            email.strip().lower()
            for email in (self.comment_email_blacklist or [])
            if email.strip()
        )

    @property
    def _wanted_request_types_lower(self) -> frozenset[str]:
        return frozenset(name.lower() for name in (self.request_type_names or []))

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        api_token = credentials.get(JSM_API_TOKEN_KEY)
        if not isinstance(api_token, str) or not api_token.strip():
            raise ConnectorMissingCredentialError("Jira Service Management")
        user_email = credentials.get(JSM_USER_EMAIL_KEY)
        self._client = JsmClient(
            base_url=self.jsm_base_url,
            api_token=api_token.strip(),
            user_email=user_email if isinstance(user_email, str) else None,
            scoped_token=self.scoped_token,
        )
        return None

    def _resolve_target_service_desks(self) -> list[JsmServiceDesk]:
        all_desks = self.client.list_service_desks()
        for desk in all_desks:
            self._service_desk_cache[desk.id] = desk

        if not self.service_desk_ids and not self.project_keys:
            return all_desks

        wanted_ids = set(self.service_desk_ids or [])
        wanted_keys = {k.upper() for k in (self.project_keys or [])}
        matched = [
            desk
            for desk in all_desks
            if desk.id in wanted_ids or desk.project_key.upper() in wanted_keys
        ]
        return matched

    def _get_service_desk(self, service_desk_id: str) -> JsmServiceDesk:
        if service_desk_id not in self._service_desk_cache:
            for desk in self.client.list_service_desks():
                self._service_desk_cache[desk.id] = desk
        if service_desk_id not in self._service_desk_cache:
            return JsmServiceDesk(id=service_desk_id, projectKey=service_desk_id)
        return self._service_desk_cache[service_desk_id]

    def _get_request_types(self, service_desk_id: str) -> dict[str, JsmRequestType]:
        if service_desk_id not in self._request_types_cache:
            types = self.client.list_request_types(service_desk_id)
            self._request_types_cache[service_desk_id] = {rt.id: rt for rt in types}
        return self._request_types_cache[service_desk_id]

    def _matches_request_type_filter(self, request_type: JsmRequestType | None) -> bool:
        wanted = self._wanted_request_types_lower
        if not wanted:
            return True
        if request_type is None:
            return False
        return request_type.name.strip().lower() in wanted

    def _yield_service_desk_node(
        self,
        service_desk: JsmServiceDesk,
        seen_node_ids: set[str],
    ) -> Generator[HierarchyNode, None, None]:
        raw_id = _service_desk_node_id(self.jsm_base_url, service_desk.id)
        if raw_id in seen_node_ids:
            return
        seen_node_ids.add(raw_id)
        yield HierarchyNode(
            raw_node_id=raw_id,
            raw_parent_id=None,
            display_name=service_desk.project_name or service_desk.project_key,
            link=f"{self.jsm_base_url}/projects/{service_desk.project_key}",
            node_type=HierarchyNodeType.PROJECT,
        )

    def _yield_request_type_node(
        self,
        service_desk: JsmServiceDesk,
        request_type: JsmRequestType,
        seen_node_ids: set[str],
    ) -> Generator[HierarchyNode, None, None]:
        raw_id = _request_type_node_id(
            self.jsm_base_url, service_desk.id, request_type.id
        )
        if raw_id in seen_node_ids:
            return
        seen_node_ids.add(raw_id)
        yield HierarchyNode(
            raw_node_id=raw_id,
            raw_parent_id=_service_desk_node_id(self.jsm_base_url, service_desk.id),
            display_name=request_type.name,
            link=f"{self.jsm_base_url}/servicedesk/customer/portal/{service_desk.id}/group/0/create/{request_type.id}",
            node_type=HierarchyNodeType.FOLDER,
        )

    @override
    def validate_connector_settings(self) -> None:
        self.client.get_info()
        all_desks = self.client.list_service_desks()
        available_ids = {d.id for d in all_desks}
        available_keys = {d.project_key.upper() for d in all_desks}

        if self.service_desk_ids:
            missing_ids = [
                sd for sd in self.service_desk_ids if sd not in available_ids
            ]
            if missing_ids:
                raise ConnectorValidationError(
                    f"Jira Service Management service desk IDs not found or inaccessible: {', '.join(missing_ids)}."
                )

        if self.project_keys:
            missing_keys = [
                k for k in self.project_keys if k.upper() not in available_keys
            ]
            if missing_keys:
                raise ConnectorValidationError(
                    f"Jira Service Management projects not found or inaccessible: {', '.join(missing_keys)}."
                )

    @override
    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: JiraServiceManagementCheckpoint,
    ) -> CheckpointOutput[JiraServiceManagementCheckpoint]:
        new_checkpoint = copy.deepcopy(checkpoint)
        seen_nodes = set(new_checkpoint.seen_hierarchy_node_ids)

        if new_checkpoint.service_desk_ids is None:
            desks = self._resolve_target_service_desks()
            new_checkpoint.service_desk_ids = [d.id for d in desks]
            new_checkpoint.current_service_desk_index = 0
            new_checkpoint.start_offset = 0
            new_checkpoint.next_page_token = None

        if new_checkpoint.current_service_desk_index >= len(
            new_checkpoint.service_desk_ids
        ):
            new_checkpoint.has_more = False
            new_checkpoint.seen_hierarchy_node_ids = sorted(seen_nodes)
            return new_checkpoint

        sd_id = new_checkpoint.service_desk_ids[
            new_checkpoint.current_service_desk_index
        ]
        service_desk = self._get_service_desk(sd_id)
        request_types = self._get_request_types(sd_id)

        issue_refs, is_last_page, next_start, next_token = (
            self.client.search_project_issues_page(
                service_desk.project_key,
                start=new_checkpoint.start_offset,
                next_page_token=new_checkpoint.next_page_token,
                limit=_JSM_PAGE_SIZE,
            )
        )

        for issue_ref in issue_refs:
            doc_url = build_jira_url(self.jsm_base_url, issue_ref.key)
            try:
                req = self.client.get_request(
                    issue_ref.key, issue_updated=issue_ref.updated
                )
                if req is None:
                    # Non-customer-request issue inside the JSM project (e.g., internal task).
                    continue

                rt = (
                    request_types.get(req.request_type_id)
                    if req.request_type_id
                    else None
                )
                if not self._matches_request_type_filter(rt):
                    continue

                comments = self.client.list_request_comments(
                    req.issue_key,
                    include_internal=self.include_internal_comments,
                )
                _, updated_at = _request_timestamps(req, comments)
                if not _in_time_window(updated_at, start, end):
                    continue

                yield from self._yield_service_desk_node(service_desk, seen_nodes)
                parent_node_id = _service_desk_node_id(
                    self.jsm_base_url, service_desk.id
                )
                if rt is not None:
                    yield from self._yield_request_type_node(
                        service_desk, rt, seen_nodes
                    )
                    parent_node_id = _request_type_node_id(
                        self.jsm_base_url, service_desk.id, rt.id
                    )

                doc = process_jsm_request(
                    site_base_url=self.jsm_base_url,
                    service_desk=service_desk,
                    request=req,
                    request_type=rt,
                    comments=comments,
                    include_internal_comments=self.include_internal_comments,
                    comment_email_blacklist=self._blacklist_set,
                    parent_hierarchy_raw_node_id=parent_node_id,
                )
                if doc is not None:
                    yield doc
            except Exception as e:
                if _fails_the_whole_run(e):
                    raise
                yield ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=doc_url,
                        document_link=doc_url,
                    ),
                    failure_message=f"Failed to process JSM request {issue_ref.key}: {e}",
                    exception=e,
                )

        if is_last_page:
            new_checkpoint.current_service_desk_index += 1
            new_checkpoint.start_offset = 0
            new_checkpoint.next_page_token = None
        else:
            new_checkpoint.start_offset = next_start
            new_checkpoint.next_page_token = next_token

        new_checkpoint.has_more = new_checkpoint.current_service_desk_index < len(
            new_checkpoint.service_desk_ids
        )
        new_checkpoint.seen_hierarchy_node_ids = sorted(seen_nodes)
        return new_checkpoint

    def _run_batched_window(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        checkpoint = self.build_dummy_checkpoint()
        batch: list[Document | HierarchyNode] = []

        while checkpoint.has_more:
            yielded_this_page = False
            gen = self.load_from_checkpoint(start, end, checkpoint)
            try:
                while True:
                    item = next(gen)
                    if isinstance(item, ConnectorFailure):
                        logger.warning(
                            "JSM connector item failure: %s", item.failure_message
                        )
                        continue
                    batch.append(item)
                    if len(batch) >= self.batch_size:
                        yield batch
                        batch = []
                        yielded_this_page = True
            except StopIteration as stop:
                checkpoint = stop.value

            # Cooperatively yield an empty batch after a page with zero emitted
            # items so caller stop/deadline checks regain control promptly.
            if not yielded_this_page and not batch:
                yield []

        if batch:
            yield batch

    @override
    def load_from_state(self) -> GenerateDocumentsOutput:
        yield from self._run_batched_window(0.0, time.time() + _ONE_DAY_SECONDS)

    @override
    def poll_source(
        self, start: SecondsSinceUnixEpoch, end: SecondsSinceUnixEpoch
    ) -> GenerateDocumentsOutput:
        yield from self._run_batched_window(start, end)

    @override
    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,  # noqa: ARG002
    ) -> GenerateSlimDocumentOutput:
        desks = self._resolve_target_service_desks()
        seen_nodes: set[str] = set()
        slim_batch: list[SlimDocument | HierarchyNode] = []

        for service_desk in desks:
            request_types = self._get_request_types(service_desk.id)
            offset = 0
            next_token: str | None = None
            is_last = False
            while not is_last:
                yielded_this_page = False
                issue_refs, is_last, offset, next_token = (
                    self.client.search_project_issues_page(
                        service_desk.project_key,
                        start=offset,
                        next_page_token=next_token,
                        limit=_JSM_PAGE_SIZE,
                    )
                )
                for issue_ref in issue_refs:
                    req = self.client.get_request(
                        issue_ref.key, issue_updated=issue_ref.updated
                    )
                    if req is None:
                        continue

                    rt = (
                        request_types.get(req.request_type_id)
                        if req.request_type_id
                        else None
                    )
                    if not self._matches_request_type_filter(rt):
                        continue

                    created_at, _ = _request_timestamps(req, [])

                    slim_batch.extend(
                        self._yield_service_desk_node(service_desk, seen_nodes)
                    )
                    parent_node_id = _service_desk_node_id(
                        self.jsm_base_url, service_desk.id
                    )
                    if rt is not None:
                        slim_batch.extend(
                            self._yield_request_type_node(service_desk, rt, seen_nodes)
                        )
                        parent_node_id = _request_type_node_id(
                            self.jsm_base_url, service_desk.id, rt.id
                        )

                    slim_batch.append(
                        SlimDocument(
                            id=build_jira_url(self.jsm_base_url, req.issue_key),
                            parent_hierarchy_raw_node_id=parent_node_id,
                            doc_created_at=created_at,
                        )
                    )
                    if len(slim_batch) >= self.batch_size:
                        yield slim_batch
                        slim_batch = []
                        yielded_this_page = True

                # Cooperatively yield an empty batch after bounded page work when
                # no slim docs matched so Celery pruning stop checks run.
                if not yielded_this_page and not slim_batch:
                    yield []

        if slim_batch:
            yield slim_batch

    @override
    def validate_checkpoint_json(
        self, checkpoint_json: str
    ) -> JiraServiceManagementCheckpoint:
        return JiraServiceManagementCheckpoint.model_validate_json(checkpoint_json)

    @override
    def build_dummy_checkpoint(self) -> JiraServiceManagementCheckpoint:
        return JiraServiceManagementCheckpoint(has_more=True)
