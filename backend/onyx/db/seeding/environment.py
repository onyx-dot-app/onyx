"""Allow development data only on a local, single-tenant database."""

import os

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from onyx.configs.app_configs import (
    DEV_MODE,
    POSTGRES_DB,
    POSTGRES_HOST,
    POSTGRES_PORT,
    POSTGRES_USER,
)
from onyx.db.engine.sql_engine import SYNC_DB_API, build_connection_string
from shared_configs.configs import MULTI_TENANT


def _matches_local_destination() -> bool:
    # SQLAlchemy query parameters can override the host and port checked by ODS.
    try:
        url = make_url(
            build_connection_string(
                db_api=SYNC_DB_API,
                user=POSTGRES_USER,
                host=POSTGRES_HOST,
                port=POSTGRES_PORT,
                db=POSTGRES_DB,
            )
        )
        return (
            not url.query
            and url.host == POSTGRES_HOST
            and url.port == int(POSTGRES_PORT)
            and url.database == POSTGRES_DB
            and url.username == POSTGRES_USER
        )
    except (ArgumentError, ValueError):
        return False


LOCAL_SEEDING = (
    DEV_MODE
    and not MULTI_TENANT
    and POSTGRES_HOST in {"localhost", "127.0.0.1", "::1"}
    # libpq can connect to a different address even with a loopback host.
    and not os.environ.get("PGHOSTADDR")
    and not os.environ.get("PGSERVICE")
    and _matches_local_destination()
)
