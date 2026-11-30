"""Sandbox and scheduled-run time constants that more than one file uses.

A constant that only one file uses is defined in that file. Env-tunable values
read their own environment variable here only when they are shared.
"""

import os

# Application-enforced budget of one harness container sweep. Celery thread
# pools ignore time limits.
SANDBOX_CLEANUP_DEADLINE_SECONDS = 6000

# How long a queued scheduled-task run may wait. Celery expires the message
# and the stuck-QUEUED sweepers use the same value. A burst of fires at one
# time drains through the worker pool instead of failing.
SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS = int(
    os.environ.get("SCHEDULED_RUN_QUEUE_RESIDENCY_SECONDS") or 3 * 60 * 60
)

# Shared interval for loops that poll a fast local resource (pod IP, container
# running, resource deletion).
POLL_INTERVAL_SECONDS = 0.5
