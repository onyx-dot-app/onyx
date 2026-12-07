from enum import StrEnum
from typing import Annotated

from onyx.connectors.connector_config import ConnectorConfig
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeInclude


class ZendeskContentType(StrEnum):
    ARTICLES = "articles"
    TICKETS = "tickets"


class ZendeskConnectorConfig(ConnectorConfig):
    content_type: Annotated[
        ZendeskContentType,
        FieldPolicy(FieldClass.SCOPE, scope=ScopeInclude(empty_means_all=False)),
    ] = ZendeskContentType.ARTICLES
    calls_per_minute: Annotated[int | None, FieldPolicy(FieldClass.COSMETIC)] = None
    grant_end_users: Annotated[bool, FieldPolicy(FieldClass.BEHAVIOR)] = False
