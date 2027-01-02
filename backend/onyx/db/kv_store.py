"""Row operations for the plain ``key_value_store`` table (``KVStore``).

The cache layer and the transaction handling stay with the callers. For the encrypted
table, see ``onyx.db.encrypted_kv_store``."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from onyx.db.models import KVStore
from onyx.utils.special_types import JSON_ro


def fetch_kv_store_row(db_session: Session, key: str) -> KVStore | None:
    return db_session.query(KVStore).filter_by(key=key).first()


def lock_kv_store_row__no_commit(db_session: Session, key: str) -> KVStore:
    """Lock the row of ``key`` until the transaction ends. Makes an empty row
    when there is none, so two first writers also wait for each other."""
    db_session.execute(
        pg_insert(KVStore)
        .values(key=key)
        .on_conflict_do_nothing(index_elements=[KVStore.key])
    )
    return db_session.execute(
        select(KVStore).where(KVStore.key == key).with_for_update()
    ).scalar_one()


def upsert_kv_store_row__no_commit(
    db_session: Session, key: str, value: JSON_ro
) -> None:
    stmt = pg_insert(KVStore).values(key=key, value=value)
    db_session.execute(
        stmt.on_conflict_do_update(
            index_elements=[KVStore.key],
            set_={"value": stmt.excluded.value, "encrypted_value": None},
        )
    )


def delete_kv_store_row__no_commit(db_session: Session, key: str) -> int:
    """Returns the number of deleted rows."""
    return db_session.query(KVStore).filter_by(key=key).delete()
