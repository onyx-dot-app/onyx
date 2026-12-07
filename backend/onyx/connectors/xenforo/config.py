from typing import Annotated

from onyx.connectors.connector_config import ConnectorConfig
from onyx.connectors.field_policy import FieldClass, FieldPolicy, ScopeOpaque


class XenforoConnectorConfig(ConnectorConfig):
    base_url: Annotated[str, FieldPolicy(FieldClass.SCOPE, scope=ScopeOpaque())]
