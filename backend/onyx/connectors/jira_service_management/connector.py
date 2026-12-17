import re
from collections.abc import Generator
from typing import Any

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.jira.connector import JiraConnector, JiraIssue
from onyx.connectors.jira.source_operations import JiraApiError
from onyx.connectors.jira_service_management.config import normalize_project_key
from onyx.connectors.models import Document, HierarchyNode


class JiraServiceManagementConnector(JiraConnector):
    _document_source = DocumentSource.JIRA_SERVICE_MANAGEMENT

    def __init__(
        self, jira_base_url: str, project_key: str, scoped_token: bool = False
    ) -> None:
        self._service_key = normalize_project_key(project_key)
        super().__init__(
            jira_base_url=jira_base_url,
            project_key=self._service_key,
            scoped_token=scoped_token,
        )

    def validate_connector_settings(self) -> None:
        try:
            project = self.source_operations.get_project(project_key=self._service_key)
        except JiraApiError as exc:
            self._handle_jira_connector_settings_error(exc)
            raise
        if project.get("projectTypeKey") != "service_desk":
            raise ConnectorValidationError("Choose a Jira Service Management project.")

    def _public_comments(self, issue_key: str) -> list[dict[str, Any]]:
        start = 0
        comments: list[dict[str, Any]] = []
        while True:
            try:
                page = self.source_operations.get_request_comments_page(
                    issue_key=issue_key, start=start
                )
            except JiraApiError as exc:
                # Agent-created issues may have no matching portal request.
                if exc.status_code == 404 and start == 0:
                    return []
                raise
            values = page["values"]
            if page["start"] != start or not isinstance(page["isLastPage"], bool):
                raise ValueError("Invalid Jira Service Management comment page")
            comments.extend(c for c in values if c.get("public") is True)
            if page["isLastPage"]:
                return comments
            if not values:
                raise ValueError("Jira Service Management comment pagination stalled")
            start += len(values)

    def _issue_to_items(
        self,
        issue: JiraIssue,
        seen_hierarchy_node_ids: set[str],
        include_permissions: bool,
    ) -> Generator[Document | HierarchyNode, None, None]:
        fields = issue["fields"]
        if fields["project"]["key"] != self._service_key:
            return
        key = issue["key"]
        if not re.fullmatch(rf"{self._service_key}-[0-9]+", key):
            raise ValueError("Unexpected service project issue key")
        # Jira search can include private notes. Never use its comment field.
        safe_issue = {
            **issue,
            "fields": {**fields, "comment": {"comments": self._public_comments(key)}},
        }
        for item in super()._issue_to_items(
            safe_issue, seen_hierarchy_node_ids, include_permissions
        ):
            if isinstance(item, Document):
                item.source = self._document_source
            yield item
