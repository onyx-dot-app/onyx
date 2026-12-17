import re
from typing import Annotated

from pydantic import field_validator

from onyx.connectors.connector_config import ConnectorConfig, field_format_error
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeOpaque
from onyx.connectors.jira.config import JiraCredentialBinding


def normalize_project_key(value: str) -> str:
    key = value.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]+", key):
        raise field_format_error("Enter a single Jira service project key.")
    return key


class JiraServiceManagementConfig(JiraCredentialBinding, ConnectorConfig):
    project_key: Annotated[str, FieldPolicy(FieldClass.SCOPE, scope=ScopeOpaque())]

    _normalize_key = field_validator("project_key")(normalize_project_key)
