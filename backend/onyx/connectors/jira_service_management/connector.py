"""Jira Service Management connector.

Indexes customer requests (tickets), portal fields, public/internal comments,
and SLA status from a specified Jira Service Management service desk project.
"""

from collections.abc import Iterator
from datetime import datetime
from typing import Any

from typing_extensions import override

from onyx.configs.app_configs import (
    INDEX_BATCH_SIZE,
    JIRA_CONNECTOR_MAX_TICKET_SIZE,
    JIRA_SLIM_PAGE_SIZE,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    TimedOutValidationError,
    UnexpectedValidationError,
    UnreachableValidationError,
)
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointOutput,
    GenerateSlimDocumentOutput,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.jira.utils import build_jira_url, rich_text
from onyx.connectors.jira_service_management.models import (
    JsmCheckpoint,
    JsmComment,
    JsmCustomerRequest,
    JsmProjectIssue,
    JsmProjectIssuePage,
    JsmRequestFieldValue,
    JsmServiceDesk,
    JsmSlaCycle,
    JsmSlaMetric,
)
from onyx.connectors.jira_service_management.source_operations import (
    JiraServiceManagementSourceOperations,
    JsmApiError,
    JsmConnectionError,
    JsmTimeoutError,
    is_cloud_gateway,
)
from onyx.connectors.models import (
    BasicExpertInfo,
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
_JSM_DOC_ID_PREFIX = "jsm:"
_MAX_OFFSET_SHIFT_RECOVERIES = 5
_RUN_FAILING_STATUS_CODES = frozenset({401, 403, 429})


def _issue_sort_key(
    created: datetime | None, issue_id: str | None
) -> tuple[float, int, str] | None:
    if created is None or issue_id is None:
        return None
    numeric_id = int(issue_id) if issue_id.isdigit() else -1
    return (created.timestamp(), numeric_id, issue_id)


def _issue_is_at_or_before_cursor(
    issue: JsmProjectIssue,
    *,
    cursor_key: str | None,
    cursor_id: str | None,
    cursor_created: datetime | None,
) -> bool:
    if cursor_key is not None and issue.key == cursor_key:
        return True
    issue_key = _issue_sort_key(issue.created, issue.id)
    cursor_sort = _issue_sort_key(cursor_created, cursor_id)
    if issue_key is not None and cursor_sort is not None:
        return issue_key <= cursor_sort
    return False


def build_jsm_document_id(jira_base_url: str, issue_key: str) -> str:
    """Source-specific document ID that never collides with the Jira connector."""
    return f"{_JSM_DOC_ID_PREFIX}{build_jira_url(jira_base_url, issue_key)}"


def _escape_jql_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_jsm_jql(
    *,
    project_key: str,
    start: SecondsSinceUnixEpoch | None = None,
    end: SecondsSinceUnixEpoch | None = None,
) -> str:
    """Project-scoped JQL ordered by immutable ``(created, id)`` for stable
    pagination and filtered by Jira's authoritative ``updated`` timestamp."""
    clauses: list[str] = [f'project = "{_escape_jql_string(project_key)}"']
    if start is not None and start > 0:
        clauses.append(f"updated >= {int(start * 1000)}")
    if end is not None:
        clauses.append(f"updated <= {int(end * 1000)}")
    return f"{' AND '.join(clauses)} ORDER BY created ASC, id ASC"


def _fails_whole_run(error: Exception) -> bool:
    if isinstance(
        error, (CredentialExpiredError, InsufficientPermissionsError, SSRFException)
    ):
        return True
    return (
        isinstance(error, JsmApiError)
        and error.status_code in _RUN_FAILING_STATUS_CODES
    )


def _format_field_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        if value.get("type") == "doc" and "content" in value:
            return rich_text(value).strip()
        for key in ("value", "name", "displayName", "label"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return ""
    if isinstance(value, list):
        parts = [part for item in value if (part := _format_field_value(item))]
        return ", ".join(parts)
    return str(value).strip()


def _extract_summary_description_and_fields(
    field_values: list[JsmRequestFieldValue],
) -> tuple[str | None, str, list[str]]:
    summary: str | None = None
    description = ""
    extra_lines: list[str] = []

    for item in field_values:
        field_id = item.field_id.lower()
        formatted = _format_field_value(item.value)
        if not formatted:
            continue
        if field_id == "summary":
            summary = formatted
        elif field_id == "description":
            description = formatted
        else:
            label = item.label.strip() or item.field_id
            extra_lines.append(f"{label}: {formatted}")

    return summary, description, extra_lines


def _format_sla_cycle(cycle: JsmSlaCycle, *, ongoing: bool) -> str:
    state = "breached" if cycle.breached else "within goal"
    phase = "ongoing" if ongoing else "completed"
    details: list[str] = [phase, state]
    if ongoing and cycle.paused:
        details.append("paused")
    if cycle.remaining_time_friendly and ongoing:
        details.append(f"remaining {cycle.remaining_time_friendly}")
    if cycle.elapsed_time_friendly:
        details.append(f"elapsed {cycle.elapsed_time_friendly}")
    if cycle.goal_duration_friendly:
        details.append(f"goal {cycle.goal_duration_friendly}")
    return ", ".join(details)


def _format_sla_lines(slas: list[JsmSlaMetric]) -> tuple[list[str], bool]:
    lines: list[str] = []
    any_breached = False
    for metric in slas:
        if metric.ongoing_cycle is not None:
            any_breached = any_breached or metric.ongoing_cycle.breached
            desc = _format_sla_cycle(metric.ongoing_cycle, ongoing=True)
            lines.append(f"SLA - {metric.name}: {desc}")
        elif metric.completed_cycles:
            latest = metric.completed_cycles[-1]
            any_breached = any_breached or latest.breached
            desc = _format_sla_cycle(latest, ongoing=False)
            lines.append(f"SLA - {metric.name}: {desc}")
    return lines, any_breached


def _format_comment_lines(
    comments: list[JsmComment],
    comment_email_blacklist: frozenset[str],
) -> list[str]:
    lines: list[str] = []
    for comment in comments:
        author_email = (
            comment.author.email_address.strip().lower()
            if comment.author and comment.author.email_address
            else None
        )
        if author_email and author_email in comment_email_blacklist:
            continue
        body = rich_text(comment.body).strip()
        if not body:
            continue
        visibility = "Public Comment" if comment.public else "Internal Comment"
        author_name = (
            comment.author.display_name or comment.author.name
            if comment.author
            else None
        )
        prefix = f"{visibility} ({author_name})" if author_name else visibility
        lines.append(f"{prefix}: {body}")
    return lines


def _compute_updated_at(
    request: JsmCustomerRequest,
    comments: list[JsmComment],
    *,
    issue_updated_at: datetime | None = None,
) -> datetime | None:
    timestamps: list[datetime] = []
    if issue_updated_at is not None:
        timestamps.append(issue_updated_at)
    if request.created_date and (created := request.created_date.to_utc()):
        timestamps.append(created)
    if (
        request.current_status
        and request.current_status.status_date
        and (status_dt := request.current_status.status_date.to_utc())
    ):
        timestamps.append(status_dt)
    timestamps.extend(
        comment_dt
        for comment in comments
        if comment.created and (comment_dt := comment.created.to_utc())
    )
    return max(timestamps) if timestamps else None


def build_jsm_document(
    *,
    jira_base_url: str,
    project_key: str,
    project_name: str,
    request: JsmCustomerRequest,
    comments: list[JsmComment],
    slas: list[JsmSlaMetric],
    issue_updated_at: datetime | None = None,
    issue_created_at: datetime | None = None,
    comment_email_blacklist: frozenset[str] = frozenset(),
) -> Document | None:
    summary, description, extra_fields = _extract_summary_description_and_fields(
        request.request_field_values
    )
    sla_lines, sla_breached = _format_sla_lines(slas)
    comment_lines = _format_comment_lines(comments, comment_email_blacklist)

    content_parts: list[str] = []
    if description:
        content_parts.append(description)
    if extra_fields:
        content_parts.append("\n".join(extra_fields))
    if sla_lines:
        content_parts.append("\n".join(sla_lines))
    if comment_lines:
        content_parts.append("\n".join(comment_lines))

    ticket_content = (
        "\n\n".join(content_parts) if content_parts else (summary or request.issue_key)
    )

    if len(ticket_content.encode("utf-8")) > JIRA_CONNECTOR_MAX_TICKET_SIZE:
        logger.info(
            "Skipping JSM ticket %s because it exceeds the maximum size of %s bytes.",
            request.issue_key,
            JIRA_CONNECTOR_MAX_TICKET_SIZE,
        )
        return None

    issue_url = build_jira_url(jira_base_url, request.issue_key)
    doc_id = build_jsm_document_id(jira_base_url, request.issue_key)
    link = request.links.web or request.links.agent or issue_url

    metadata: dict[str, str | list[str]] = {
        "key": request.issue_key,
        "project": project_key,
        "project_name": project_name,
        "service_desk_id": request.service_desk_id,
    }
    if request.request_type:
        metadata["request_type"] = request.request_type.name
    if request.current_status:
        metadata["status"] = request.current_status.status
        if request.current_status.status_category:
            metadata["status_category"] = request.current_status.status_category
    if request.links.web:
        metadata["portal_url"] = request.links.web
    if slas:
        metadata["sla_breached"] = "true" if sla_breached else "false"

    owners: set[BasicExpertInfo] = set()
    if request.reporter and (reporter_info := request.reporter.to_expert_info()):
        owners.add(reporter_info)
        metadata["reporter"] = reporter_info.get_semantic_name()
        if reporter_email := reporter_info.get_email():
            metadata["reporter_email"] = reporter_email

    participant_names: list[str] = []
    for participant in request.participants:
        if expert := participant.to_expert_info():
            owners.add(expert)
            participant_names.append(expert.get_semantic_name())
    if participant_names:
        metadata["participants"] = participant_names

    created_at = (
        request.created_date.to_utc() if request.created_date else None
    ) or issue_created_at
    updated_at = _compute_updated_at(
        request,
        comments,
        issue_updated_at=issue_updated_at,
    )
    if created_at is not None:
        metadata["created"] = created_at.isoformat()
    if updated_at is not None:
        metadata["updated"] = updated_at.isoformat()

    semantic_identifier = (
        f"{request.issue_key}: {summary}" if summary else request.issue_key
    )
    title = f"{request.issue_key} {summary}" if summary else request.issue_key

    return Document(
        id=doc_id,
        sections=[TextSection(link=link, text=ticket_content)],
        source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
        semantic_identifier=semantic_identifier,
        title=title,
        doc_created_at=created_at,
        doc_updated_at=updated_at,
        primary_owners=list(owners) or None,
        metadata=metadata,
        parent_hierarchy_raw_node_id=project_key,
    )


class JiraServiceManagementConnector(
    CheckpointedConnector[JsmCheckpoint],
    SlimConnector,
):
    slim_listing_honors_indexing_start = True

    def __init__(
        self,
        jira_base_url: str,
        project_key: str,
        include_internal_comments: bool = False,
        include_sla: bool = True,
        comment_email_blacklist: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
        scoped_token: bool = False,
    ) -> None:
        self.jira_base = jira_base_url.rstrip("/")
        self.project_key = project_key.strip()
        self.include_internal_comments = include_internal_comments
        self.include_sla = include_sla
        self._comment_email_blacklist = comment_email_blacklist or []
        self.batch_size = batch_size
        self.scoped_token = scoped_token
        self._source_operations: JiraServiceManagementSourceOperations | None = None

    @property
    def comment_email_blacklist(self) -> frozenset[str]:
        return frozenset(
            email.strip().lower()
            for email in self._comment_email_blacklist
            if email.strip()
        )

    @property
    def source_operations(self) -> JiraServiceManagementSourceOperations:
        if self._source_operations is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        return self._source_operations

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        self._source_operations = JiraServiceManagementSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, credentials
            ),
            connector_specific_config={
                "jira_base_url": self.jira_base,
                "scoped_token": self.scoped_token,
            },
        )
        return None

    def _service_desk_hierarchy_node(self, desk: JsmServiceDesk) -> HierarchyNode:
        return HierarchyNode(
            raw_node_id=desk.project_key,
            raw_parent_id=None,
            display_name=desk.project_name or desk.project_key,
            link=desk.portal_url or f"{self.jira_base}/projects/{desk.project_key}",
            node_type=HierarchyNodeType.PROJECT,
        )

    def _fetch_all_comments(self, issue_key: str) -> list[JsmComment]:
        comments: list[JsmComment] = []
        start = 0
        while True:
            page = self.source_operations.list_request_comments(
                issue_key=issue_key,
                include_internal=self.include_internal_comments,
                start=start,
                limit=_JSM_PAGE_SIZE,
            )
            comments.extend(page.values)
            if page.is_last_page or not page.values:
                break
            start += len(page.values)
        return comments

    def _fetch_all_slas(self, issue_key: str) -> list[JsmSlaMetric]:
        if not self.include_sla:
            return []
        slas: list[JsmSlaMetric] = []
        start = 0
        while True:
            page = self.source_operations.list_request_slas(
                issue_key=issue_key,
                start=start,
                limit=_JSM_PAGE_SIZE,
            )
            slas.extend(page.values)
            if page.is_last_page or not page.values:
                break
            start += len(page.values)
        return slas

    def _server_has_more_pages(
        self,
        page: JsmProjectIssuePage,
        *,
        offset: int,
        page_size: int,
    ) -> bool:
        if not page.issues:
            return False
        if page.total is not None:
            return offset + len(page.issues) < page.total
        return len(page.issues) >= page_size

    def _fetch_checkpoint_issue_page(
        self,
        *,
        jql: str,
        checkpoint: JsmCheckpoint,
        page_size: int,
    ) -> tuple[list[JsmProjectIssue], bool]:
        if is_cloud_gateway(self.source_operations):
            page = self.source_operations.search_project_issues(
                jql=jql,
                next_page_token=checkpoint.next_page_token,
                max_results=page_size,
            )
            next_token = page.next_page_token
            if next_token is not None and next_token == checkpoint.next_page_token:
                raise RuntimeError(
                    "Jira Service Management search returned a repeated nextPageToken."
                )
            checkpoint.next_page_token = next_token
            has_more = bool(next_token) and page.is_last is not True
            return page.issues, has_more

        offset = checkpoint.start_at
        anchor_key = checkpoint.last_seen_issue_key
        anchor_id = checkpoint.last_seen_issue_id
        anchor_created = checkpoint.last_seen_issue_created
        shift_recoveries = 0

        while True:
            page = self.source_operations.search_project_issues(
                jql=jql,
                start_at=offset,
                max_results=page_size,
            )
            issues = page.issues
            if anchor_key is not None and offset > 0:
                if issues and _issue_is_at_or_before_cursor(
                    issues[0],
                    cursor_key=anchor_key,
                    cursor_id=anchor_id,
                    cursor_created=anchor_created,
                ):
                    issues_to_process = [
                        item
                        for item in issues
                        if not _issue_is_at_or_before_cursor(
                            item,
                            cursor_key=anchor_key,
                            cursor_id=anchor_id,
                            cursor_created=anchor_created,
                        )
                    ]
                else:
                    shift_recoveries += 1
                    if shift_recoveries > _MAX_OFFSET_SHIFT_RECOVERIES:
                        raise RuntimeError(
                            "Jira Service Management offset listing shifted repeatedly "
                            "during checkpointed crawl."
                        )
                    rewind = page_size * (1 << (shift_recoveries - 1))
                    offset = max(0, offset - rewind)
                    if offset == 0:
                        anchor_key = None
                        anchor_id = None
                        anchor_created = None
                    continue
            else:
                issues_to_process = issues

            has_more = self._server_has_more_pages(
                page, offset=offset, page_size=page_size
            )
            if has_more and len(page.issues) >= 2:
                last_issue = page.issues[-1]
                checkpoint.start_at = offset + len(page.issues) - 1
                checkpoint.last_seen_issue_key = last_issue.key
                checkpoint.last_seen_issue_id = last_issue.id
                checkpoint.last_seen_issue_created = last_issue.created
            else:
                checkpoint.start_at = offset + len(page.issues)
                checkpoint.last_seen_issue_key = None
                checkpoint.last_seen_issue_id = None
                checkpoint.last_seen_issue_created = None
            return issues_to_process, has_more

    @override
    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: JsmCheckpoint,
    ) -> CheckpointOutput[JsmCheckpoint]:
        next_checkpoint = checkpoint.model_copy(deep=True)
        if (
            next_checkpoint.service_desk_id is None
            or next_checkpoint.service_desk_project_key is None
        ):
            desk = self.source_operations.get_service_desk(
                project_key_or_id=self.project_key
            )
            next_checkpoint.service_desk_id = desk.id
            next_checkpoint.service_desk_name = desk.project_name
            next_checkpoint.service_desk_project_key = desk.project_key
            if not next_checkpoint.yielded_hierarchy_node:
                yield self._service_desk_hierarchy_node(desk)
                next_checkpoint.yielded_hierarchy_node = True

        project_key = next_checkpoint.service_desk_project_key
        project_name = next_checkpoint.service_desk_name or project_key
        jql = build_jsm_jql(project_key=project_key, start=start, end=end)

        issues_to_process, has_more = self._fetch_checkpoint_issue_page(
            jql=jql,
            checkpoint=next_checkpoint,
            page_size=_JSM_PAGE_SIZE,
        )

        blacklist = self.comment_email_blacklist

        for issue in issues_to_process:
            try:
                request = self.source_operations.get_request(issue_key=issue.key)
            except JsmApiError as e:
                if e.status_code == 404:
                    logger.debug(
                        "Skipping issue %s: not a JSM customer request or deleted (HTTP 404).",
                        issue.key,
                    )
                    continue
                if _fails_whole_run(e):
                    raise
                logger.exception("Failed to fetch JSM ticket %s: %s", issue.key, e)
                yield ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=build_jsm_document_id(self.jira_base, issue.key),
                        document_link=build_jira_url(self.jira_base, issue.key),
                    ),
                    failure_message=f"Failed to fetch JSM ticket {issue.key}: {e}",
                    exception=e,
                )
                continue
            except Exception as e:
                if _fails_whole_run(e):
                    raise
                logger.exception("Failed to fetch JSM ticket %s: %s", issue.key, e)
                yield ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=build_jsm_document_id(self.jira_base, issue.key),
                        document_link=build_jira_url(self.jira_base, issue.key),
                    ),
                    failure_message=f"Failed to fetch JSM ticket {issue.key}: {e}",
                    exception=e,
                )
                continue

            try:
                comments = self._fetch_all_comments(request.issue_key)
                slas = self._fetch_all_slas(request.issue_key)
                doc = build_jsm_document(
                    jira_base_url=self.jira_base,
                    project_key=project_key,
                    project_name=project_name,
                    request=request,
                    comments=comments,
                    slas=slas,
                    issue_updated_at=issue.updated,
                    issue_created_at=issue.created,
                    comment_email_blacklist=blacklist,
                )
            except Exception as e:
                if _fails_whole_run(e):
                    raise
                logger.exception(
                    "Failed to process JSM ticket %s: %s", request.issue_key, e
                )
                yield ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=build_jsm_document_id(
                            self.jira_base, request.issue_key
                        ),
                        document_link=build_jira_url(self.jira_base, request.issue_key),
                    ),
                    failure_message=f"Failed to process JSM ticket {request.issue_key}: {e}",
                    exception=e,
                )
                continue

            if doc is not None:
                yield doc

        next_checkpoint.has_more = has_more
        return next_checkpoint

    def _iter_cloud_project_issues(
        self,
        *,
        jql: str,
        callback: IndexingHeartbeatInterface | None,
    ) -> Iterator[JsmProjectIssue]:
        next_page_token: str | None = None
        seen_tokens: set[str] = set()
        seen_keys: set[str] = set()
        while True:
            if callback is not None and callback.should_stop():
                raise RuntimeError("JSM slim retrieval: stop signal detected")
            page = self.source_operations.search_project_issues(
                jql=jql,
                next_page_token=next_page_token,
                max_results=_JSM_PAGE_SIZE,
            )
            if callback is not None:
                callback.progress("jsm_slim_docs", len(page.issues))
            for issue in page.issues:
                if issue.key in seen_keys:
                    continue
                seen_keys.add(issue.key)
                yield issue
            if page.is_last is True or not page.next_page_token:
                return
            if page.next_page_token in seen_tokens:
                raise RuntimeError(
                    "JSM slim retrieval: repeated nextPageToken detected; "
                    "refusing to report an incomplete listing."
                )
            seen_tokens.add(page.next_page_token)
            next_page_token = page.next_page_token

    def _iter_server_project_issues(
        self,
        *,
        jql: str,
        callback: IndexingHeartbeatInterface | None,
    ) -> Iterator[JsmProjectIssue]:
        offset = 0
        anchor_key: str | None = None
        shift_recoveries = 0
        seen_keys: set[str] = set()
        while True:
            if callback is not None and callback.should_stop():
                raise RuntimeError("JSM slim retrieval: stop signal detected")
            page = self.source_operations.search_project_issues(
                jql=jql,
                start_at=offset,
                max_results=_JSM_PAGE_SIZE,
            )
            if callback is not None:
                callback.progress("jsm_slim_docs", len(page.issues))

            if anchor_key is not None and offset > 0:
                if not page.issues or page.issues[0].key not in seen_keys:
                    shift_recoveries += 1
                    if shift_recoveries > _MAX_OFFSET_SHIFT_RECOVERIES:
                        raise RuntimeError(
                            "JSM slim retrieval: listing shifted repeatedly during "
                            "offset pagination; refusing to report an incomplete listing."
                        )
                    rewind = _JSM_PAGE_SIZE * (1 << (shift_recoveries - 1))
                    offset = max(0, offset - rewind)
                    if offset == 0:
                        anchor_key = None
                    continue

            for issue in page.issues:
                if issue.key in seen_keys:
                    continue
                seen_keys.add(issue.key)
                yield issue

            if not self._server_has_more_pages(
                page, offset=offset, page_size=_JSM_PAGE_SIZE
            ):
                return

            if len(page.issues) >= 2:
                anchor_key = page.issues[-1].key
                offset = offset + len(page.issues) - 1
            else:
                anchor_key = None
                offset += len(page.issues)

    @override
    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        desk = self.source_operations.get_service_desk(
            project_key_or_id=self.project_key
        )
        yield [self._service_desk_hierarchy_node(desk)]

        jql = build_jsm_jql(project_key=desk.project_key, start=start, end=end)
        issues_iter = (
            self._iter_cloud_project_issues(jql=jql, callback=callback)
            if is_cloud_gateway(self.source_operations)
            else self._iter_server_project_issues(jql=jql, callback=callback)
        )

        slim_batch: list[SlimDocument | HierarchyNode] = []
        for issue in issues_iter:
            slim_batch.append(
                SlimDocument(
                    id=build_jsm_document_id(self.jira_base, issue.key),
                    parent_hierarchy_raw_node_id=desk.project_key,
                    doc_created_at=issue.created,
                )
            )
            if len(slim_batch) >= JIRA_SLIM_PAGE_SIZE:
                yield slim_batch
                slim_batch = []

        if slim_batch:
            yield slim_batch

    @override
    def validate_connector_settings(self) -> None:
        if self._source_operations is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        try:
            self.source_operations.get_service_desk(
                project_key_or_id=self.project_key,
                fast=True,
            )
        except JsmApiError as e:
            self._raise_validation_error(e)
        except Exception as e:
            raise UnexpectedValidationError(
                f"Unexpected Jira Service Management validation error: {e}"
            ) from e

    def _raise_validation_error(self, error: JsmApiError) -> None:
        if isinstance(error, JsmTimeoutError):
            raise TimedOutValidationError(
                f"Jira Service Management timed out during validation: {error}"
            ) from error
        if isinstance(error, JsmConnectionError):
            raise UnreachableValidationError(
                f"Cannot reach Jira Service Management: {error}"
            ) from error
        status = error.status_code
        if status is not None and 200 <= status < 300:
            raise UnreachableValidationError(
                f"Jira Service Management returned a non-API response (HTTP {status}): {error}"
            ) from error
        if status == 401:
            raise CredentialExpiredError(
                "Jira Service Management credential appears to be expired or invalid (HTTP 401)."
            ) from error
        if status == 403:
            raise InsufficientPermissionsError(
                "Your Jira Service Management token lacks permissions for this project (HTTP 403)."
            ) from error
        if status == 404:
            raise ConnectorValidationError(
                f"Jira Service Management project '{self.project_key}' was not found (HTTP 404)."
            ) from error
        if status == 429:
            raise ConnectorValidationError(
                "Validation failed due to Jira Service Management rate limits (HTTP 429)."
            ) from error
        raise UnexpectedValidationError(
            f"Unexpected Jira Service Management error during validation (HTTP {status}): {error}"
        ) from error

    @override
    def validate_checkpoint_json(self, checkpoint_json: str) -> JsmCheckpoint:
        return JsmCheckpoint.model_validate_json(checkpoint_json)

    @override
    def build_dummy_checkpoint(self) -> JsmCheckpoint:
        return JsmCheckpoint(has_more=True)
