from onyx.connectors.jira.config import JiraConnectorConfig, jira_planning_rule


class JiraServiceManagementConnectorConfig(JiraConnectorConfig):
    """Typed configuration for the Jira Service Management connector."""


jira_service_management_planning_rule = jira_planning_rule
