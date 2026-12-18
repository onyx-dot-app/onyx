"""Local skill and plugin bundles live in the same transaction as their versions."""

import base64

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import KVStore, PluginVersion
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

BUNDLE_PREFIX = "dev/catalog/bundle/"


def read_catalog_bundle(key: str) -> bytes:
    from onyx.db.seeding.chat_history_seeding import LOCAL_SEEDING

    if LOCAL_SEEDING and key.startswith(BUNDLE_PREFIX):
        with get_session_with_current_tenant() as db:
            row = db.get(KVStore, key)
            if row is not None and isinstance(row.value, str):
                return base64.b64decode(row.value, validate=True)
    raise OnyxError(OnyxErrorCode.NOT_FOUND, "Local example bundle not found.")


def delete_catalog_bundles(db: Session, keys: set[str]) -> None:
    from onyx.db.seeding.chat_history_seeding import LOCAL_SEEDING

    if LOCAL_SEEDING:
        db.execute(
            delete(KVStore).where(
                KVStore.key.in_(keys),
                KVStore.key.startswith(BUNDLE_PREFIX),
                ~select(PluginVersion.id)
                .where(PluginVersion.bundle_file_id == KVStore.key)
                .exists(),
            )
        )
