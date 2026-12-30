import re
from typing import Annotated, Any

from pydantic import field_validator

from onyx.connectors.connector_config import (
    BaseUrlCredentialBinding,
    ConnectorConfig,
    field_format_error,
)
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeInclude

SYS_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


class ServiceNowConnectorConfig(BaseUrlCredentialBinding, ConnectorConfig):
    # The sys_id of each knowledge base to index. Empty indexes every
    # knowledge base the credential can read.
    knowledge_base_ids: Annotated[
        list[str] | None,
        FieldPolicy(FieldClass.SCOPE, scope=ScopeInclude(empty_means_all=True)),
    ] = None

    # The scope planner diffs this list, so it is trimmed, deduped and sorted,
    # and blank entries are dropped.
    @field_validator("knowledge_base_ids", mode="before")
    @classmethod
    def _normalize_knowledge_base_ids(cls, value: Any) -> Any:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return value
        return sorted({entry.strip().lower() for entry in value if entry.strip()})

    @field_validator("knowledge_base_ids")
    @classmethod
    def _sys_ids_only(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and not all(SYS_ID_PATTERN.match(v) for v in value):
            raise field_format_error(
                "Enter each knowledge base as its sys_id: 32 hexadecimal characters."
            )
        return value
