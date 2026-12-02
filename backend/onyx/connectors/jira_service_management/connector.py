from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

from typing_extensions import override

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.cross_connector_utils.miscellaneous_utils import (
    rich_text,
    time_str_to_utc,
)
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointOutput,
    CredentialsConnector,
    CredentialsProviderInterface,
    GenerateSlimDocumentOutput,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.jira_service_management.models import (
    JsmComment,
    JsmCustomerRequest,
    JsmDate,
    JsmFieldValue,
    JsmServiceDesk,
    JsmUser,
)
from onyx.connectors.jira_service_management.source_operations import (
    JsmSourceOperations,
)
from onyx.connectors.models import (
    BasicExpertInfo,
    ConnectorCheckpoint,
    ConnectorFailure,
    ConnectorMissingCredentialError,
    Document,
    DocumentFailure,
    HierarchyNode,
    ImageSection,
    SlimDocument,
    TabularSection,
    TextSection,
)
from onyx.db.enums import HierarchyNodeType
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface
from onyx.utils.logger import setup_logger

logger = setup_logger()


class JsmCheckpoint(ConnectorCheckpoint):
    """Per-service-desk checkpoint for JSM indexing."""

    service_desk_ids: list[str] | None = None


def _parse_jsm_date(date_obj: JsmDate | None) -> datetime | None:
    if date_obj is None:
        return None
    if date_obj.epoch_millis is not None:
        return datetime.fromtimestamp(date_obj.epoch_millis / 1000, tz=timezone.utc)
    if date_obj.iso8601:
        return time_str_to_utc(date_obj.iso8601)
    return None


def _user_to_expert(user: JsmUser | None) -> BasicExpertInfo | None:
    if user is None:
        return None
    if not user.display_name and not user.email_address:
        return None
    return BasicExpertInfo(
        display_name=user.display_name,
        email=user.email_address,
    )


def _format_field_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, dict):
        if "type" in value and "content" in value:
            return rich_text(value).strip()
        for key in ("name", "value", "displayName", "label", "text"):
            if isinstance(value.get(key), str):
                return value[key].strip()
        return str(value)
    if isinstance(value, list):
        parts = [_format_field_value(item) for item in value]
        return ", ".join(p for p in parts if p)
    return str(value)


def _extract_field_texts(
    field_values: list[JsmFieldValue],
) -> tuple[str | None, str, list[str]]:
    summary: str | None = None
    description = ""
    extra_lines: list[str] = []

    for field in field_values:
        fid = field.field_id.lower()
        rendered = _format_field_value(field.value)
        if not rendered and field.rendered_value is not None:
            rendered = _format_field_value(field.rendered_value)

        if fid == "summary":
            if rendered:
                summary = rendered
        elif fid == "description":
            if rendered:
                description = rendered
        elif rendered:
            label = field.label or field.field_id
            extra_lines.append(f"{label}: {rendered}")

    return summary, description, extra_lines


def resolve_service_desks(
    ops: JsmSourceOperations,
    project_key: str | None,
    *,
    fast: bool = False,
) -> list[JsmServiceDesk]:
    """Lists accessible service desks and optionally filters by project key."""
    desks = ops.list_service_desks(fast=fast)
    if not project_key:
        return desks
    target = project_key.strip().lower()
    matched = [d for d in desks if d.project_key.lower() == target]
    if not matched:
        raise ConnectorValidationError(
            f"Jira Service Management project '{project_key}' was not found or "
            "the credential cannot access it."
        )
    return matched


class JiraServiceManagementConnector(
    CheckpointedConnector[JsmCheckpoint],
    SlimConnector,
    CredentialsConnector,
):
    """Indexes customer requests and comments from Jira Service Management."""

    def __init__(
        self,
        jsm_base_url: str,
        service_desk_project_key: str | None = None,
        include_internal_comments: bool = False,
        comment_email_blacklist: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
        scoped_token: bool = False,
    ) -> None:
        self.jsm_base_url = jsm_base_url.strip().rstrip("/")
        self.service_desk_project_key = (
            service_desk_project_key.strip()
            if isinstance(service_desk_project_key, str)
            and service_desk_project_key.strip()
            else None
        )
        self.include_internal_comments = include_internal_comments
        self.comment_email_blacklist = {
            e.strip().lower()
            for e in (comment_email_blacklist or [])
            if isinstance(e, str) and e.strip()
        }
        self.batch_size = batch_size
        self.scoped_token = scoped_token
        self._ops: JsmSourceOperations | None = None

    @property
    def ops(self) -> JsmSourceOperations:
        if self._ops is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        return self._ops

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        self.set_credentials_provider(
            OnyxStaticCredentialsProvider(
                None, DocumentSource.JIRA_SERVICE_MANAGEMENT.value, credentials
            )
        )
        return None

    def set_credentials_provider(
        self, credentials_provider: CredentialsProviderInterface
    ) -> None:
        self._ops = JsmSourceOperations(
            credentials_provider=credentials_provider,
            connector_specific_config={
                "jsm_base_url": self.jsm_base_url,
                "scoped_token": self.scoped_token,
            },
        )

    @override
    def validate_connector_settings(self) -> None:
        self.ops.verify_auth(fast=True)
        resolve_service_desks(self.ops, self.service_desk_project_key, fast=True)

    def _request_url(self, request: JsmCustomerRequest) -> str:
        if request.links and request.links.agent:
            return request.links.agent
        if request.links and request.links.web:
            return request.links.web
        return f"{self.jsm_base_url}/browse/{request.issue_key}"

    def _doc_id(self, request: JsmCustomerRequest) -> str:
        return f"{self.jsm_base_url}/browse/{request.issue_key}"

    def _desk_node_id(self, desk: JsmServiceDesk) -> str:
        return f"{self.jsm_base_url}/servicedesk/{desk.id}"

    def _desk_node(self, desk: JsmServiceDesk) -> HierarchyNode:
        link = (
            desk.links.web
            if desk.links and desk.links.web
            else f"{self.jsm_base_url}/projects/{desk.project_key}"
        )
        return HierarchyNode(
            raw_node_id=self._desk_node_id(desk),
            raw_parent_id=None,
            display_name=desk.project_name or desk.project_key,
            link=link,
            node_type=HierarchyNodeType.PROJECT,
        )

    def _should_keep_comment(self, comment: JsmComment) -> bool:
        if not self.include_internal_comments and not comment.public:
            return False
        if (
            comment.author
            and comment.author.email_address
            and comment.author.email_address.lower() in self.comment_email_blacklist
        ):
            return False
        return True

    def _to_document(
        self, request: JsmCustomerRequest, desk: JsmServiceDesk
    ) -> Document:
        link = self._request_url(request)
        summary, description, extra_lines = _extract_field_texts(
            request.request_field_values
        )
        title = summary or request.issue_key
        body_parts = [p for p in [description, *extra_lines] if p]
        main_text = "\n".join(body_parts) if body_parts else title

        sections: list[TextSection | ImageSection | TabularSection] = [
            TextSection(link=link, text=main_text)
        ]

        comment_dates: list[datetime] = []
        comments = self.ops.list_request_comments(
            issue_id_or_key=request.issue_key,
            include_internal=self.include_internal_comments,
        )
        for comment in comments:
            if not self._should_keep_comment(comment):
                continue
            comment_dt = _parse_jsm_date(comment.created)
            if comment_dt is not None:
                comment_dates.append(comment_dt)
            comment_text = rich_text(comment.body).strip()
            if comment_text:
                author_name = (
                    comment.author.display_name
                    if comment.author and comment.author.display_name
                    else None
                )
                prefix = f"[{author_name}] " if author_name else ""
                sections.append(
                    TextSection(
                        link=f"{link}?focusedCommentId={comment.id}",
                        text=f"{prefix}{comment_text}",
                    )
                )

        metadata: dict[str, str | list[str]] = {
            "project_key": desk.project_key,
            "service_desk_id": desk.id,
        }
        if desk.project_name:
            metadata["project_name"] = desk.project_name
        if request.request_type and request.request_type.name:
            metadata["request_type"] = request.request_type.name
        if request.current_status and request.current_status.status:
            metadata["status"] = request.current_status.status
        if request.current_status and request.current_status.status_category:
            metadata["status_category"] = request.current_status.status_category

        owners: list[BasicExpertInfo] = []
        if (reporter := _user_to_expert(request.reporter)) is not None:
            owners.append(reporter)

        secondary_owners: list[BasicExpertInfo] = [
            expert
            for participant in request.participants
            if (expert := _user_to_expert(participant)) is not None
        ]

        created_dt = _parse_jsm_date(request.created_date)
        status_dt = (
            _parse_jsm_date(request.current_status.status_date)
            if request.current_status
            else None
        )
        activity_dates = [
            dt for dt in (created_dt, status_dt, *comment_dates) if dt is not None
        ]
        updated_dt = max(activity_dates) if activity_dates else None

        return Document(
            id=self._doc_id(request),
            sections=sections,
            source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
            semantic_identifier=f"{request.issue_key}: {title}",
            title=title,
            doc_created_at=created_dt,
            doc_updated_at=updated_dt,
            primary_owners=owners or None,
            secondary_owners=secondary_owners or None,
            metadata=metadata,
            parent_hierarchy_raw_node_id=self._desk_node_id(desk),
        )

    def _desk_documents(
        self,
        desk: JsmServiceDesk,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
    ) -> Iterator[Document | ConnectorFailure]:
        start_dt = datetime.fromtimestamp(start, tz=timezone.utc) if start > 0 else None
        end_dt = datetime.fromtimestamp(end, tz=timezone.utc)

        for page in self.ops.iterate_requests(
            service_desk_id=desk.id,
            page_size=min(self.batch_size, 50) if self.batch_size > 0 else 50,
        ):
            for request in page:
                try:
                    doc = self._to_document(request, desk)
                except Exception as e:
                    logger.warning(
                        "Failed to process JSM request %s: %s", request.issue_key, e
                    )
                    yield ConnectorFailure(
                        failed_document=DocumentFailure(
                            document_id=self._doc_id(request),
                            document_link=self._request_url(request),
                        ),
                        failure_message=str(e),
                        exception=e,
                    )
                    continue

                if doc.doc_updated_at is not None:
                    if start_dt is not None and doc.doc_updated_at < start_dt:
                        continue
                    if doc.doc_updated_at > end_dt:
                        continue
                yield doc

    @override
    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: JsmCheckpoint,
    ) -> CheckpointOutput[JsmCheckpoint]:
        checkpoint = checkpoint.model_copy(deep=True)
        desks = resolve_service_desks(self.ops, self.service_desk_project_key)
        desks_by_id = {d.id: d for d in desks}

        if checkpoint.service_desk_ids is None:
            checkpoint.service_desk_ids = [d.id for d in desks]

        desk: JsmServiceDesk | None = None
        while checkpoint.service_desk_ids and desk is None:
            desk = desks_by_id.get(checkpoint.service_desk_ids.pop(0))

        if desk is not None:
            yield self._desk_node(desk)
            yield from self._desk_documents(desk, start, end)

        checkpoint.has_more = bool(checkpoint.service_desk_ids)
        return checkpoint

    @override
    def build_dummy_checkpoint(self) -> JsmCheckpoint:
        return JsmCheckpoint(has_more=True)

    @override
    def validate_checkpoint_json(self, checkpoint_json: str) -> JsmCheckpoint:
        return JsmCheckpoint.model_validate_json(checkpoint_json)

    @override
    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        desks = resolve_service_desks(self.ops, self.service_desk_project_key)
        for desk in desks:
            for page in self.ops.iterate_requests(service_desk_id=desk.id):
                if callback is not None and callback.should_stop():
                    raise RuntimeError("JSM slim retrieval: stop signal detected")
                yield [
                    SlimDocument(
                        id=self._doc_id(req),
                        parent_hierarchy_raw_node_id=self._desk_node_id(desk),
                        doc_created_at=_parse_jsm_date(req.created_date),
                    )
                    for req in page
                ]
                if callback is not None:
                    callback.progress("jsm_slim_docs", len(page))
