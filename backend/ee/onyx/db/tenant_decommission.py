"""Queries and DDL for deleting a Cloud tenant's data plane records.

The Celery decommission task and the manual scripts in
`backend/scripts/tenant_cleanup` share these.
"""

from datetime import datetime

import psycopg2.errors
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.exc import ProgrammingError

from onyx.configs.constants import MessageType
from onyx.db.engine.shard_registry import get_engine_for_shard, get_shard_specs
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.engine.tenant_utils import validate_tenant_id
from onyx.db.models import BuildSession, ChatMessage, SearchSettings
from onyx.utils.logger import setup_logger

logger = setup_logger()

# A wedged lock holder fails the drop instead of blocking the worker.
_DROP_SCHEMA_LOCK_TIMEOUT = "10s"


class TenantActivity(BaseModel):
    last_chat_message_at: datetime | None
    last_craft_activity_at: datetime | None

    @property
    def last_activity_at(self) -> datetime | None:
        return max(
            (
                activity_at
                for activity_at in (
                    self.last_chat_message_at,
                    self.last_craft_activity_at,
                )
                if activity_at is not None
            ),
            default=None,
        )


def get_tenant_activity(tenant_id: str) -> TenantActivity | None:
    """The tenant's latest user chat message and Craft session, or None when the
    tenant has no schema.

    Schema presence is read from the catalog. Postgres raises UndefinedTable for a
    missing schema and for a missing table in a live schema, so an error cannot
    tell the two apart.
    """
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        schema_exists = db_session.execute(
            text("SELECT 1 FROM pg_namespace WHERE nspname = :schema"),
            {"schema": tenant_id},
        ).first()
        if schema_exists is None:
            return None

        last_chat_message_at = db_session.scalar(
            select(func.max(ChatMessage.time_sent)).where(
                ChatMessage.message_type == MessageType.USER
            )
        )

        # build_session can be absent on old schemas. Any other failure is a real
        # error and must not read as "no Craft activity".
        try:
            last_craft_activity_at = db_session.scalar(
                select(func.max(BuildSession.last_activity_at))
            )
        except ProgrammingError as e:
            if not isinstance(e.orig, psycopg2.errors.UndefinedTable):
                raise
            db_session.rollback()
            last_craft_activity_at = None

    return TenantActivity(
        last_chat_message_at=last_chat_message_at,
        last_craft_activity_at=last_craft_activity_at,
    )


def get_tenant_index_names(tenant_id: str) -> list[str]:
    """Every search index name in the tenant's search settings: current,
    future and past. Read this before the schema is dropped."""
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        index_names = db_session.scalars(
            select(SearchSettings.index_name).distinct()
        ).all()
    return sorted(index_names)


def drop_tenant_schema_on_all_shards(tenant_id: str) -> list[str]:
    """Drop the tenant's schema on every shard and return the shards that had it.

    Every shard is checked, not only the one the catalog names: a tenant that is
    moving between shards has a schema on two of them. A drop that waits longer
    than `_DROP_SCHEMA_LOCK_TIMEOUT` for a lock raises, and the caller retries.
    """
    # The schema name is put into the DDL text, so validate it first.
    if not validate_tenant_id(tenant_id):
        raise ValueError(f"Invalid tenant_id format: {tenant_id}")

    dropped_from: list[str] = []
    for shard_name in sorted(get_shard_specs()):
        with get_engine_for_shard(shard_name).connect() as connection:
            with connection.begin():
                schema_exists = connection.execute(
                    text("SELECT 1 FROM pg_namespace WHERE nspname = :schema"),
                    {"schema": tenant_id},
                ).first()
                if schema_exists is None:
                    continue
                connection.execute(
                    text(f"SET LOCAL lock_timeout = '{_DROP_SCHEMA_LOCK_TIMEOUT}'")
                )
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{tenant_id}" CASCADE'))
        dropped_from.append(shard_name)
        logger.info("Dropped schema %s on shard %s", tenant_id, shard_name)
    return dropped_from
