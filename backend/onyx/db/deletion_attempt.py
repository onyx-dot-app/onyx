from sqlalchemy.orm import Session

from onyx.db.connector_credential_pair import (
    lock_connector_credential_pair_row,
    set_cc_pair_status__no_commit,
)
from onyx.db.enums import ConnectorCredentialPairStatus
from onyx.db.index_attempt import cancel_indexing_attempts_for_ccpair, get_last_attempt
from onyx.db.models import ConnectorCredentialPair, IndexingStatus
from onyx.db.search_settings import get_current_search_settings
from onyx.redis.redis_connector import RedisConnector


def check_deletion_attempt_is_allowed(
    connector_credential_pair: ConnectorCredentialPair,
    db_session: Session,
    allow_scheduled: bool = False,
) -> str | None:
    """
    To be deletable:
        (1) connector should be paused
        (2) there should be no in-progress/planned index attempts

    Returns an error message if the deletion attempt is not allowed, otherwise None.
    """
    base_error_msg = (
        f"Connector with ID '{connector_credential_pair.connector_id}' and credential ID "
        f"'{connector_credential_pair.credential_id}' is not deletable."
    )

    if connector_credential_pair.status.is_active():
        return base_error_msg + " Connector must be paused."

    connector_id = connector_credential_pair.connector_id
    credential_id = connector_credential_pair.credential_id
    search_settings = get_current_search_settings(db_session)

    last_indexing = get_last_attempt(
        connector_id=connector_id,
        credential_id=credential_id,
        search_settings_id=search_settings.id,
        db_session=db_session,
    )

    if not last_indexing:
        return None

    if last_indexing.status == IndexingStatus.IN_PROGRESS or (
        last_indexing.status == IndexingStatus.NOT_STARTED and not allow_scheduled
    ):
        return (
            base_error_msg
            + " There is an ongoing / planned indexing attempt. "
            + "The indexing attempt must be completed or cancelled before deletion."
        )

    return None


def mark_cc_pair_deleting__no_commit(
    db_session: Session, tenant_id: str, cc_pair_id: int
) -> ConnectorCredentialPair | None:
    """Sets the pair to DELETING and cancels its index attempts. The connector
    deletion beat then deletes the pair. Returns None when the pair does not
    exist. The caller commits, then sends CHECK_FOR_CONNECTOR_DELETION."""
    # Held through the caller's commit, so attempt creation (which takes the
    # same lock) runs before this cancel or sees DELETING.
    cc_pair = lock_connector_credential_pair_row(db_session, cc_pair_id)
    if cc_pair is None:
        return None
    # A new deletion starts its own revoke-and-wait; a retry keeps its wait.
    if cc_pair.status != ConnectorCredentialPairStatus.DELETING:
        RedisConnector(tenant_id, cc_pair_id).stop.clear_timeout()
    cancel_indexing_attempts_for_ccpair(
        cc_pair_id=cc_pair_id, db_session=db_session, include_secondary_index=True
    )
    set_cc_pair_status__no_commit(
        db_session, cc_pair, ConnectorCredentialPairStatus.DELETING
    )
    return cc_pair
