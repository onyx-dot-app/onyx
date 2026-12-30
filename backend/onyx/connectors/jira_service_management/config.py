import re
from typing import Annotated

from pydantic import field_validator

from onyx.connectors.connector_config import ConnectorConfig, field_format_error
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeInclude
from onyx.connectors.jira.config import JiraCredentialBinding


class JiraServiceManagementConfig(JiraCredentialBinding, ConnectorConfig):
    project_key: Annotated[
        str, FieldPolicy(FieldClass.SCOPE, scope=ScopeInclude(empty_means_all=False))
    ]

    @field_validator("project_key")
    @classmethod
    def _project(cls, value: str) -> str:
        key = value.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise field_format_error(
                "Enter one Jira service project key, such as HELP."
            )
        return key
