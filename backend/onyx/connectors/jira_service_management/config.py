from typing import Annotated

from pydantic import field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE, JIRA_CONNECTOR_LABELS_TO_SKIP
from onyx.connectors.connector_config import ConnectorConfig, field_format_error
from onyx.connectors.field_policy import (
    FieldClass,
    FieldPolicy,
    ScopeExclude,
    ScopeInclude,
)
from onyx.connectors.jira.config import JiraCredentialBinding

PROJECT_KEY_REQUIRED_ERROR = "Enter the key of a Jira Service Management project."


class JiraServiceManagementConnectorConfig(JiraCredentialBinding, ConnectorConfig):
    # The service desk project to index. Validation checks its project type.
    project_key: Annotated[
        str, FieldPolicy(FieldClass.SCOPE, scope=ScopeInclude(empty_means_all=False))
    ]
    # Drops these authors' comments from the request text.
    comment_email_blacklist: Annotated[
        list[str] | None, FieldPolicy(FieldClass.BEHAVIOR)
    ] = None
    batch_size: Annotated[int, FieldPolicy(FieldClass.COSMETIC)] = INDEX_BATCH_SIZE
    labels_to_skip: Annotated[
        list[str], FieldPolicy(FieldClass.SCOPE, scope=ScopeExclude())
    ] = JIRA_CONNECTOR_LABELS_TO_SKIP
    # Internal notes are agent-only comments that customers do not see.
    include_internal_comments: Annotated[bool, FieldPolicy(FieldClass.BEHAVIOR)] = True

    @field_validator("project_key")
    @classmethod
    def _project_key_is_set(cls, value: str) -> str:
        if not value.strip():
            raise field_format_error(PROJECT_KEY_REQUIRED_ERROR)
        return value.strip()
