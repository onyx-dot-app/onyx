from typing import Annotated, List, Optional

from pydantic import field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE, JIRA_CONNECTOR_LABELS_TO_SKIP
from onyx.connectors.atlassian_query import has_order_by
from onyx.connectors.connector_config import ConnectorConfig, field_format_error
from onyx.connectors.field_policy import (
    FieldClass,
    FieldPolicy,
    ScopeDirection,
    ScopeExclude,
    ScopeInclude,
    ScopeOpaque,
)
from onyx.connectors.jira.config import JQL_ORDER_BY_ERROR, JiraCredentialBinding
from onyx.connectors.planning_rule import ConnectorChangeOverride

_PROJECT_KEY = "project_key"
_JQL_QUERY = "jql_query"


class JiraServiceManagementConnectorConfig(JiraCredentialBinding, ConnectorConfig):
    """Configuration for the Jira Service Management connector."""

    # jql_query takes precedence over project_key when both are provided.
    project_key: Annotated[
        Optional[str],
        FieldPolicy(
            FieldClass.SCOPE,
            scope=ScopeInclude(empty_means_all=True),
            depends_on=(_JQL_QUERY,),
        ),
    ] = None
    comment_email_blacklist: Annotated[
        Optional[List[str]], FieldPolicy(FieldClass.BEHAVIOR)
    ] = None
    batch_size: Annotated[int, FieldPolicy(FieldClass.COSMETIC)] = INDEX_BATCH_SIZE
    labels_to_skip: Annotated[
        List[str], FieldPolicy(FieldClass.SCOPE, scope=ScopeExclude())
    ] = JIRA_CONNECTOR_LABELS_TO_SKIP
    jql_query: Annotated[
        Optional[str], FieldPolicy(FieldClass.SCOPE, scope=ScopeOpaque())
    ] = None
    service_desk_only: Annotated[bool, FieldPolicy(FieldClass.SCOPE)] = True
    include_request_type_metadata: Annotated[
        bool, FieldPolicy(FieldClass.BEHAVIOR)
    ] = True

    @field_validator(_JQL_QUERY)
    @classmethod
    def _jql_has_no_order_by(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and has_order_by(value):
            raise field_format_error(JQL_ORDER_BY_ERROR)
        return value


def jsm_planning_rule(
    old: JiraServiceManagementConnectorConfig,
    new: JiraServiceManagementConnectorConfig,
) -> Optional[ConnectorChangeOverride]:
    """Ignore project_key scope changes while a custom JQL query remains active."""
    if old.jql_query and new.jql_query:
        return ConnectorChangeOverride(
            scope_directions={_PROJECT_KEY: ScopeDirection.NONE}
        )
    return None
