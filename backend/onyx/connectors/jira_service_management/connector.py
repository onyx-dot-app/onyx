"""Jira Service Management (JSM) connector.

Jira Service Management is Atlassian's ITSM / customer-service product. A JSM
project is still a Jira project (``projectTypeKey == "service_desk"``) and its
tickets are ordinary Jira issues, so the existing :class:`JiraConnector`
already implements everything we need: JQL search, checkpointed incremental
sync, slim/prune listing, issue->Document conversion (description + comments +
status + assignee + hierarchy), and (in EE) per-project permission sync.

The only JSM-specific differences are:

1. Documents must be attributed to :attr:`DocumentSource.JSM` rather than
   ``DocumentSource.JIRA`` so they show up under the correct source in the UI
   and are filtered/permissioned independently.
2. Validation should confirm the configured project really is a service-desk
   (JSM) project, giving the admin a clear error if they point JSM at a plain
   Jira project (or vice-versa).

Rather than fork the ~1200 lines of Jira indexing logic, this connector
subclasses :class:`JiraConnector` and overrides only the JSM-specific
behaviours. This keeps JSM in lock-step with every future Jira improvement.

Note: the source-operations gateway is intentionally *not* subclassed. The
framework's ``SourceOperations.__init_subclass__`` forbids gateway inheritance
(one gateway per source, flat bases only), so we reuse the parent's
``load_credentials`` (which builds the standard Jira gateway) unchanged and
apply the JSM attribution at the document level instead.
"""

from collections.abc import Generator

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import ConnectorValidationError
from onyx.connectors.jira.connector import JiraConnector
from onyx.connectors.jira.connector import JiraConnectorCheckpoint
from onyx.connectors.jira.connector import JiraIssue
from onyx.connectors.models import Document
from onyx.connectors.models import HierarchyNode
from onyx.utils.logger import setup_logger

logger = setup_logger()

# Jira projectTypeKey for Jira Service Management (formerly "service desk").
JSM_PROJECT_TYPE_KEY = "service_desk"


class JiraServiceManagementConnector(JiraConnector):
    """Connector that pulls in all tickets from a Jira Service Management project.

    Reuses the full Jira indexing pipeline; see module docstring for the
    JSM-specific overrides.
    """

    def _issue_to_items(
        self,
        issue: JiraIssue,
        seen_hierarchy_node_ids: set[str],
        include_permissions: bool,
    ) -> Generator[Document | HierarchyNode, None, None]:
        """Reuse the Jira pipeline, re-tagging each emitted Document as JSM.

        ``process_jira_issue`` (called inside the parent implementation)
        hard-codes ``source=DocumentSource.JIRA``. For the JSM connector the
        document must be attributed to :attr:`DocumentSource.JSM` so it is
        filtered and permissioned under the correct source. Hierarchy nodes are
        passed through unchanged.
        """
        for item in super()._issue_to_items(
            issue, seen_hierarchy_node_ids, include_permissions
        ):
            if isinstance(item, Document):
                item.source = DocumentSource.JSM
            yield item

    def validate_connector_settings(self) -> None:
        """Validate credentials *and* that the target project is a JSM project.

        First run the inherited Jira validation (credential / JQL / project
        access). Then, when a concrete project is configured, confirm it is a
        service-desk project so misconfiguration fails loudly instead of silently
        indexing a non-JSM project under the JSM source.
        """
        super().validate_connector_settings()

        # Only meaningful when a single project is pinned (not a raw JQL scope).
        if not self.jira_project or self.jql_query:
            return

        try:
            project = self.source_operations.get_project(project_key=self.jira_project)
        except Exception as e:  # noqa: BLE001 - surface as a validation error
            self._handle_jira_connector_settings_error(e)
            return

        project_type_key = None
        if isinstance(project, dict):
            project_type_key = project.get("projectTypeKey")

        if project_type_key is not None and project_type_key != JSM_PROJECT_TYPE_KEY:
            raise ConnectorValidationError(
                f"Project {self.jira_project!r} is a {project_type_key!r} project, "
                f"not a Jira Service Management ({JSM_PROJECT_TYPE_KEY!r}) project. "
                "Use the Jira connector for non-JSM projects."
            )

    def validate_checkpoint_json(self, checkpoint_json: str) -> JiraConnectorCheckpoint:
        return JiraConnectorCheckpoint.model_validate_json(checkpoint_json)

    def build_dummy_checkpoint(self) -> JiraConnectorCheckpoint:
        return JiraConnectorCheckpoint(has_more=True)


if __name__ == "__main__":
    import os
    import time

    from onyx.connectors.load_all import load_all_from_connector
    from onyx.utils.variable_functionality import global_version

    # For connector permission testing, set EE to true.
    global_version.set_ee()

    connector = JiraServiceManagementConnector(
        jira_base_url=os.environ["JIRA_BASE_URL"],
        project_key=os.environ.get("JIRA_PROJECT_KEY"),
        comment_email_blacklist=[],
    )

    connector.load_credentials(
        {
            "jira_user_email": os.environ["JIRA_USER_EMAIL"],
            "jira_api_token": os.environ["JIRA_API_TOKEN"],
        }
    )

    start = 0
    end = time.time()

    for slim_doc in connector.retrieve_all_slim_docs_perm_sync(start=start, end=end):
        print(slim_doc)

    for doc in load_all_from_connector(
        connector=connector,
        start=start,
        end=end,
    ).documents:
        print(doc)