"""Jira Service Management (JSM) connector.

A JSM request is a Jira issue in a project of the ``service_desk`` type, so this
connector is the Jira connector limited to one service desk project. It adds the
request type, the status the customer sees and the breached SLAs to the
metadata, and marks each comment as an internal note or a reply to the customer.

The JSM fields are custom fields whose ids change from site to site, so they are
found by the shape of their value. The issue search already returns all fields,
so this needs no extra API call.
"""

from typing import Any, ClassVar

from onyx.configs.app_configs import INDEX_BATCH_SIZE, JIRA_CONNECTOR_LABELS_TO_SKIP
from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.jira.connector import (
    JiraConnector,
    JiraIssue,
    process_jira_issue,
)
from onyx.connectors.models import ConnectorMissingCredentialError, Document

SERVICE_DESK_PROJECT_TYPE = "service_desk"

REQUEST_TYPE_KEY = "request_type"
CUSTOMER_STATUS_KEY = "customer_status"
SLA_BREACHED_KEY = "sla_breached"

_CUSTOM_FIELD_PREFIX = "customfield_"


def _custom_field_values(issue: JiraIssue) -> list[dict[str, Any]]:
    fields: Any = issue.get("fields") or {}
    return [
        value
        for key, value in fields.items()
        if key.startswith(_CUSTOM_FIELD_PREFIX) and isinstance(value, dict)
    ]


def find_customer_request(issue: JiraIssue) -> dict[str, Any] | None:
    """The value of the "Customer Request Type" field: it holds a
    ``requestType`` object with a name."""
    for value in _custom_field_values(issue):
        request_type: Any = value.get("requestType")
        if isinstance(request_type, dict) and request_type.get("name"):
            return value
    return None


def _sla_is_breached(sla: dict[str, Any]) -> bool:
    ongoing: Any = sla.get("ongoingCycle")
    if isinstance(ongoing, dict) and ongoing.get("breached") is True:
        return True
    completed: Any = sla.get("completedCycles")
    return isinstance(completed, list) and any(
        isinstance(cycle, dict) and cycle.get("breached") is True for cycle in completed
    )


def breached_sla_names(issue: JiraIssue) -> list[str]:
    """The names of the SLAs (such as "Time to resolution") that the request
    breached in its current or a completed cycle."""
    names: list[str] = []
    for value in _custom_field_values(issue):
        is_sla: bool = "ongoingCycle" in value or "completedCycles" in value
        name: Any = value.get("name")
        if is_sla and isinstance(name, str) and name and _sla_is_breached(value):
            names.append(name)
    return sorted(names)


def service_management_metadata(issue: JiraIssue) -> dict[str, str | list[str]]:
    metadata: dict[str, str | list[str]] = {}
    customer_request: dict[str, Any] | None = find_customer_request(issue)
    if customer_request is not None:
        metadata[REQUEST_TYPE_KEY] = str(customer_request["requestType"]["name"])
        current_status: Any = customer_request.get("currentStatus")
        if isinstance(current_status, dict) and current_status.get("status"):
            metadata[CUSTOMER_STATUS_KEY] = str(current_status["status"])
    if breached := breached_sla_names(issue):
        metadata[SLA_BREACHED_KEY] = breached
    return metadata


class JiraServiceManagementConnector(JiraConnector):
    document_source_type: ClassVar[DocumentSource] = (
        DocumentSource.JIRA_SERVICE_MANAGEMENT
    )

    def __init__(
        self,
        jira_base_url: str,
        project_key: str,
        comment_email_blacklist: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
        labels_to_skip: list[str] = JIRA_CONNECTOR_LABELS_TO_SKIP,
        include_internal_comments: bool = True,
        scoped_token: bool = False,
    ) -> None:
        super().__init__(
            jira_base_url=jira_base_url,
            project_key=project_key,
            comment_email_blacklist=comment_email_blacklist,
            batch_size=batch_size,
            labels_to_skip=labels_to_skip,
            jql_query=None,
            scoped_token=scoped_token,
        )
        self.include_internal_comments = include_internal_comments

    def _process_issue(
        self, issue: JiraIssue, parent_hierarchy_raw_node_id: str | None
    ) -> Document | None:
        document: Document | None = process_jira_issue(
            jira_base_url=self.jira_base,
            issue=issue,
            comment_email_blacklist=self.comment_email_blacklist,
            labels_to_skip=self.labels_to_skip,
            parent_hierarchy_raw_node_id=parent_hierarchy_raw_node_id,
            source=self.document_source_type,
            include_internal_comments=self.include_internal_comments,
            mark_comment_visibility=True,
        )
        if document is None:
            return None
        document.metadata.update(service_management_metadata(issue))
        return document

    def validate_connector_settings(self) -> None:
        if self._source_operations is None:
            raise ConnectorMissingCredentialError("Jira Service Management")
        if self.jira_project is None:
            raise ConnectorValidationError(
                "Enter the key of a Jira Service Management project."
            )

        try:
            project: dict[str, Any] = self.source_operations.get_project(
                project_key=self.jira_project
            )
        except Exception as e:
            self._handle_jira_connector_settings_error(e)
            raise  # The handler always raises; this keeps the type checker exact.

        project_type: Any = project.get("projectTypeKey")
        if project_type != SERVICE_DESK_PROJECT_TYPE:
            raise ConnectorValidationError(
                f'Project "{self.jira_project}" is not a Jira Service Management '
                f'project (its type is "{project_type}"). '
                "Use the Jira connector for this project."
            )
