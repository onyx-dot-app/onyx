from typing import Annotated, ClassVar

from pydantic import field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE, JIRA_CONNECTOR_LABELS_TO_SKIP
from onyx.connectors.atlassian_query import has_order_by
from onyx.connectors.connector_config import (
    ConnectorConfig,
    CredentialBinding,
    field_format_error,
)
from onyx.connectors.field_policy import (
    FieldClass,
    FieldPolicy,
    ScopeDirection,
    ScopeExclude,
    ScopeInclude,
    ScopeOpaque,
)
from onyx.connectors.planning_rule import ConnectorChangeOverride

_PROJECT_KEY = "project_key"
_JQL_QUERY = "jql_query"

JQL_ORDER_BY_ERROR = (
    "Unsupported clause: ORDER BY. Jira does not allow it inside the sync filter."
)


class JiraCredentialBinding(CredentialBinding):
    site_url_fields: ClassVar[frozenset[str]] = frozenset({"jira_base_url"})

    # Document ids are issue URLs on this base URL.
    jira_base_url: Annotated[str, FieldPolicy(FieldClass.IDENTITY)]
    # Only selects the API gateway: document ids keep jira_base_url.
    scoped_token: Annotated[bool, FieldPolicy(FieldClass.COSMETIC)] = False


class JiraConnectorConfig(JiraCredentialBinding, ConnectorConfig):
    project_key: Annotated[
        str | None,
        FieldPolicy(
            FieldClass.SCOPE,
            scope=ScopeInclude(empty_means_all=True),
            depends_on=(_JQL_QUERY,),
        ),
    ] = None
    # Drops these authors' comments from the issue text.
    comment_email_blacklist: Annotated[
        list[str] | None, FieldPolicy(FieldClass.BEHAVIOR)
    ] = None
    batch_size: Annotated[int, FieldPolicy(FieldClass.COSMETIC)] = INDEX_BATCH_SIZE
    labels_to_skip: Annotated[
        list[str], FieldPolicy(FieldClass.SCOPE, scope=ScopeExclude())
    ] = JIRA_CONNECTOR_LABELS_TO_SKIP
    jql_query: Annotated[
        str | None, FieldPolicy(FieldClass.SCOPE, scope=ScopeOpaque())
    ] = None

    # Each sync wraps the query in parentheses with a time filter, and Jira
    # rejects ORDER BY inside parentheses.
    @field_validator(_JQL_QUERY)
    @classmethod
    def _jql_has_no_order_by(cls, value: str | None) -> str | None:
        if value is not None and has_order_by(value):
            raise field_format_error(JQL_ORDER_BY_ERROR)
        return value


def jira_planning_rule(
    old: JiraConnectorConfig, new: JiraConnectorConfig
) -> ConnectorChangeOverride | None:
    if old.jql_query and new.jql_query:
        return ConnectorChangeOverride(
            scope_directions={_PROJECT_KEY: ScopeDirection.NONE}
        )
    return None


def jira_service_management_planning_rule(
    old: JiraConnectorConfig, new: JiraConnectorConfig
) -> ConnectorChangeOverride | None:
    old_jql = (old.jql_query or "").strip()
    new_jql = (new.jql_query or "").strip()
    if old_jql and new_jql:
        return ConnectorChangeOverride(
            scope_directions={_PROJECT_KEY: ScopeDirection.NONE}
        )
    if not old_jql and not new_jql:
        old_project = (old.project_key or "").strip()
        new_project = (new.project_key or "").strip()
        if bool(old_project) != bool(new_project):
            # Unscoped JSM restricts to projectType = "service_desk", so toggling
            # between unscoped and an explicit project_key replaces the scope.
            return ConnectorChangeOverride(
                scope_directions={_PROJECT_KEY: ScopeDirection.BOTH}
            )
    return None
