"""Listing-only user pairs (personal index, stack B).

A user pair on a template with a content pair never downloads. Its attempt
runs only the source's slim listing with the user's token, and adds the
pair's row for each listed document that the content pair indexed. The
content pair fetches the content one time for every user."""

from sqlalchemy.orm import Session

from onyx.connectors.interfaces import (
    BaseConnector,
    CheckpointedSlimConnector,
    PermissionRecheckConnector,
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


def connector_can_list_only(connector: BaseConnector) -> bool:
    """The connector can run a listing-only attempt: a slim listing with the
    user's token (``supports_listing_only``)."""
    return (
        isinstance(connector, PermissionRecheckConnector)
        and connector.supports_listing_only
        and isinstance(connector, CheckpointedSlimConnector)
    )
