from typing import Any

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.interfaces import (
    CheckpointedConnector,
    CheckpointOutput,
    GenerateSlimDocumentOutput,
    SecondsSinceUnixEpoch,
    SlimConnector,
)
from onyx.connectors.jira.connector import (
    JiraConnector,
    JiraConnectorCheckpoint,
    JiraIssue,
    _perform_jql_search,
    build_jql_query,
    make_checkpoint_callback,
    process_jira_issue,
    scope_jql,
)
from onyx.connectors.jira.source_operations import JiraApiError, is_cloud_gateway
from onyx.connectors.jira.utils import build_jira_url, get_issue_field
from onyx.connectors.jira_service_management.config import JiraServiceManagementConfig
from onyx.connectors.models import ConnectorFailure, DocumentFailure, SlimDocument
from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface

_PAGE_SIZE = 50
# The issue API can include internal service desk notes in the comment field.
_FIELDS = (
    "project,summary,description,created,updated,labels,status,priority,issuetype,"
    "reporter,assignee,resolution,resolutiondate,duedate,parent"
)


class JiraServiceManagementCheckpoint(JiraConnectorCheckpoint):
    last_issue_key: str | None = None


class JiraServiceManagementConnector(
    CheckpointedConnector[JiraServiceManagementCheckpoint], SlimConnector
):
    """Read the whole service project, including issues without portal requests."""

    slim_listing_honors_indexing_start = True

    def __init__(
        self, jira_base_url: str, project_key: str, scoped_token: bool = False
    ) -> None:
        config = JiraServiceManagementConfig(
            jira_base_url=jira_base_url,
            project_key=project_key,
            scoped_token=scoped_token,
        )
        self.project_key = config.project_key
        self._jira = JiraConnector(
            jira_base_url=config.jira_base_url,
            project_key=self.project_key,
            scoped_token=config.scoped_token,
        )

    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        credentials = dict(credentials)
        if not credentials.get("jira_user_email"):
            credentials.pop("jira_user_email", None)
        return self._jira.load_credentials(credentials)

    def validate_connector_settings(self) -> None:
        try:
            project = self._jira.source_operations.get_project(
                project_key=self.project_key
            )
        except JiraApiError as error:
            raise ConnectorValidationError(
                "Cannot read the service project. Check the key and the account's Browse Projects permission."
            ) from error
        if (
            project.get("projectTypeKey") != "service_desk"
            or project.get("key") != self.project_key
        ):
            raise ConnectorValidationError(
                "Enter the current key of a Jira Service Management project."
            )

    def _page(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch | None,
        checkpoint: JiraServiceManagementCheckpoint,
        *,
        slim: bool,
    ) -> list[JiraIssue]:
        cloud = is_cloud_gateway(self._jira.source_operations)
        if end is None:
            # Keep edited tickets in the result set during unbounded pruning.
            jql = scope_jql(
                project_key=self.project_key,
                jql_query=None,
                clause=f"updated >= {int(start * 1000)} ORDER BY key ASC",
            )
        else:
            jql = build_jql_query(
                project_key=self.project_key, jql_query=None, start=start, end=end
            )
            if not cloud:
                jql += " ORDER BY key ASC"

        # Server/Data Center offsets shift if an earlier ticket leaves the
        # result set. Re-read the last raw row, even if it was filtered out.
        # Older checkpoints without a boundary must restart at the beginning.
        offset = 0
        boundary = None
        if not cloud and checkpoint.offset and checkpoint.last_issue_key:
            offset = checkpoint.offset - 1
            boundary = checkpoint.last_issue_key
        issues = list(
            _perform_jql_search(
                source_operations=self._jira.source_operations,
                jql=jql,
                start=offset,
                max_results=_PAGE_SIZE,
                fields="project,labels,created" if slim else _FIELDS,
                all_issue_ids=checkpoint.all_issue_ids,
                checkpoint_callback=make_checkpoint_callback(checkpoint),
                nextPageToken=checkpoint.cursor,
                ids_done=checkpoint.ids_done,
            )
        )
        if boundary is not None and (not issues or issues[0]["key"] != boundary):
            if slim:
                # A partial listing must never drive deletions.
                raise RuntimeError(
                    "Jira service project page boundary changed. Restart the listing."
                )
            # Failed attempts reuse their saved checkpoint. Return a reset
            # offset so indexing can replay the same window from the start.
            checkpoint.offset = None
            checkpoint.last_issue_key = None
            checkpoint.has_more = True
            return []
        self._jira.update_checkpoint_for_next_run(
            checkpoint, offset + len(issues), offset, _PAGE_SIZE
        )
        if not cloud:
            checkpoint.last_issue_key = issues[-1]["key"] if issues else None
            if boundary is not None:
                issues = issues[1:]
        # A ticket can move between the Cloud ID search and the bulk fetch.
        return [
            issue
            for issue in issues
            if (get_issue_field(issue, "project") or {}).get("key") == self.project_key
            and not self._jira.labels_to_skip.intersection(
                get_issue_field(issue, "labels") or []
            )
        ]

    def _id(self, issue: JiraIssue) -> str:
        # The same URL can exist in the regular Jira source with different access.
        return "jsm:" + build_jira_url(self._jira.jira_base, issue["key"])

    def load_from_checkpoint(
        self,
        start: SecondsSinceUnixEpoch,
        end: SecondsSinceUnixEpoch,
        checkpoint: JiraServiceManagementCheckpoint,
    ) -> CheckpointOutput[JiraServiceManagementCheckpoint]:
        next_checkpoint = checkpoint.model_copy(deep=True)
        for issue in self._page(start, end, next_checkpoint, slim=False):
            document_id = self._id(issue)
            try:
                fields = dict(issue["fields"])
                fields.pop("comment", None)
                document = process_jira_issue(
                    self._jira.jira_base, {**issue, "fields": fields}
                )
                if document is not None:
                    document.id = document_id
                    document.source = DocumentSource.JIRA_SERVICE_MANAGEMENT
                    yield document
            except Exception as error:
                yield ConnectorFailure(
                    failed_document=DocumentFailure(
                        document_id=document_id,
                        document_link=build_jira_url(
                            self._jira.jira_base, issue["key"]
                        ),
                    ),
                    failure_message=f"Failed to index service ticket {issue['key']}",
                    exception=error,
                )
        return next_checkpoint

    def retrieve_all_slim_docs(
        self,
        start: SecondsSinceUnixEpoch | None = None,
        end: SecondsSinceUnixEpoch | None = None,
        callback: IndexingHeartbeatInterface | None = None,
    ) -> GenerateSlimDocumentOutput:
        checkpoint = self.build_dummy_checkpoint()
        while checkpoint.has_more:
            if callback and callback.should_stop():
                raise RuntimeError("Service ticket listing interrupted")
            page = self._page(start or 0, end, checkpoint, slim=True)
            if callback:
                callback.progress("jira_service_management", len(page))
            if page:
                yield [SlimDocument(id=self._id(issue)) for issue in page]

    def build_dummy_checkpoint(self) -> JiraServiceManagementCheckpoint:
        return JiraServiceManagementCheckpoint(has_more=True)

    def validate_checkpoint_json(
        self, checkpoint_json: str
    ) -> JiraServiceManagementCheckpoint:
        return JiraServiceManagementCheckpoint.model_validate_json(checkpoint_json)
