from sqlalchemy import ColumnElement, and_, delete, desc, func, select, update
from sqlalchemy.orm import InstrumentedAttribute, Session

from onyx.db.enums import SyncStatus, SyncType
from onyx.db.models import SyncRecord
from onyx.utils.logger import setup_logger

logger = setup_logger()


def insert_sync_record(
    db_session: Session,
    entity_id: int,
    sync_type: SyncType,
) -> SyncRecord:
    """Insert a new sync record into the database, cancelling any existing in-progress records.

    Args:
        db_session: The database session to use
        entity_id: The ID of the entity being synced (document set ID, user group ID, etc.)
        sync_type: The type of sync operation
    """
    existing_in_progress_sync_record = fetch_latest_sync_record(
        db_session, entity_id, sync_type, sync_status=SyncStatus.IN_PROGRESS
    )

    if existing_in_progress_sync_record is not None:
        logger.info(
            "Cancelling existing in-progress sync record %s for entity_id=%s sync_type=%s",
            existing_in_progress_sync_record.id,
            entity_id,
            sync_type,
        )
        mark_sync_records_as_cancelled(db_session, entity_id, sync_type)

    return _create_sync_record(db_session, entity_id, sync_type)


def mark_sync_records_as_cancelled(
    db_session: Session,
    entity_id: int | None,
    sync_type: SyncType,
) -> None:
    stmt = (
        update(SyncRecord)
        .where(
            and_(
                SyncRecord.entity_id == entity_id,
                SyncRecord.sync_type == sync_type,
                SyncRecord.sync_status == SyncStatus.IN_PROGRESS,
            )
        )
        .values(sync_status=SyncStatus.CANCELED, sync_end_time=func.now())
    )
    db_session.execute(stmt)
    db_session.commit()


def delete_sync_record(db_session: Session, sync_record_id: int) -> None:
    db_session.execute(delete(SyncRecord).where(SyncRecord.id == sync_record_id))
    db_session.commit()


def _create_sync_record(
    db_session: Session,
    entity_id: int | None,
    sync_type: SyncType,
) -> SyncRecord:
    """Create and insert a new sync record into the database."""
    sync_record = SyncRecord(
        entity_id=entity_id,
        sync_type=sync_type,
        sync_status=SyncStatus.IN_PROGRESS,
        num_docs_synced=0,
        sync_start_time=func.clock_timestamp(),
    )
    db_session.add(sync_record)
    db_session.commit()

    return sync_record


def fetch_latest_sync_record(
    db_session: Session,
    entity_id: int,
    sync_type: SyncType,
    sync_status: SyncStatus | None = None,
) -> SyncRecord | None:
    """Fetch the most recent sync record for a given entity ID and status.

    Args:
        db_session: The database session to use
        entity_id: The ID of the entity to fetch sync record for
        sync_type: The type of sync operation
    """
    stmt = (
        select(SyncRecord)
        .where(
            and_(
                SyncRecord.entity_id == entity_id,
                SyncRecord.sync_type == sync_type,
            )
        )
        .order_by(desc(SyncRecord.sync_start_time))
        .limit(1)
    )

    if sync_status is not None:
        stmt = stmt.where(SyncRecord.sync_status == sync_status)

    result = db_session.execute(stmt)
    return result.scalar_one_or_none()


def record_sync_record_error(
    db_session: Session,
    entity_id: int,
    sync_type: SyncType,
    error_message: str,
    finish: bool,
) -> None:
    """Stores why the latest sync of the entity failed. ``finish`` also ends it
    as FAILED, for a sync nothing else finalizes."""
    sync_record = fetch_latest_sync_record(db_session, entity_id, sync_type)
    if sync_record is None:
        return
    sync_record.error_message = error_message
    if finish:
        sync_record.sync_status = SyncStatus.FAILED
        sync_record.sync_end_time = func.now()
    db_session.commit()


def update_sync_record_status(
    db_session: Session,
    entity_id: int,
    sync_type: SyncType,
    sync_status: SyncStatus,
    num_docs_synced: int | None = None,
    num_docs_failed: int | None = None,
) -> None:
    """Update the status of a sync record.

    Args:
        db_session: The database session to use
        entity_id: The ID of the entity being synced
        sync_type: The type of sync operation
        sync_status: The new status to set
        num_docs_synced: Optional number of documents synced to update
        num_docs_failed: Optional number of documents that failed to sync
    """
    sync_record = fetch_latest_sync_record(db_session, entity_id, sync_type)
    if sync_record is None:
        logger.warning(
            "No sync record found for entity_id=%s sync_type=%s — skipping status update. This typically means the record was never created (insert_sync_record failed silently) or was cleaned up.",
            entity_id,
            sync_type,
        )
        return

    sync_record.sync_status = sync_status
    if num_docs_synced is not None:
        sync_record.num_docs_synced = num_docs_synced
    if num_docs_failed is not None:
        sync_record.num_docs_failed = num_docs_failed

    if sync_status.is_terminal():
        sync_record.sync_end_time = func.now()

    db_session.commit()


def has_running_sync_record(
    entity_id: InstrumentedAttribute[int], sync_type: SyncType
) -> ColumnElement[bool]:
    """A filter for the rows whose ``entity_id`` has a sync record in progress."""
    return (
        select(SyncRecord.id)
        .where(
            SyncRecord.entity_id == entity_id,
            SyncRecord.sync_type == sync_type,
            SyncRecord.sync_status == SyncStatus.IN_PROGRESS,
        )
        .exists()
    )


def cleanup_sync_records(
    db_session: Session, entity_id: int, sync_type: SyncType
) -> None:
    """Cleanup sync records for a given entity ID and sync type by marking them as failed."""
    stmt = (
        update(SyncRecord)
        .where(SyncRecord.entity_id == entity_id)
        .where(SyncRecord.sync_type == sync_type)
        .where(SyncRecord.sync_status == SyncStatus.IN_PROGRESS)
        .values(sync_status=SyncStatus.CANCELED, sync_end_time=func.now())
    )
    db_session.execute(stmt)
    db_session.commit()


def fail_in_progress_sync_records(
    db_session: Session,
    sync_type: SyncType,
    error_message: str,
    *,
    entity_id: int | None = None,
) -> list[int]:
    """Ends every running sync record of the type (one entity, or all when
    ``entity_id`` is None) as FAILED with the reason. Returns the ids it ended."""
    stmt = (
        update(SyncRecord)
        .where(SyncRecord.sync_type == sync_type)
        .where(SyncRecord.sync_status == SyncStatus.IN_PROGRESS)
        .values(
            sync_status=SyncStatus.FAILED,
            sync_end_time=func.now(),
            error_message=error_message,
        )
        .returning(SyncRecord.id)
    )
    if entity_id is not None:
        stmt = stmt.where(SyncRecord.entity_id == entity_id)
    failed_ids = list(db_session.execute(stmt).scalars())
    db_session.commit()
    return failed_ids


def delete_in_progress_sync_records__no_commit(
    db_session: Session, sync_type: SyncType, entity_id: int
) -> list[int]:
    """Deletes the entity's running sync records of the type. Returns their ids."""
    deleted_ids = list(
        db_session.execute(
            delete(SyncRecord)
            .where(SyncRecord.sync_type == sync_type)
            .where(SyncRecord.sync_status == SyncStatus.IN_PROGRESS)
            .where(SyncRecord.entity_id == entity_id)
            .returning(SyncRecord.id)
        ).scalars()
    )
    return deleted_ids
