from typing import Annotated, Any

from pydantic import field_validator

from onyx.connectors.connector_config import BaseUrlCredentialBinding, ConnectorConfig
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeInclude


class YouTrackConnectorConfig(BaseUrlCredentialBinding, ConnectorConfig):
    projects: Annotated[
        list[str] | None,
        FieldPolicy(FieldClass.SCOPE, scope=ScopeInclude(empty_means_all=True)),
    ] = None

    @field_validator("projects", mode="before")
    @classmethod
    def _normalize_projects(cls, value: Any) -> Any:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return value
        return sorted({entry.strip() for entry in value if entry.strip()})
