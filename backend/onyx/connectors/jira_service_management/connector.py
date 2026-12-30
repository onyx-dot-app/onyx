"""Jira Service Management connector.

Indexes customer requests (tickets), portal fields, public/internal comments,
and SLA status from a specified Jira Service Management service desk project.
"""

from datetime import datetime, timezone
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
    UnexpectedValidationError,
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
    JsmRequestFieldValue,
    JsmServiceDesk,
    JsmSlaCycle,
    JsmSlaMetric,
)
from onyx.connectors.jira_service_management.source_operations import (
    JiraServiceManagementSourceOperations,
    JsmApiError,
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
_RUN_FAILING_STATUS_CODES = frozenset({401, 403, 429})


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
) -> datetime | None:
    timestamps: list[datetime] = []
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

    doc_id = build_jira_url(jira_base_url, request.issue_key)
    link = request.links.web or request.links.agent or doc_id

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

    created_at = request.created_date.to_utc() if request.created_date else None
    updated_at = _compute_updated_at(request, comments)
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

        service_desk_id = next_checkpoint.service_desk_id
        project_key = next_checkpoint.service_desk_project_key
        project_name = next_checkpoint.service_desk_name or project_key

        page = self.source_operations.list_requests(
            service_desk_id=service_desk_id,
            start=next_checkpoint.start_at,
            limit=_JSM_PAGE_SIZE,
        )

        start_dt = datetime.fromtimestamp(start, tz=timezone.utc) if start > 0 else None
        end_dt = datetime.fromtimestamp(end, tz=timezone.utc)
        blacklist = self.comment_email_blacklist

        for request in page.values:
            try:
                comments = self._fetch_all_comments(request.issue_key)
                updated_at = _compute_updated_at(request, comments)
                if updated_at is not None:
                    if start_dt is not None and updated_at < start_dt:
                        continue
                    if updated_at > end_dt:
                        continue
                slas = self._fetch_all_slas(request.issue_key)
                doc = build_jsm_document(
                    jira_base_url=self.jira_base,
                    project_key=project_key,
                    project_name=project_name,
                    request=request,
                    comments=comments,
                    slas=slas,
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
                        document_id=build_jira_url(self.jira_base, request.issue_key)
                    ),
                    failure_message=f"Failed to process JSM ticket {request.issue_key}: {e}",
                    exception=e,
                )
                continue

            if doc is not None:
                yield doc

        next_checkpoint.start_at += len(page.values)
        next_checkpoint.has_more = not page.is_last_page and bool(page.values)
        return next_checkpoint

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

        start_dt = (
            datetime.fromtimestamp(start, tz=timezone.utc)
            if start is not None and start > 0
            else None
        )
        end_dt = (
            datetime.fromtimestamp(end, tz=timezone.utc) if end is not None else None
        )

        offset = 0
        slim_batch: list[SlimDocument | HierarchyNode] = []
        while True:
            if callback is not None and callback.should_stop():
                raise RuntimeError("JSM slim retrieval: stop signal detected")
            page = self.source_operations.list_requests(
                service_desk_id=desk.id,
                start=offset,
                limit=_JSM_PAGE_SIZE,
            )
            if callback is not None:
                callback.progress("jsm_slim_docs", len(page.values))
            for request in page.values:
                created_at = (
                    request.created_date.to_utc() if request.created_date else None
                )
                status_dt = (
                    request.current_status.status_date.to_utc()
                    if request.current_status and request.current_status.status_date
                    else None
                )
                ref_dt = status_dt or created_at
                if ref_dt is not None:
                    if start_dt is not None and ref_dt < start_dt:
                        continue
                    if end_dt is not None and ref_dt > end_dt:
                        continue
                slim_batch.append(
                    SlimDocument(
                        id=build_jira_url(self.jira_base, request.issue_key),
                        parent_hierarchy_raw_node_id=desk.project_key,
                        doc_created_at=created_at,
                    )
                )
                if len(slim_batch) >= JIRA_SLIM_PAGE_SIZE:
                    yield slim_batch
                    slim_batch = []

            if page.is_last_page or not page.values:
                break
            offset += len(page.values)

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
        status = error.status_code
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
