"""Listing-only user pairs (personal index, stack B).

A user pair on a template with a content pair never downloads. Its attempt
runs only the source's slim listing with the user's token, and adds the
pair's row for each listed document that the content pair indexed. The
content pair fetches the content one time for every user."""

from sqlalchemy.orm import Session

from onyx.connectors.exceptions import CredentialInvalidError
from onyx.connectors.interfaces import BaseConnector, PermissionRecheckConnector
from onyx.connectors.personal_index.build import (
    class_can_list_only,
    recheck_connector_class,
)
from onyx.db.enums import CCPairRole
from onyx.db.models import Connector, ConnectorCredentialPair
from onyx.db.personal_index import get_content_pair

# Seconds between the listings of a user pair when the template sets no
# relist_freq.
DEFAULT_RELIST_FREQ_S = 24 * 3600


def listing_only_content_pair(
    db_session: Session, cc_pair: ConnectorCredentialPair
) -> ConnectorCredentialPair | None:
    """The template's live content pair when ``cc_pair`` is a user pair that
    lists only; else None."""
    if cc_pair.role != CCPairRole.USER:
        return None
    return get_content_pair(db_session, cc_pair.connector_id)


def relist_freq_s(connector: Connector) -> int:
    return connector.relist_freq or DEFAULT_RELIST_FREQ_S


def second_listing_after_s(connector: Connector) -> int | None:
    """The source class's ``second_listing_after_s``, or None."""
    connector_class = recheck_connector_class(connector.source)
    return None if connector_class is None else connector_class.second_listing_after_s


def connector_can_list_only(connector: BaseConnector) -> bool:
    """The connector can run a listing-only attempt (``class_can_list_only``)."""
    return class_can_list_only(type(connector))


def ensure_listing_workspace(connector: BaseConnector, template: Connector) -> None:
    """Raises CredentialInvalidError when the user's sign-in reads another
    workspace than the template's content credential: the listing would
    match nothing that the content pair indexed. The attempt fails with the
    message, and repeated failures show Reconnect."""
    if template.content_workspace is None or not isinstance(
        connector, PermissionRecheckConnector
    ):
        return
    workspace = connector.personal_index_workspace()
    if workspace is not None and workspace != template.content_workspace:
        raise CredentialInvalidError(
            "This sign-in reads another workspace than the one the template "
            "indexes. Sign in again and choose the template's workspace."
        )
