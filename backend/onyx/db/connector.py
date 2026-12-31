from datetime import datetime, timezone
from typing import Any

from sqlalchemy import exists, select, update
from sqlalchemy.orm import Session

from onyx.access.personal_index_gate import mark_personal_index_recheck_needed
from onyx.configs.app_configs import DEFAULT_PRUNING_FREQ
from onyx.configs.constants import DocumentSource
from onyx.connectors.event_inbox.source_registry import webhook_source_for
from onyx.connectors.event_inbox.sources import load_event_sources
from onyx.connectors.models import InputType
from onyx.db.enums import (
    CCPairRole,
    ConnectorCredentialPairStatus,
    IndexingMode,
    PairingMode,
)
from onyx.db.models import (
    Connector,
    ConnectorCredentialPair,
    DocumentByConnectorCredentialPair,
    FederatedConnector,
    User,
)
from onyx.server.documents.models import ConnectorBase, ObjectCreationIdResponse
from onyx.utils.logger import setup_logger

logger = setup_logger()


def check_federated_connectors_exist(db_session: Session) -> bool:
    stmt = select(exists(FederatedConnector))
    result = db_session.execute(stmt)
    return result.scalar() or False


def check_connectors_exist(db_session: Session) -> bool:
    # Connector 0 is created on server startup as a default for ingestion
    # it will always exist and we don't need to count it for this
    stmt = select(exists(Connector).where(Connector.id > 0))
    result = db_session.execute(stmt)
    return result.scalar() or False


def check_user_files_exist(db_session: Session) -> bool:
    """Check if any user files exist in the system.

    This is used to determine if the search tool should be available
    when there are no regular connectors but there are user files
    (User Knowledge mode).
    """
    from onyx.db.enums import UserFileStatus
    from onyx.db.models import UserFile

    stmt = select(exists(UserFile).where(UserFile.status == UserFileStatus.COMPLETED))
    result = db_session.execute(stmt)
    return result.scalar() or False


def fetch_connectors(
    db_session: Session,
    sources: list[DocumentSource] | None = None,
    input_types: list[InputType] | None = None,
) -> list[Connector]:
    stmt = select(Connector)
    if sources is not None:
        stmt = stmt.where(Connector.source.in_(sources))
    if input_types is not None:
        stmt = stmt.where(Connector.input_type.in_(input_types))
    results = db_session.scalars(stmt)
    return list(results.all())


def connector_by_name_source_exists(
    connector_name: str, source: DocumentSource, db_session: Session
) -> bool:
    stmt = select(Connector).where(
        Connector.name == connector_name, Connector.source == source
    )
    result = db_session.execute(stmt)
    connector = result.scalar_one_or_none()
    return connector is not None


def fetch_connector_by_id(connector_id: int, db_session: Session) -> Connector | None:
    stmt = select(Connector).where(Connector.id == connector_id)
    result = db_session.execute(stmt)
    connector = result.scalar_one_or_none()
    return connector


def delete_connector_if_unpaired(db_session: Session, connector_id: int) -> bool:
    """Remove a connector nobody has paired, inside the caller's transaction.
    The row lock makes a pair being inserted concurrently either show up here
    or wait behind the delete and fail on the missing connector. Returns
    whether the row is gone."""
    connector = db_session.execute(
        select(Connector).where(Connector.id == connector_id).with_for_update()
    ).scalar_one_or_none()
    if connector is None:
        return True
    paired = db_session.scalar(
        select(exists().where(ConnectorCredentialPair.connector_id == connector_id))
    )
    if paired:
        return False
    db_session.delete(connector)
    return True


def discard_connector_if_unpaired(db_session: Session, connector_id: int) -> bool:
    """The cleanup behind a failed creation validation: it runs in its own
    transaction and never raises, because the caller is inside an exception
    handler whose validation error is what the user needs to see."""
    try:
        with db_session.begin():
            return delete_connector_if_unpaired(db_session, connector_id)
    except Exception:
        logger.exception(
            "Left connector %s behind after a failed validation", connector_id
        )
        db_session.rollback()
        return False


def create_connector(
    db_session: Session,
    connector_data: ConnectorBase,
) -> ObjectCreationIdResponse:
    if connector_by_name_source_exists(
        connector_data.name, connector_data.source, db_session
    ):
        raise ValueError(
            "Connector by this name already exists, duplicate naming not allowed."
        )

    _settle_event_input_type(connector_data)

    connector = Connector(
        name=connector_data.name,
        source=connector_data.source,
        input_type=connector_data.input_type,
        connector_specific_config=connector_data.connector_specific_config,
        refresh_freq=connector_data.refresh_freq,
        indexing_start=connector_data.indexing_start,
        # Omitted takes the default; an explicit null never prunes.
        prune_freq=(
            connector_data.prune_freq
            if "prune_freq" in connector_data.model_fields_set
            else DEFAULT_PRUNING_FREQ
        ),
        check_freq=connector_data.check_freq,
        search_time_check=connector_data.search_time_check,
        integration_id=connector_data.integration_id,
    )
    connector.validate_prune_freq()
    connector.validate_check_freq()
    if connector.search_time_check:
        mark_personal_index_recheck_needed()
    db_session.add(connector)
    db_session.commit()

    return ObjectCreationIdResponse(id=connector.id)


def _settle_event_input_type(connector_data: ConnectorBase) -> None:
    """A source with a webhook spec is always EVENT: as `poll` it would never
    drain its queue. Decided here so every route that writes a connector
    agrees."""
    load_event_sources()
    if webhook_source_for(connector_data.source) is None:
        return
    if connector_data.input_type != InputType.EVENT:
        logger.info(
            "Storing %s connector %r as %s, not the requested %s",
            connector_data.source.value,
            connector_data.name,
            InputType.EVENT.value,
            connector_data.input_type.value,
        )
    connector_data.input_type = InputType.EVENT


def update_connector(
    connector_id: int,
    connector_data: ConnectorBase,
    db_session: Session,
) -> Connector | None:
    connector = fetch_connector_by_id(connector_id, db_session)
    if connector is None:
        return None

    if connector_data.name != connector.name and connector_by_name_source_exists(
        connector_data.name, connector_data.source, db_session
    ):
        raise ValueError(
            "Connector by this name already exists, duplicate naming not allowed."
        )

    _settle_event_input_type(connector_data)

    connector.name = connector_data.name
    connector.source = connector_data.source
    connector.input_type = connector_data.input_type
    connector.connector_specific_config = connector_data.connector_specific_config
    connector.refresh_freq = connector_data.refresh_freq
    # As check_freq: omitted keeps the schedule, an explicit null clears it
    # (the connector then never prunes).
    if "prune_freq" in connector_data.model_fields_set:
        connector.prune_freq = connector_data.prune_freq
        connector.validate_prune_freq()
    # Omitted keeps the schedule (Terraform's upsert never sends it), an explicit null clears it.
    if "check_freq" in connector_data.model_fields_set:
        connector.check_freq = connector_data.check_freq
        connector.validate_check_freq()

    db_session.commit()
    return connector


def set_connector_check_frequency(
    db_session: Session, connector: Connector, seconds: int | None
) -> None:
    """Schedules the connector's checks every ``seconds``, or None for on request only. Commits."""
    connector.check_freq = seconds
    connector.validate_check_freq()
    db_session.commit()


def fetch_connector_names_for_integration(
    db_session: Session, integration_id: int
) -> list[str]:
    """The connectors on the integration: personal index templates (deleted
    ones too: their row stays until their last pair is gone) and SYNC
    connectors that check access at search time."""
    return list(
        db_session.scalars(
            select(Connector.name)
            .where(Connector.integration_id == integration_id)
            .order_by(Connector.id)
        )
    )


def write_template_settings__no_commit(
    connector: Connector,
    *,
    connector_specific_config: dict[str, Any],
    indexing_start: datetime | None,
    name: str,
    refresh_freq: int | None,
    prune_freq: int | None,
    check_freq: int | None,
) -> None:
    """Writes an edited template. Every user pair reads these values from the
    one connector row.

    Raises:
        ValueError: A frequency is below its minimum.
    """
    connector.name = name
    connector.connector_specific_config = connector_specific_config
    connector.indexing_start = (
        indexing_start.astimezone(timezone.utc).replace(tzinfo=None)
        if indexing_start is not None
        else None
    )
    connector.refresh_freq = refresh_freq
    connector.prune_freq = prune_freq
    connector.check_freq = check_freq
    connector.validate_refresh_freq()
    connector.validate_prune_freq()
    connector.validate_check_freq()


def fetch_template(
    db_session: Session, connector_id: int, *, for_update: bool = False
) -> Connector | None:
    """The template, also when an admin deleted it. None when the connector
    does not exist or is not a template. ``for_update`` row-locks it: connect,
    template delete and settings changes take this lock, so a delete never
    misses a pair that a connect creates."""
    stmt = select(Connector).where(
        Connector.id == connector_id,
        Connector.pairing_mode == PairingMode.PER_USER,
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db_session.scalars(stmt).one_or_none()


def fetch_live_template_pairs(
    db_session: Session, connector_id: int
) -> list[ConnectorCredentialPair]:
    """The template's live pairs (user pairs and the stack B content pair):
    ACTIVE pairs that are not in an error state first, the most recently
    indexed first. A template edit validates on the first few, so one user's
    broken sign-in rarely decides it, and fans its follow-up work out to all
    of them: the content pair fetches the content a config change affects."""
    healthy_first = (
        (ConnectorCredentialPair.status == ConnectorCredentialPairStatus.ACTIVE)
        & ~ConnectorCredentialPair.in_repeated_error_state
    ).desc()
    return list(
        db_session.scalars(
            select(ConnectorCredentialPair)
            .where(
                ConnectorCredentialPair.connector_id == connector_id,
                ConnectorCredentialPair.role.in_([CCPairRole.USER, CCPairRole.CONTENT]),
                ConnectorCredentialPair.status
                != ConnectorCredentialPairStatus.DELETING,
            )
            .order_by(
                healthy_first,
                ConnectorCredentialPair.last_successful_index_time.desc().nulls_last(),
                ConnectorCredentialPair.id,
            )
        )
    )


def rename_template_user_pairs__no_commit(
    db_session: Session, connector_id: int, template_name: str
) -> None:
    """Names each live user pair after the template and its user, and the
    content pair after the template. A DELETING pair keeps its name: the
    edit does not lock it, and the deletion task holds its row."""
    rows = db_session.execute(
        select(ConnectorCredentialPair, User.email)  # ty: ignore[no-matching-overload]
        .outerjoin(User, User.id == ConnectorCredentialPair.creator_id)
        .where(
            ConnectorCredentialPair.connector_id == connector_id,
            ConnectorCredentialPair.role.in_([CCPairRole.USER, CCPairRole.CONTENT]),
            ConnectorCredentialPair.status != ConnectorCredentialPairStatus.DELETING,
        )
    ).all()
    for cc_pair, email in rows:
        cc_pair.name = (
            content_pair_name(template_name)
            if cc_pair.role == CCPairRole.CONTENT
            else user_pair_name(template_name, email)
        )


def user_pair_name(template_name: str, user_email: str | None) -> str:
    return f"{template_name} ({user_email})" if user_email else template_name


def content_pair_name(template_name: str) -> str:
    return f"{template_name} (content)"


def delete_connector_row__no_commit(db_session: Session, connector: Connector) -> None:
    """Marks the connector for deletion and nothing else. The caller has
    already removed what depends on it."""
    db_session.delete(connector)


def get_connector_credential_ids(
    connector_id: int,
    db_session: Session,
) -> list[int]:
    connector = fetch_connector_by_id(connector_id, db_session)
    if connector is None:
        raise ValueError(f"Connector by id {connector_id} does not exist")

    return [association.credential.id for association in connector.credentials]


_INTERNAL_ONLY_SOURCES = {
    DocumentSource.INGESTION_API,
    DocumentSource.CRAFT_FILE,
}


def fetch_unique_document_sources(
    db_session: Session, *, include_ingestion_api: bool = False
) -> list[DocumentSource]:
    distinct_sources = db_session.query(Connector.source).distinct().all()

    sources = [
        source[0]
        for source in distinct_sources
        if source[0] not in _INTERNAL_ONLY_SOURCES
    ]
    # The default Ingestion API connector always exists, so list its source
    # only once documents were pushed to an Ingestion API connector.
    if include_ingestion_api and db_session.scalar(
        select(
            exists().where(
                DocumentByConnectorCredentialPair.connector_id == Connector.id,
                Connector.source == DocumentSource.INGESTION_API,
            )
        )
    ):
        sources.append(DocumentSource.INGESTION_API)

    return sources


def create_initial_default_connector(db_session: Session) -> None:
    default_connector_id = 0
    default_connector = fetch_connector_by_id(default_connector_id, db_session)
    if default_connector is not None:
        if (
            default_connector.source != DocumentSource.INGESTION_API
            or default_connector.input_type != InputType.LOAD_STATE
            or default_connector.refresh_freq is not None
            or default_connector.name != "Ingestion API"
            or default_connector.connector_specific_config != {}
            or default_connector.prune_freq is not None
        ):
            logger.warning(
                "Default connector does not have expected values. Updating to proper state."
            )
            # Ensure default connector has correct values
            default_connector.source = DocumentSource.INGESTION_API
            default_connector.input_type = InputType.LOAD_STATE
            default_connector.refresh_freq = None
            default_connector.name = "Ingestion API"
            default_connector.connector_specific_config = {}
            default_connector.prune_freq = None
            db_session.commit()
        return

    connector = Connector(
        id=default_connector_id,
        name="Ingestion API",
        source=DocumentSource.INGESTION_API,
        input_type=InputType.LOAD_STATE,
        connector_specific_config={},
        refresh_freq=None,
        prune_freq=None,
    )
    db_session.add(connector)
    db_session.commit()


def mark_ccpair_as_pruned(
    cc_pair_id: int,
    db_session: Session,
    served_prune_request_at: datetime | None,
) -> None:
    """Records a successful prune. Clears the pair's prune request only when
    the prune was dispatched for that request, so a newer one stays."""
    stmt = select(ConnectorCredentialPair).where(
        ConnectorCredentialPair.id == cc_pair_id
    )
    cc_pair = db_session.scalar(stmt)
    if cc_pair is None:
        raise ValueError(f"No cc_pair with ID: {cc_pair_id}")

    cc_pair.last_pruned = datetime.now(timezone.utc)
    if served_prune_request_at is not None:
        db_session.execute(
            update(ConnectorCredentialPair)
            .where(
                ConnectorCredentialPair.id == cc_pair_id,
                ConnectorCredentialPair.prune_requested_at == served_prune_request_at,
            )
            .values(prune_requested_at=None)
        )
    db_session.commit()


def mark_cc_pair_as_hierarchy_fetched(db_session: Session, cc_pair_id: int) -> None:
    stmt = select(ConnectorCredentialPair).where(
        ConnectorCredentialPair.id == cc_pair_id
    )
    cc_pair = db_session.scalar(stmt)
    if cc_pair is None:
        raise ValueError(f"No cc_pair with ID: {cc_pair_id}")

    cc_pair.last_time_hierarchy_fetch = datetime.now(timezone.utc)
    db_session.commit()


def mark_cc_pair_as_permissions_synced(
    db_session: Session, cc_pair_id: int, start_time: datetime | None
) -> None:
    stmt = select(ConnectorCredentialPair).where(
        ConnectorCredentialPair.id == cc_pair_id
    )
    cc_pair = db_session.scalar(stmt)
    if cc_pair is None:
        raise ValueError(f"No cc_pair with ID: {cc_pair_id}")

    cc_pair.last_time_perm_sync = start_time
    db_session.commit()


def mark_cc_pair_as_external_group_synced(db_session: Session, cc_pair_id: int) -> None:
    stmt = select(ConnectorCredentialPair).where(
        ConnectorCredentialPair.id == cc_pair_id
    )
    cc_pair = db_session.scalar(stmt)
    if cc_pair is None:
        raise ValueError(f"No cc_pair with ID: {cc_pair_id}")

    # The sync time can be marked after it ran because all group syncs
    # are run in full, not polling for changes.
    # If this changes, we need to update this function.
    cc_pair.last_time_external_group_sync = datetime.now(timezone.utc)
    db_session.commit()


def mark_ccpair_with_indexing_trigger(
    cc_pair_id: int, indexing_mode: IndexingMode | None, db_session: Session
) -> None:
    """indexing_mode sets a field which will be picked up by a background task
    to trigger indexing. Set to None to disable the trigger."""
    try:
        cc_pair = db_session.execute(
            select(ConnectorCredentialPair)
            .where(ConnectorCredentialPair.id == cc_pair_id)
            .with_for_update()
        ).scalar_one()

        if cc_pair is None:
            raise ValueError(f"No cc_pair with ID: {cc_pair_id}")

        cc_pair.indexing_trigger = indexing_mode
        db_session.commit()
    except Exception:
        db_session.rollback()
        raise
