from collections.abc import Callable, Collection
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import and_, delete, select, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from onyx.configs.constants import DocumentSource
from onyx.db.connector_credential_pair import get_connector_credential_pair
from onyx.db.document import fetch_cc_pair_ids_with_unsynced_documents
from onyx.db.enums import AccessType
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    User__UserGroup,
    UserGroup__CCPairDataAccess,
    UserGroup__ConnectorCredentialPair,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _build_user_group_cc_pair_access_clause(user_id: UUID) -> ColumnElement[bool]:
    """True for pairs where the user is in a data-access group. The same rows
    give the group: ACL entries of PRIVATE pairs
    (fetch_user_groups_for_documents).

    NOTE: is imported in onyx.db.connector_credential_pair by
    `fetch_versioned_implementation`. DO NOT REMOVE."""
    return (
        select(1)
        .select_from(User__UserGroup)
        .join(
            UserGroup__CCPairDataAccess,
            and_(
                UserGroup__CCPairDataAccess.user_group_id
                == User__UserGroup.user_group_id,
                UserGroup__CCPairDataAccess.cc_pair_id == ConnectorCredentialPair.id,
            ),
        )
        .where(User__UserGroup.user_id == user_id)
        .correlate(ConnectorCredentialPair)
        .exists()
    )


def _delete_connector_credential_pair_user_groups_relationship__no_commit(
    db_session: Session, connector_id: int, credential_id: int
) -> None:
    cc_pair = get_connector_credential_pair(
        db_session=db_session,
        connector_id=connector_id,
        credential_id=credential_id,
    )
    if cc_pair is None:
        raise ValueError(
            f"ConnectorCredentialPair with connector_id: {connector_id} and credential_id: {credential_id} not found"
        )

    stmt = delete(UserGroup__ConnectorCredentialPair).where(
        UserGroup__ConnectorCredentialPair.cc_pair_id == cc_pair.id,
    )
    db_session.execute(stmt)


def get_all_auto_sync_cc_pairs(
    db_session: Session,
) -> list[ConnectorCredentialPair]:
    return (
        db_session.query(ConnectorCredentialPair)
        .where(
            ConnectorCredentialPair.access_type.in_(AccessType.perm_synced_types()),
        )
        .all()
    )


def get_perm_sync_pending_cc_pair_sources(
    db_session: Session,
) -> dict[int, DocumentSource]:
    """The pairs awaiting their first permission sync, with their sources."""
    return dict(
        db_session.execute(
            select(ConnectorCredentialPair.id, Connector.source)
            .join(ConnectorCredentialPair.connector)
            .where(ConnectorCredentialPair.perm_sync_pending_since.is_not(None))
        )
        .tuples()
        .all()
    )


class PermSyncPendingPair(BaseModel):
    """A pair awaiting its first permission sync, and the syncs its source has."""

    cc_pair_id: int
    needs_doc_sync: bool
    needs_group_sync: bool


def clear_perm_sync_pending__no_commit(
    db_session: Session,
    pending_pairs: Collection[PermSyncPendingPair],
    on_page: Callable[[], object] | None = None,
) -> set[int]:
    """Clears the perm_sync_pending_since of each pair once its permissions are
    in the document index: a doc permission sync that started after the mark
    succeeded, an external group sync after the mark succeeded when
    needs_group_sync, and no indexed document of the pair waits for metadata
    sync. Without needs_doc_sync the mark clears at once: no doc permission
    sync runs for the source, and it checks access after search. Returns the
    ids of the pairs whose mark it cleared.

    `on_page`: see fetch_cc_pair_ids_with_unsynced_documents."""
    pending_since = ConnectorCredentialPair.perm_sync_pending_since
    ready: dict[int, datetime] = {}
    for pair in pending_pairs:
        conditions = [
            ConnectorCredentialPair.id == pair.cc_pair_id,
            pending_since.is_not(None),
        ]
        if pair.needs_doc_sync:
            conditions.append(
                ConnectorCredentialPair.last_time_perm_sync >= pending_since
            )
        if pair.needs_doc_sync and pair.needs_group_sync:
            conditions.append(
                ConnectorCredentialPair.last_time_external_group_sync >= pending_since
            )
        marked_at = db_session.scalar(select(pending_since).where(*conditions))
        if marked_at is not None:
            ready[pair.cc_pair_id] = marked_at

    # After the syncs were read: the documents that they marked are then visible.
    waiting_cc_pair_ids = fetch_cc_pair_ids_with_unsynced_documents(
        db_session,
        [
            pair.cc_pair_id
            for pair in pending_pairs
            if pair.needs_doc_sync and pair.cc_pair_id in ready
        ],
        on_page,
    )
    return {
        cc_pair_id
        for cc_pair_id, marked_at in ready.items()
        if cc_pair_id not in waiting_cc_pair_ids
        and db_session.scalar(
            update(ConnectorCredentialPair)
            .where(
                ConnectorCredentialPair.id == cc_pair_id,
                # An access change during the check sets a new mark, which must stay.
                pending_since == marked_at,
            )
            .values(perm_sync_pending_since=None)
            .returning(ConnectorCredentialPair.id)
        )
        is not None
    }
