from typing import Annotated, ClassVar

from pydantic import field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.connectors.connector_config import (
    ConnectorConfig,
    CredentialBinding,
    field_format_error,
)
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeInclude

PROJECT_KEY_ERROR = "Enter the key of the service project, e.g. IT or SUP."


class JiraServiceManagementCredentialBinding(CredentialBinding):
    site_url_fields: ClassVar[frozenset[str]] = frozenset({"jsm_base_url"})

    # Document ids are request URLs on this base URL.
    jsm_base_url: Annotated[str, FieldPolicy(FieldClass.IDENTITY)]


class JiraServiceManagementConnectorConfig(
    JiraServiceManagementCredentialBinding, ConnectorConfig
):
    # The key of the service project (= the Jira project behind the service desk).
    project_key: Annotated[
        str,
        FieldPolicy(
            FieldClass.SCOPE,
            scope=ScopeInclude(empty_means_all=False, split_on_commas=False),
        ),
    ]
    # Internal comments are only visible to agents in Jira Service Management.
    include_internal_comments: Annotated[bool, FieldPolicy(FieldClass.BEHAVIOR)] = True
    # Drops these authors' comments from the request text.
    comment_email_blacklist: Annotated[
        list[str] | None, FieldPolicy(FieldClass.BEHAVIOR)
    ] = None
    batch_size: Annotated[int, FieldPolicy(FieldClass.COSMETIC)] = INDEX_BATCH_SIZE

    @field_validator("project_key")
    @classmethod
    def _project_key_is_a_key(cls, value: str) -> str:
        value = value.strip()
        if not value or any(c.isspace() or c in "\"'()=,;" for c in value):
            raise field_format_error(PROJECT_KEY_ERROR)
        return value
