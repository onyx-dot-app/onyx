from typing import Annotated, Any, ClassVar

from pydantic import field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.connectors.connector_config import ConnectorConfig, CredentialBinding
from onyx.connectors.field_policy import (
    FieldClass,
    FieldPolicy,
    ScopeDirection,
    ScopeInclude,
)
from onyx.connectors.planning_rule import ConnectorChangeOverride

_SERVICE_DESK_IDS = "service_desk_ids"
_PROJECT_KEYS = "project_keys"


class JiraServiceManagementCredentialBinding(CredentialBinding):
    site_url_fields: ClassVar[frozenset[str]] = frozenset({"jsm_base_url"})

    # Document IDs are browse URLs on this Atlassian site.
    jsm_base_url: Annotated[str, FieldPolicy(FieldClass.IDENTITY)]
    # Only selects the API gateway: document IDs keep jsm_base_url.
    scoped_token: Annotated[bool, FieldPolicy(FieldClass.COSMETIC)] = False


class JiraServiceManagementConnectorConfig(
    JiraServiceManagementCredentialBinding, ConnectorConfig
):
    # Effective desk scope is evaluated across service_desk_ids and project_keys
    # together via jira_service_management_planning_rule: both empty indexes all
    # accessible desks; otherwise their union is indexed.
    service_desk_ids: Annotated[
        list[str] | None,
        FieldPolicy(
            FieldClass.SCOPE,
            scope=ScopeInclude(empty_means_all=True),
            depends_on=(_PROJECT_KEYS,),
        ),
    ] = None
    project_keys: Annotated[
        list[str] | None,
        FieldPolicy(
            FieldClass.SCOPE,
            scope=ScopeInclude(empty_means_all=True),
            depends_on=(_SERVICE_DESK_IDS,),
        ),
    ] = None
    request_type_names: Annotated[
        list[str] | None,
        FieldPolicy(FieldClass.SCOPE, scope=ScopeInclude(empty_means_all=True)),
    ] = None
    # Internal agent notes are excluded by default to prevent accidental
    # disclosure of private agent comments into broadly searchable indexes.
    include_internal_comments: Annotated[bool, FieldPolicy(FieldClass.BEHAVIOR)] = False
    comment_email_blacklist: Annotated[
        list[str] | None, FieldPolicy(FieldClass.BEHAVIOR)
    ] = None
    batch_size: Annotated[int, FieldPolicy(FieldClass.COSMETIC)] = INDEX_BATCH_SIZE

    @field_validator(
        _SERVICE_DESK_IDS,
        _PROJECT_KEYS,
        "request_type_names",
        "comment_email_blacklist",
        mode="before",
    )
    @classmethod
    def _normalize_str_list(cls, value: Any) -> Any:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return value
        cleaned = sorted({entry.strip() for entry in value if entry.strip()})
        return cleaned or None


def _set_direction(old_items: set[str], new_items: set[str]) -> ScopeDirection:
    if old_items == new_items:
        return ScopeDirection.NONE
    if old_items < new_items:
        return ScopeDirection.WIDEN
    if new_items < old_items:
        return ScopeDirection.NARROW
    return ScopeDirection.BOTH


def _combine_directions(a: ScopeDirection, b: ScopeDirection) -> ScopeDirection:
    if a == ScopeDirection.NONE:
        return b
    if b == ScopeDirection.NONE or a == b:
        return a
    return ScopeDirection.BOTH


def _desk_scope_direction(
    old: JiraServiceManagementConnectorConfig,
    new: JiraServiceManagementConnectorConfig,
) -> ScopeDirection:
    """Classify the combined (service_desk_ids, project_keys) desk scope change."""
    old_ids = set(old.service_desk_ids or [])
    new_ids = set(new.service_desk_ids or [])
    old_keys = {k.upper() for k in (old.project_keys or [])}
    new_keys = {k.upper() for k in (new.project_keys or [])}

    old_all = not old_ids and not old_keys
    new_all = not new_ids and not new_keys

    if old_all and new_all:
        return ScopeDirection.NONE
    if old_all and not new_all:
        return ScopeDirection.NARROW
    if not old_all and new_all:
        return ScopeDirection.WIDEN

    return _combine_directions(
        _set_direction(old_ids, new_ids),
        _set_direction(old_keys, new_keys),
    )


def jira_service_management_planning_rule(
    old: JiraServiceManagementConnectorConfig,
    new: JiraServiceManagementConnectorConfig,
) -> ConnectorChangeOverride:
    direction = _desk_scope_direction(old, new)
    return ConnectorChangeOverride(
        scope_directions={
            _SERVICE_DESK_IDS: direction,
            _PROJECT_KEYS: direction,
        }
    )
