#!/usr/bin/env python3
"""
Script to report a tenant's most recent chat query and Craft session.

The cleanup scripts run against a CSV that an earlier analyze pass produced, and that
snapshot can be days old. This lets the cleanup step re-read activity at deletion time,
so a tenant that became active in the meantime is not dropped.

Must be run on a pod with access to the data plane PostgreSQL database.

Usage:
    python check_tenant_activity.py <tenant_id>

Output:
    JSON object with status and the two activity timestamps
"""

import json
import sys

from ee.onyx.db.tenant_decommission import get_tenant_activity
from onyx.db.engine.sql_engine import SqlEngine


def check_tenant_activity(tenant_id: str) -> dict:
    """Return the latest chat and Craft activity for a tenant."""
    print(f"Checking activity for tenant: {tenant_id}", file=sys.stderr)

    activity = get_tenant_activity(tenant_id)
    if activity is None:
        return {"status": "not_found"}

    return {
        "status": "success",
        "last_query_time": (
            activity.last_chat_message_at.isoformat()
            if activity.last_chat_message_at
            else None
        ),
        "last_craft_activity_time": (
            activity.last_craft_activity_at.isoformat()
            if activity.last_craft_activity_at
            else None
        ),
    }


def main() -> None:
    if len(sys.argv) < 2:
        print("tenant_id required", file=sys.stderr)
        sys.exit(1)

    tenant_id = sys.argv[1]
    SqlEngine.init_engine(pool_size=2, max_overflow=0)

    try:
        print(json.dumps(check_tenant_activity(tenant_id)))
    except Exception as e:
        print(f"Failed to check activity for {tenant_id}: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
