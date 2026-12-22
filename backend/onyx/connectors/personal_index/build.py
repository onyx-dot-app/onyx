"""Builds the re-check connector. Retrieval, revocation and hierarchy use
this one function, so they build the connector the same way."""

from onyx.configs.constants import DocumentSource
from onyx.connectors.factory import (
    ConnectorMissingException,
    build_connector_kwargs,
    identify_connector_class,
)
from onyx.connectors.interfaces import (
    CheckpointedSlimConnector,
    PermissionRecheckConnector,
)
from onyx.connectors.models import InputType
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


def supports_content_credential(source: DocumentSource) -> bool:
    """The source can be a template with an admin content credential (stack
    B): it is eligible, and its user pairs can run a listing-only attempt
    (a slim listing with the user's token, ``supports_listing_only``)."""
    if not is_personal_index_eligible(source):
        return False
    connector_class = identify_connector_class(source)
    return (
        issubclass(connector_class, PermissionRecheckConnector)
        and connector_class.supports_listing_only
        and issubclass(connector_class, CheckpointedSlimConnector)
    )


def requires_content_credential(source: DocumentSource) -> bool:
    """The source's class sets ``requires_content_credential``."""
    try:
        connector_class = identify_connector_class(source)
    except ConnectorMissingException:
        return False
    return (
        issubclass(connector_class, PermissionRecheckConnector)
        and connector_class.requires_content_credential
    )


def reports_workspace(source: DocumentSource) -> bool:
    """The source's class overrides ``personal_index_workspace``."""
    try:
        connector_class = identify_connector_class(source)
    except ConnectorMissingException:
        return False
    return (
        issubclass(connector_class, PermissionRecheckConnector)
        and connector_class.personal_index_workspace
        is not PermissionRecheckConnector.personal_index_workspace
    )
