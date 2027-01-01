from datetime import datetime
from typing import Any

from onyx.configs.constants import DocumentSource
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
    JsmRequest,
    JsmServiceDesk,
)
from onyx.connectors.jira_service_management.source_operations import (
    PAGE_SIZE,
    JiraServiceManagementSourceOperations,
)
from onyx.connectors.jira_service_management.utils import (
    comment_text,
    expert_from_user,
    request_description,
    request_summary,
    utc_from_jira_updated,
    utc_from_jsm_date,
)
from onyx.connectors.models import (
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

logger = setup_logger()


class JiraServiceManagementCheckpoint(ConnectorCheckpoint):
    service_desk_id: str | None = None
    start: int = 0
    yielded_project_node: bool = False


class JiraServiceManagementConnector(
    CheckpointedConnector[JiraServiceManagementCheckpoint],
    SlimConnector,
    CredentialsConnector,
):
    def __init__(
        self,
        jira_base_url: str,
        project_key: str,
        scoped_token: bool = False,
        comment_email_blacklist: list[str] | None = None,
    ) -> None:
        self.jira_base_url = jira_base_url.rstrip("/")
        self.scoped_token = scoped_token
        self.project_key = project_key.strip()
        self._comment_email_blacklist = {
            email.lower() for email in (comment_email_blacklist or [])
        }
        self._ops: JiraServiceManagementSourceOperations | None = None

    @property
    def ops(self) -> JiraServiceManagementSourceOperations:
        if self._ops is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        return self._ops

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        raise NotImplementedError("Use set_credentials_provider with this connector.")

    def set_credentials_provider(
        self, credentials_provider: CredentialsProviderInterface
    ) -> None:
        self._ops = JiraServiceManagementSourceOperations(
            credentials_provider=credentials_provider,
            connector_specific_config={
                "jira_base_url": self.jira_base_url,
                "scoped_token": self.scoped_token,
            },
        )

    def validate_connector_settings(self) -> None:
        if not self.project_key:
            raise ConnectorValidationError(
                "Enter a Jira Service Management project key."
            )
        self.ops.find_service_desk(self.project_key)

    def _doc_link(self, issue_key: str) -> str:
        return f"{self.jira_base_url}/browse/{issue_key}"

    def _doc_id(self, issue_key: str) -> str:
        # Jira stores the same browse URL as Document.id. Prefix so both
        # connectors can index one site in one tenant.
        return f"jira_service_management:{self._doc_link(issue_key)}"

    def _project_node(self, desk: JsmServiceDesk) -> HierarchyNode:
        key = desk.project_key or self.project_key
        return HierarchyNode(
            raw_node_id=key,
            raw_parent_id=None,
            display_name=desk.project_name or key,
            link=f"{self.jira_base_url}/browse/{key}",
            node_type=HierarchyNodeType.PROJECT,
        )

    def _keep_comment(self, comment: JsmComment) -> bool:
        email = comment.author.email_address if comment.author else None
        if email and email.lower() in self._comment_email_blacklist:
            return False
        return True

    def _to_document(
        self,
        request: JsmRequest,
        comments: list[JsmComment],
        desk: JsmServiceDesk,
        updated: datetime | None,
    ) -> Document:
        link = self._doc_link(request.issue_key)
        summary = request_summary(request)
        kept = [comment for comment in comments if self._keep_comment(comment)]
        sections: list[TextSection] = [
            TextSection(link=link, text=request_description(request))
        ]
        sections.extend(
            TextSection(
                link=f"{link}?focusedCommentId={comment.id}",
                text=comment_text(comment),
            )
            for comment in kept
            if comment_text(comment)
        )
        metadata: dict[str, str | list[str]] = {
            "key": request.issue_key,
            "project": desk.project_key or self.project_key,
        }
        if desk.project_name:
            metadata["project_name"] = desk.project_name
        if request.current_status is not None:
            metadata["status"] = request.current_status.status
            if request.current_status.status_category:
                metadata["status_category"] = request.current_status.status_category
        if request.request_type_id:
            metadata["request_type_id"] = request.request_type_id
        reporter = expert_from_user(request.reporter)
        if reporter is not None:
            metadata["reporter"] = reporter.get_semantic_name()
            if email := reporter.get_email():
                metadata["reporter_email"] = email
        created = utc_from_jsm_date(request.created_date)
        return Document(
            id=self._doc_id(request.issue_key),
            sections=sections,
            source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
            semantic_identifier=f"{request.issue_key}: {summary}",
            title=f"{request.issue_key} {summary}",
            doc_updated_at=updated,
            doc_created_at=created,
            primary_owners=[reporter] if reporter else None,
            metadata=metadata,
            # content_hash() reads doc_metadata, not metadata. Status and other
            # request fields live only in metadata, so a missing updated time
            # would otherwise skip a status-only change.
            doc_metadata=dict(metadata),
            parent_hierarchy_raw_node_id=desk.project_key or self.project_key,
        )

    def _in_window(
        self,
        updated: datetime | None,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
    ) -> bool:
        if start <= 0:
            return True
        if updated is None:
            return True
        stamp = updated.timestamp()
        return start <= stamp <= end

    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: JiraServiceManagementCheckpoint,
    ) -> CheckpointOutput[JiraServiceManagementCheckpoint]:
        checkpoint = checkpoint.model_copy(deep=True)
        desk = self.ops.find_service_desk(self.project_key)
        checkpoint.service_desk_id = desk.id
        if not checkpoint.yielded_project_node:
            yield self._project_node(desk)
            checkpoint.yielded_project_node = True

        page_start = checkpoint.start
        while True:
            page = self.ops.list_requests(desk.id, start=page_start, limit=PAGE_SIZE)
            for raw in page.values:
                request = JsmRequest.model_validate(raw)
                try:
                    comments = self.ops.list_request_comments(request.issue_key)
                    status = self.ops.get_request_status(request.issue_key)
                    if status is not None:
                        request.current_status = status
                    updated = utc_from_jira_updated(
                        self.ops.get_issue_updated(request.issue_key)
                    )
                    # Activity dates miss description and comment edits. Skip
                    # only when Jira's issue updated time is known.
                    if updated is not None and not self._in_window(updated, start, end):
                        continue
                    yield self._to_document(request, comments, desk, updated)
                except Exception as e:
                    doc_id = self._doc_id(request.issue_key)
                    link = self._doc_link(request.issue_key)
                    yield ConnectorFailure(
                        failed_document=DocumentFailure(
                            document_id=doc_id, document_link=link
                        ),
                        failure_message=(
                            f"Failed to process Jira Service Management request "
                            f"{request.issue_key}: {e}"
                        ),
                        exception=e,
                    )
            if page.is_last_page or not page.values:
                checkpoint.start = 0
                checkpoint.has_more = False
                return checkpoint
            page_start += page.limit or PAGE_SIZE
            checkpoint.start = page_start
            checkpoint.has_more = True
            return checkpoint

    def build_dummy_checkpoint(self) -> JiraServiceManagementCheckpoint:
        return JiraServiceManagementCheckpoint(has_more=True)

    def validate_checkpoint_json(
        self, checkpoint_json: str
    ) -> JiraServiceManagementCheckpoint:
        return JiraServiceManagementCheckpoint.model_validate_json(checkpoint_json)

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        end: SecondsSinceUnixEpoch | None = None,  # noqa: ARG002
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        desk = self.ops.find_service_desk(self.project_key)
        yield [self._project_node(desk)]
        page_start = 0
        while True:
            if callback is not None and callback.should_stop():
                raise RuntimeError(
                    "Jira Service Management slim retrieval: stop signal detected"
                )
            page = self.ops.list_requests(desk.id, start=page_start, limit=PAGE_SIZE)
            docs: list[SlimDocument | HierarchyNode] = []
            for raw in page.values:
                request = JsmRequest.model_validate(raw)
                created = utc_from_jsm_date(request.created_date)
                docs.append(
                    SlimDocument(
                        id=self._doc_id(request.issue_key),
                        parent_hierarchy_raw_node_id=desk.project_key
                        or self.project_key,
                        doc_created_at=created,
                    )
                )
            if docs:
                yield docs
            if callback is not None:
                callback.progress("jsm_slim_docs", len(page.values))
            if page.is_last_page or not page.values:
                return
            page_start += page.limit or PAGE_SIZE
