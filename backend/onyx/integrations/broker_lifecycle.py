"""Reconcile committed connections with the broker's idempotent grant operations."""

from datetime import timedelta
from time import monotonic

from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.integration_connection import (
    claimable_broker_grant,
    finish_broker_grant__no_commit,
    reject_broker_activation__no_commit,
)
from onyx.integrations import broker_client
from onyx.integrations.broker_config import CLIENT
from onyx.integrations.connection_models import SIGN_IN_EXPIRED_REASON
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _process_one(connection_id: int | None = None) -> bool:
    if CLIENT is None:
        return False
    with get_session_with_current_tenant() as db_session:
        row = claimable_broker_grant(db_session, connection_id)
        if row is None:
            return False
        grant, release = row
        owner_id = grant.connection_id
        record_id = grant.id
        grant_id = grant.grant_id.get_value(apply_mask=False)
        # A crashed worker loses its claim automatically. Never hold a connection
        # lock while contacting the broker.
        grant.retry_at = func.now() + timedelta(seconds=45)
        db_session.commit()

    try:
        if release:
            broker_client.release(CLIENT, grant_id)
        else:
            broker_client.activate(CLIENT, grant_id)
    except (broker_client.BrokerRejected, broker_client.PaidAccessRequired):
        if not release and owner_id is not None:
            with get_session_with_current_tenant() as db_session:
                reject_broker_activation__no_commit(
                    db_session, record_id, owner_id, SIGN_IN_EXPIRED_REASON
                )
                db_session.commit()
        else:
            logger.warning("Broker release deferred for row %s", record_id)
    except broker_client.BrokerUnavailable:
        logger.warning("Broker grant reconciliation deferred for row %s", record_id)
    else:
        with get_session_with_current_tenant() as db_session:
            finish_broker_grant__no_commit(db_session, record_id, release=release)
            db_session.commit()
    return True


def confirm(connection_id: int) -> None:
    """Attempt activation after commit. Beat recovers interrupted confirmations."""
    try:
        _process_one(connection_id)
    except SQLAlchemyError:
        logger.warning("Broker activation deferred for connection %s", connection_id)


def reconcile() -> None:
    deadline = monotonic() + 20
    while monotonic() < deadline and _process_one():
        pass
