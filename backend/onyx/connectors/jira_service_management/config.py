from typing import Annotated, ClassVar

from pydantic import field_validator

from onyx.connectors.connector_config import (
    ConnectorConfig,
    CredentialBinding,
    field_format_error,
)
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeInclude

_PROJECT_KEY = "project_key"


class JiraServiceManagementCredentialBinding(CredentialBinding):
    site_url_fields: ClassVar[frozenset[str]] = frozenset({"jira_base_url"})

    jira_base_url: Annotated[str, FieldPolicy(FieldClass.IDENTITY)]
    scoped_token: Annotated[bool, FieldPolicy(FieldClass.COSMETIC)] = False


class JiraServiceManagementConnectorConfig(
    JiraServiceManagementCredentialBinding, ConnectorConfig
):
    # One Jira Service Management project. The connector indexes every
    # customer request in that service desk.
    project_key: Annotated[
        str, FieldPolicy(FieldClass.SCOPE, scope=ScopeInclude(empty_means_all=False))
    ]
    comment_email_blacklist: Annotated[
        list[str] | None, FieldPolicy(FieldClass.BEHAVIOR)
    ] = None

    @field_validator(_PROJECT_KEY)
    @classmethod
    def _project_key_present(cls, value: str) -> str:
        key = value.strip()
        if not key:
            raise field_format_error("Enter a Jira Service Management project key.")
        return key
