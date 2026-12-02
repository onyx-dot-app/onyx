from typing import Annotated, Any, ClassVar

from pydantic import field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.connectors.connector_config import ConnectorConfig, CredentialBinding
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeInclude


class JsmCredentialBinding(CredentialBinding):
    site_url_fields: ClassVar[frozenset[str]] = frozenset({"jsm_base_url"})

    # Document ids and web links point to this base URL.
    jsm_base_url: Annotated[str, FieldPolicy(FieldClass.IDENTITY)]
    # Only selects the API gateway: document ids keep jsm_base_url.
    scoped_token: Annotated[bool, FieldPolicy(FieldClass.COSMETIC)] = False

    @field_validator("jsm_base_url", mode="before")
    @classmethod
    def _strip_base_url(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().rstrip("/")
        return value


class JiraServiceManagementConnectorConfig(JsmCredentialBinding, ConnectorConfig):
    # Service desk project key (e.g. "ITSM" or "SUP"). Empty indexes all
    # accessible service desks.
    service_desk_project_key: Annotated[
        str | None,
        FieldPolicy(FieldClass.SCOPE, scope=ScopeInclude(empty_means_all=True)),
    ] = None
    # Index internal agent-only notes alongside public customer portal replies.
    # Defaults to False so confidential internal notes are omitted by default.
    include_internal_comments: Annotated[bool, FieldPolicy(FieldClass.BEHAVIOR)] = False
    # Drops these authors' comments from the request text.
    comment_email_blacklist: Annotated[
        list[str] | None, FieldPolicy(FieldClass.BEHAVIOR)
    ] = None
    batch_size: Annotated[int, FieldPolicy(FieldClass.COSMETIC)] = INDEX_BATCH_SIZE

    @field_validator("service_desk_project_key", mode="before")
    @classmethod
    def _normalize_project_key(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @field_validator("comment_email_blacklist", mode="before")
    @classmethod
    def _normalize_blacklist(cls, value: Any) -> Any:
        if isinstance(value, list):
            cleaned = [
                entry.strip().lower()
                for entry in value
                if isinstance(entry, str) and entry.strip()
            ]
            return cleaned or None
        return value
