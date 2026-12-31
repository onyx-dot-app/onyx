"""Queries and writes for personal index templates and their user pairs.

A template is a connector with pairing_mode PER_USER. Each connected user has
one user pair (role USER, access type PERSONAL) on it. Read-only helpers that
other areas need are in onyx/db/personal_index.py.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from onyx.access.personal_index_gate import mark_personal_index_recheck_needed
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.db.document import indexed_document_counts_by_cc_pair_id
from onyx.db.enums import (
    AccessType,
    CCPairRole,
    ConnectorCredentialPairStatus,
    PairingMode,
)
from onyx.db.models import (
    Connector,
    Connector__ConnectGroup,
    ConnectorCredentialPair,
    User,
    UserGroup,
)


class TemplateChildRow(BaseModel):
    cc_pair_id: int
    user_email: str | None
    status: ConnectorCredentialPairStatus
    last_successful_index_time: datetime | None
    docs_indexed: int
    in_repeated_error_state: bool


class TemplatePairCounts(BaseModel):
    connected_count: int = 0
    error_count: int = 0


def insert_template__no_commit(
    db_session: Session,
    *,
    name: str,
    source: DocumentSource,
    input_type: InputType,
    connector_specific_config: dict[str, Any],
    integration_id: int,
    refresh_freq: int | None,
    prune_freq: int | None,
    indexing_start: datetime | None,
    connect_enabled: bool,
    connect_public: bool,
    relist_freq: int | None = None,
) -> Connector:
    """Adds the template row and flushes it.

    Raises:
        ValueError: A frequency is below its minimum.
    """
    if relist_freq is not None and relist_freq < 60:
        raise ValueError("relist_freq must be greater than or equal to 1 minute.")
    connector = Connector(
        name=name,
        source=source,
        input_type=input_type,
        connector_specific_config=connector_specific_config,
        refresh_freq=refresh_freq,
        prune_freq=prune_freq,
        indexing_start=indexing_start,
        pairing_mode=PairingMode.PER_USER,
        integration_id=integration_id,
        connect_enabled=connect_enabled,
        connect_public=connect_public,
        relist_freq=relist_freq,
    )
    connector.validate_refresh_freq()
    connector.validate_prune_freq()
    db_session.add(connector)
    db_session.flush()
    return connector


def fetch_templates(db_session: Session) -> list[Connector]:
    """Every template that an admin has not deleted, ordered by ID."""
    return list(
        db_session.scalars(
            select(Connector)
            .where(
                Connector.pairing_mode == PairingMode.PER_USER,
                Connector.deleting_at.is_(None),
            )
            .order_by(Connector.id)
        )
    )


def fetch_connect_group_ids(db_session: Session, connector_id: int) -> list[int]:
    return list(
        db_session.scalars(
            select(Connector__ConnectGroup.user_group_id)
            .where(Connector__ConnectGroup.connector_id == connector_id)
            .order_by(Connector__ConnectGroup.user_group_id)
        )
    )


def fetch_existing_user_group_ids(
    db_session: Session, group_ids: Sequence[int]
) -> set[int]:
    if not group_ids:
        return set()
    return set(
        db_session.scalars(select(UserGroup.id).where(UserGroup.id.in_(group_ids)))
    )


def set_connect_groups__no_commit(
    db_session: Session, connector_id: int, group_ids: Sequence[int]
) -> None:
    """Replaces the groups whose members may connect the template."""
    db_session.execute(
        delete(Connector__ConnectGroup).where(
            Connector__ConnectGroup.connector_id == connector_id
        )
    )
    db_session.add_all(
        Connector__ConnectGroup(connector_id=connector_id, user_group_id=group_id)
        for group_id in sorted(set(group_ids))
    )


def fetch_template_children(
    db_session: Session, connector_id: int
) -> list[TemplateChildRow]:
    """The template's user pairs, DELETING ones too, ordered by pair ID."""
    rows = db_session.execute(
        select(ConnectorCredentialPair, User.email)  # ty: ignore[no-matching-overload]
        .outerjoin(User, User.id == ConnectorCredentialPair.creator_id)
        .where(
            ConnectorCredentialPair.connector_id == connector_id,
            ConnectorCredentialPair.role == CCPairRole.USER,
        )
        .order_by(ConnectorCredentialPair.id)
    ).all()
    docs_indexed = indexed_document_counts_by_cc_pair_id(
        db_session, [cc_pair for cc_pair, _ in rows]
    )
    return [
        TemplateChildRow(
            cc_pair_id=cc_pair.id,
            user_email=email,
            status=cc_pair.status,
            last_successful_index_time=cc_pair.last_successful_index_time,
            docs_indexed=docs_indexed[cc_pair.id],
            in_repeated_error_state=cc_pair.in_repeated_error_state,
        )
        for cc_pair, email in rows
    ]


def count_template_pairs(
    db_session: Session, connector_ids: Sequence[int]
) -> dict[int, TemplatePairCounts]:
    """Live user pairs per template, and how many of them are in an error
    state (INVALID, or repeated index errors)."""
    if not connector_ids:
        return {}
    in_error = (
        ConnectorCredentialPair.status == ConnectorCredentialPairStatus.INVALID
    ) | ConnectorCredentialPair.in_repeated_error_state
    rows = db_session.execute(
        select(
            ConnectorCredentialPair.connector_id,
            func.count(),
            func.count().filter(in_error),
        )
        .where(
            ConnectorCredentialPair.connector_id.in_(connector_ids),
            ConnectorCredentialPair.role == CCPairRole.USER,
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING,
        )
        .group_by(ConnectorCredentialPair.connector_id)
    ).all()
    return {
        connector_id: TemplatePairCounts(connected_count=connected, error_count=errors)
        for connector_id, connected, errors in rows
    }


def template_has_pairs(db_session: Session, connector_id: int) -> bool:
    """True when any pair, DELETING ones too, is on the connector."""
    return (
        db_session.scalar(
            select(
                select(ConnectorCredentialPair.id)
                .where(ConnectorCredentialPair.connector_id == connector_id)
                .exists()
            )
        )
        is True
    )


def insert_user_pair__no_commit(
    db_session: Session,
    *,
    connector_id: int,
    credential_id: int,
    user_id: UUID,
    name: str,
) -> ConnectorCredentialPair:
    """Adds the user pair and flushes it. The partial unique indexes refuse a
    second live pair for the same user or credential."""
    mark_personal_index_recheck_needed()
    cc_pair = ConnectorCredentialPair(
        connector_id=connector_id,
        credential_id=credential_id,
        creator_id=user_id,
        name=name,
        status=ConnectorCredentialPairStatus.SCHEDULED,
        access_type=AccessType.PERSONAL,
        role=CCPairRole.USER,
    )
    db_session.add(cc_pair)
    db_session.flush()
    return cc_pair


def insert_content_pair__no_commit(
    db_session: Session,
    *,
    connector_id: int,
    credential_id: int,
    admin_user_id: UUID,
    name: str,
) -> ConnectorCredentialPair:
    """Adds the template's content pair and flushes it: PERSONAL (the role
    CHECK), role CONTENT, so it grants no one. The partial unique index
    refuses a second live content pair."""
    mark_personal_index_recheck_needed()
    cc_pair = ConnectorCredentialPair(
        connector_id=connector_id,
        credential_id=credential_id,
        creator_id=admin_user_id,
        name=name,
        status=ConnectorCredentialPairStatus.SCHEDULED,
        access_type=AccessType.PERSONAL,
        role=CCPairRole.CONTENT,
    )
    db_session.add(cc_pair)
    db_session.flush()
    return cc_pair


def delete_template_row__no_commit(db_session: Session, connector: Connector) -> None:
    """Deletes a template that has no pairs. Its document set links and
    connect groups cascade. The caller marks the linked document sets first
    (``mark_template_document_sets_dirty__no_commit``)."""
    db_session.delete(connector)


def fetch_all_template_ids(db_session: Session) -> list[int]:
    """Every template, also one that is being deleted, ordered by ID."""
    return list(
        db_session.scalars(
            select(Connector.id)
            .where(Connector.pairing_mode == PairingMode.PER_USER)
            .order_by(Connector.id)
        )
    )


def fetch_live_personal_index_pair_ids(db_session: Session) -> list[int]:
    """Every pair of the personal index (role other than STANDARD) that is
    not DELETING, ordered by ID."""
    return list(
        db_session.scalars(
            select(ConnectorCredentialPair.id)
            .where(
                ConnectorCredentialPair.role != CCPairRole.STANDARD,
                ConnectorCredentialPair.status
                != ConnectorCredentialPairStatus.DELETING,
            )
            .order_by(ConnectorCredentialPair.id)
        )
    )
