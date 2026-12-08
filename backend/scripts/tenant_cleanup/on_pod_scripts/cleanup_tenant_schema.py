#!/usr/bin/env python3
"""
Script to drop a tenant's PostgreSQL schema.
Designed to be run on a heavy worker pod.

Usage:
    python cleanup_tenant_schema.py <tenant_id>
"""

import json
import sys

from ee.onyx.server.tenants.decommission import delete_tenant_data_plane_records
from onyx.db.engine.sql_engine import SqlEngine
from onyx.db.engine.tenant_utils import validate_tenant_id


def drop_data_plane_schema(tenant_id: str) -> dict[str, str]:
    """Drop the tenant's schema on every shard and delete its catalog rows."""
    print(f"Dropping data plane schema for tenant: {tenant_id}", file=sys.stderr)

    # Validate before touching any database: the id comes from the command line.
    if not validate_tenant_id(tenant_id):
        message = f"Invalid tenant_id format: {tenant_id}"
        print(message, file=sys.stderr)
        return {"status": "error", "message": message}

    SqlEngine.init_engine(pool_size=5, max_overflow=2)

    try:
        dropped_from = delete_tenant_data_plane_records(tenant_id)
    except Exception as e:
        print(f"Failed to drop schema for tenant {tenant_id}: {e}", file=sys.stderr)
        return {"status": "error", "message": str(e)}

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


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python cleanup_tenant_schema.py <tenant_id>", file=sys.stderr)
        sys.exit(1)

    tenant_id = sys.argv[1]

    result = drop_data_plane_schema(tenant_id)

    # Output result as JSON to stdout for easy parsing
    print(json.dumps(result))

    # Exit with error code if failed
    if result["status"] == "error":
        sys.exit(1)
