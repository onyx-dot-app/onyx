from typing import Annotated, ClassVar

from pydantic import field_validator

from onyx.configs.app_configs import (
    INDEX_BATCH_SIZE,
    JIRA_CONNECTOR_LABELS_TO_SKIP,
)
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


class JsmCredentialBinding(CredentialBinding):
    site_url_fields: ClassVar[frozenset[str]] = frozenset({"jsm_base_url"})

    # Document ids are issue URLs on this base URL.
    jsm_base_url: Annotated[str, FieldPolicy(FieldClass.IDENTITY)]
    # Only selects the API gateway: document ids keep jsm_base_url.
    scoped_token: Annotated[bool, FieldPolicy(FieldClass.COSMETIC)] = False


class JsmConnectorConfig(JsmCredentialBinding, ConnectorConfig):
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
    # Gates every attachment enumeration of the sync.
    include_attachments: Annotated[bool, FieldPolicy(FieldClass.BEHAVIOR)] = False

    # Each sync wraps the query in parentheses with a time filter, and Jira
    # rejects ORDER BY inside parentheses.
    @field_validator(_JQL_QUERY)
    @classmethod
    def _jql_has_no_order_by(cls, value: str | None) -> str | None:
        if value is not None and has_order_by(value):
            raise field_format_error(JQL_ORDER_BY_ERROR)
        return value


def _normalized_jql(jql: str | None) -> str | None:
    return (jql or "").strip() or None


def jsm_planning_rule(
    old: JsmConnectorConfig, new: JsmConnectorConfig
) -> ConnectorChangeOverride | None:
    # A whitespace-only JQL is no JQL: the override must not fire on it.
    if _normalized_jql(old.jql_query) and _normalized_jql(new.jql_query):
        return ConnectorChangeOverride(
            scope_directions={_PROJECT_KEY: ScopeDirection.NONE}
        )
    return None
