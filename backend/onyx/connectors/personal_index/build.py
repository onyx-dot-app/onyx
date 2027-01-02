"""Builds the re-check connector. Retrieval, revocation and hierarchy use
this one function, so they build the connector the same way. Template
create and edit build it too (``check_template_config``)."""

from typing import Any

from onyx.configs.constants import DocumentSource
from onyx.connectors.factory import (
    ConnectorMissingException,
    build_connector_kwargs,
    identify_connector_class,
)
from onyx.connectors.interfaces import PermissionRecheckConnector
from onyx.connectors.models import InputType
from onyx.connectors.personal_index.models import IntegrationAccessToken
from onyx.connectors.personal_index.token_source import IntegrationTokenSource
from onyx.db.models import Connector


def build_recheck_connector(
    connector: Connector,
    token_source: IntegrationTokenSource,
) -> PermissionRecheckConnector:
    """``connector`` is the template, or the SYNC connector (stack C). Raises
    ValueError when the source's class is not a PermissionRecheckConnector.
    The connector gets no source-API limiter: the re-check has its own time
    budget and must never wait behind an indexing backoff."""
    connector_class = identify_connector_class(connector.source)
    if not issubclass(connector_class, PermissionRecheckConnector):
        raise ValueError(
            f"Source {connector.source} does not implement PermissionRecheckConnector."
        )
    recheck_connector = connector_class(
        **build_connector_kwargs(connector.source, connector.connector_specific_config)
    )
    recheck_connector.set_integration_token_source(token_source)
    return recheck_connector


class _ConfigCheckTokenSource(IntegrationTokenSource):
    """Names the integration for ``check_template_config``. It has no user,
    so it gives no token."""

    def __init__(self, integration_id: int) -> None:
        self._integration_id = integration_id

    @property
    def integration_id(self) -> int:
        return self._integration_id

    def get_access_token(self) -> IntegrationAccessToken:
        raise RuntimeError(
            "Bug: a connector read a token while it took a token source."
        )


def check_template_config(
    source: DocumentSource,
    input_type: InputType | None,
    connector_specific_config: dict[str, Any],
    integration_id: int,
) -> None:
    """Builds the template's connector with the config and the integration,
    as indexing and the re-check do, and makes no source call. A connector
    that refuses the pair of config and integration (for example, an
    instance URL that is not the host of the integration's OAuth URLs)
    raises ConnectorValidationError from ``set_integration_token_source``,
    so a template create or edit refuses it, not the first index.

    Raises:
        ConnectorValidationError: The connector refuses the config with this
            integration.
        ValueError: The config does not build the connector."""
    connector_class = identify_connector_class(source, input_type)
    if not issubclass(connector_class, PermissionRecheckConnector):
        # It takes no token source, so there is nothing to check. Template
        # create refuses such a source (``is_personal_index_eligible``).
        return
    try:
        connector = connector_class(
            **build_connector_kwargs(source, connector_specific_config)
        )
    except TypeError as error:
        raise ValueError(str(error)) from error
    connector.set_integration_token_source(_ConfigCheckTokenSource(integration_id))


def is_personal_index_eligible(
    source: DocumentSource, input_type: InputType | None = None
) -> bool:
    """The source's class (for ``input_type``: EVENT selects the event inbox
    class) implements PermissionRecheckConnector and every reader sees the
    same content for a document."""
    try:
        connector_class = identify_connector_class(source, input_type)
    except ConnectorMissingException:
        return False
    return (
        issubclass(connector_class, PermissionRecheckConnector)
        and connector_class.same_content_for_every_reader
    )
