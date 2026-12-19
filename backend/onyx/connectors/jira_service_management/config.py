from typing import Annotated

from pydantic import Field, field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.connectors.connector_config import ConnectorConfig, field_format_error
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeInclude
from onyx.connectors.jira.config import JiraCredentialBinding


class JiraServiceManagementConnectorConfig(JiraCredentialBinding, ConnectorConfig):
    project_key: Annotated[
        str,
        FieldPolicy(FieldClass.SCOPE, scope=ScopeInclude(empty_means_all=False)),
    ]
    batch_size: Annotated[
        int, Field(gt=0), FieldPolicy(FieldClass.COSMETIC)
    ] = INDEX_BATCH_SIZE

    @field_validator("project_key")
    @classmethod
    def _project_key(cls, value: str) -> str:
        if not value.strip():
            raise field_format_error("Enter a Jira Service Management project key.")
        return value.strip().upper()
