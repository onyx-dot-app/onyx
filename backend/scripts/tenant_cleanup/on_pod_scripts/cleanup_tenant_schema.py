#!/usr/bin/env python3
"""
Script to drop a tenant's PostgreSQL schema.
Designed to be run on a heavy worker pod.

Usage:
    python cleanup_tenant_schema.py <tenant_id>
"""

import json
import sys

from sqlalchemy import text

from onyx.db.engine.shard_registry import get_engine_for_shard, get_shard_specs
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_shared_schema
from onyx.db.engine.tenant_utils import validate_tenant_id
from onyx.db.tenant_shard import clear_tenant_placement


def drop_data_plane_schema(tenant_id: str) -> dict[str, str]:
    """Drop the PostgreSQL schema for the given tenant."""
    print(f"Dropping data plane schema for tenant: {tenant_id}", file=sys.stderr)

    # A schema name cannot be bound as a parameter, so it is interpolated into DDL
    # below. Validate before touching any database: this argument arrives from a
    # human on the command line, and the drop now runs against every shard.
    if not validate_tenant_id(tenant_id):
        message = f"Invalid tenant_id format: {tenant_id}"
        print(message, file=sys.stderr)
        return {"status": "error", "message": message}

    SqlEngine.init_engine(pool_size=5, max_overflow=2)

    try:
        dropped_from: list[str] = []
        for shard_name in sorted(get_shard_specs()):
            with get_engine_for_shard(shard_name).connect() as connection:
                with connection.begin():
                    check_schema_query = text("""
                        SELECT nspname
                        FROM pg_namespace
                        WHERE nspname = :schema_name
                    """)

                    if (
                        connection.execute(
                            check_schema_query, {"schema_name": tenant_id}
                        ).fetchone()
                        is None
                    ):
                        continue

                    connection.execute(
                        text(f'DROP SCHEMA IF EXISTS "{tenant_id}" CASCADE')
                    )
                    dropped_from.append(shard_name)
                    print(
                        f"Dropped schema {tenant_id} from shard {shard_name}",
                        file=sys.stderr,
                    )

        with get_session_with_shared_schema() as session:
            delete_mapping_query = text("""
                DELETE FROM public.user_tenant_mapping
                WHERE tenant_id = :tenant_id
                """)
            session.execute(delete_mapping_query, {"tenant_id": tenant_id})
            session.commit()

        clear_tenant_placement(tenant_id)
        print(f"Successfully deleted tenant mapping for: {tenant_id}", file=sys.stderr)

        if not dropped_from:
            return {
                "status": "not_found",
                "message": f"Schema {tenant_id} exists on no shard; cleared catalog rows",
            }
        return {
            "status": "success",
            "message": f"Dropped schema {tenant_id} from: {', '.join(dropped_from)}",
        }

    except Exception as e:
        print(f"Failed to drop schema for tenant {tenant_id}: {e}", file=sys.stderr)
        return {"status": "error", "message": str(e)}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python cleanup_tenant_schema.py <tenant_id>", file=sys.stderr)
        sys.exit(1)

    tenant_id = sys.argv[1]

    result = drop_data_plane_schema(tenant_id)

    print(json.dumps(result))

    if result["status"] == "error":
        sys.exit(1)
