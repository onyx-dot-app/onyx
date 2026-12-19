"""Jira Service Management connector.

Indexes every ticket (request) of one service desk project. Reuses the Jira
connector for loading, checkpointing, permission sync, hierarchy and slim
retrieval: a service desk project is a Jira project, so issues, comments and
attachments come from the same API. What this connector adds is the service
desk scope and a validation step that refuses a project that is not a service
desk.
"""

from typing import Any, override

from onyx.configs.app_configs import INDEX_BATCH_SIZE, JIRA_CONNECTOR_LABELS_TO_SKIP
from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.jira.connector import JiraConnector
from onyx.connectors.jira.source_operations import JiraSourceOperations
from onyx.connectors.models import ConnectorMissingCredentialError


class JiraServiceManagementConnector(JiraConnector):
    """Indexes the tickets of one Jira Service Management service desk."""

    document_source: DocumentSource = DocumentSource.JIRA_SERVICE_MANAGEMENT

    def __init__(
        self,
        jira_base_url: str,
        service_desk_key: str,
        comment_email_blacklist: list[str] | None = None,
        batch_size: int = INDEX_BATCH_SIZE,
        labels_to_skip: list[str] = JIRA_CONNECTOR_LABELS_TO_SKIP,
        scoped_token: bool = False,
    ) -> None:
        key = service_desk_key.strip()
        if not key:
            raise ValueError("service_desk_key is required")

        super().__init__(
            jira_base_url=jira_base_url,
            project_key=key,
            comment_email_blacklist=comment_email_blacklist,
            batch_size=batch_size,
            labels_to_skip=labels_to_skip,
            jql_query=None,
            scoped_token=scoped_token,
        )
        self.service_desk_key = key

    @override
    def load_credentials(self, credentials: dict[str, Any]) -> dict[str, Any] | None:
        self._source_operations = JiraSourceOperations(
            credentials_provider=OnyxStaticCredentialsProvider(
                None,
                DocumentSource.JIRA_SERVICE_MANAGEMENT.value,
                credentials,
            ),
            connector_specific_config={
                "jira_base_url": self.jira_base,
                "scoped_token": self.scoped_token,
            },
        )
        return None

    @override
    def validate_connector_settings(self) -> None:
        if self._source_operations is None:
            raise ConnectorMissingCredentialError("Jira Service Management")

        try:
            service_desks = self.source_operations.list_service_desks(fast=True)
        except Exception as e:
            self._handle_jira_connector_settings_error(e)
            return

        project_keys = {
            str(desk.get("projectKey", "")).upper()
            for desk in service_desks
            if isinstance(desk, dict)
        }
        if self.service_desk_key.upper() not in project_keys:
            raise ConnectorValidationError(
                f"Project {self.service_desk_key} is not a Jira Service Management "
                "service desk, or the credential cannot see it."
            )
