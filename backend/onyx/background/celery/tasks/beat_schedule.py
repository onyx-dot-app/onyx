import copy
from datetime import timedelta
from typing import Any

from celery.schedules import crontab

from onyx.configs.app_configs import (
    AUTO_LLM_CONFIG_URL,
    DISABLE_TELEMETRY,
    DISABLE_VECTOR_DB,
    SCHEDULED_EVAL_DATASET_NAMES,
    TABULAR_RECHUNK_ENABLED,
)
from onyx.configs.constants import (
    ONYX_CLOUD_CELERY_TASK_PREFIX,
    OnyxCeleryPriority,
    OnyxCeleryQueues,
    OnyxCeleryTask,
)
from onyx.configs.sandbox_configs import CONTAINER_HARNESS_ENABLED
from onyx.document_index.opensearch.constants import (
    RESOURCE_CHECK_INTERVAL_SECONDS,
)
from onyx.microvm.configs import SANDBOX_FC_NODE_DEMAND_ENABLED
from onyx.utils.fleet_telemetry import COLLECTION_INTERVAL_SECONDS
from onyx.utils.variable_functionality import is_ee_available
from shared_configs.configs import AUTO_LLM_UPDATE_INTERVAL_SECONDS, MULTI_TENANT

# choosing 15 minutes because it roughly gives us enough time to process many tasks
# we might be able to reduce this greatly if we can run a unified
# loop across all tenants rather than tasks per tenant

# we set expires because it isn't necessary to queue up these tasks
# it's only important that they run relatively regularly
BEAT_EXPIRES_DEFAULT = 15 * 60  # 15 minutes (in seconds)

# Under the re-chunk interval: the tick resumes from a stored cursor, so one
# that waited longer than that has no value.
TABULAR_RECHUNK_EXPIRES = 4 * 60  # 4 minutes (in seconds)

# hack to slow down task dispatch in the cloud until
# we have a better implementation (backpressure, etc)
# Note that DynamicTenantScheduler can adjust the runtime value for this via Redis
CLOUD_BEAT_MULTIPLIER_DEFAULT = 8.0
CLOUD_DOC_PERMISSION_SYNC_MULTIPLIER_DEFAULT = 1.0

beat_task_templates: list[dict] = [
    {
        "name": "check-for-memory-dreaming",
        "task": OnyxCeleryTask.CHECK_FOR_MEMORY_DREAMING,
        # Hourly; the task runs the dreams once a day. Cloud multiplies each
        # interval, so a daily entry would dream only every few days.
        "schedule": timedelta(hours=1),
        "options": {
            "queue": OnyxCeleryQueues.MEMORY_DREAMING,
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        "name": "cleanup-oauth-provider-grants",
        "task": OnyxCeleryTask.CLEANUP_OAUTH_PROVIDER_GRANTS,
        "schedule": timedelta(days=1),
        "options": {
            "queue": OnyxCeleryQueues.PRIMARY,
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-unwritten-api-actions",
        "task": OnyxCeleryTask.CHECK_FOR_UNWRITTEN_API_ACTIONS,
        "schedule": timedelta(minutes=5),
        "options": {
            "queue": OnyxCeleryQueues.PRIMARY,
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-user-file-processing",
        "task": OnyxCeleryTask.CHECK_FOR_USER_FILE_PROCESSING,
        "schedule": timedelta(seconds=20),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
        },
    },
    {
        "name": "check-for-incognito-file-cleanup",
        "task": OnyxCeleryTask.CHECK_FOR_INCOGNITO_FILE_CLEANUP,
        "schedule": timedelta(minutes=10),
        "options": {
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-user-file-project-sync",
        "task": OnyxCeleryTask.CHECK_FOR_USER_FILE_PROJECT_SYNC,
        "schedule": timedelta(seconds=20),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
        },
    },
    {
        "name": "check-for-user-file-delete",
        "task": OnyxCeleryTask.CHECK_FOR_USER_FILE_DELETE,
        "schedule": timedelta(seconds=20),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
        },
    },
    {
        "name": "check-for-chat-artifact-indexing",
        "task": OnyxCeleryTask.CHECK_FOR_CHAT_ARTIFACT_INDEXING,
        "schedule": timedelta(seconds=20),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
        },
    },
    {
        "name": "check-for-indexing",
        "task": OnyxCeleryTask.CHECK_FOR_INDEXING,
        "schedule": timedelta(seconds=15),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-port",
        "task": OnyxCeleryTask.CHECK_FOR_PORT,
        "schedule": timedelta(seconds=30),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
            # Intentionally gated (skip_gated defaults True): don't run the port's
            # expensive re-embed for non-paying tenants; it pauses and self-heals on un-gate.
            "work_gated": True,
        },
    },
    {
        "name": "check-for-old-index-reclaim",
        "task": OnyxCeleryTask.CHECK_FOR_OLD_INDEX_RECLAIM,
        "schedule": timedelta(minutes=30),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
            # Run on gated tenants too — freeing our storage matters most for non-paying
            # tenants. Safe because the PAST + is_active_port_backfill_source gates only
            # reclaim an index once its reindex has truly completed (a gated tenant's
            # deferred reindex never swaps / never drains, so it's never fetched).
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-checkpoint-cleanup",
        "task": OnyxCeleryTask.CHECK_FOR_CHECKPOINT_CLEANUP,
        "schedule": timedelta(hours=1),
        "options": {
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            # Run on gated tenants too — they may still have stale checkpoints to clean.
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-staged-connector-file-cleanup",
        "task": OnyxCeleryTask.CHECK_FOR_STAGED_CONNECTOR_FILE_CLEANUP,
        "schedule": timedelta(hours=1),
        "options": {
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            # Gated tenants may still hold staged uploads to delete.
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        # Runs monthly (x8 in cloud, with the beat multiplier) because it rarely
        # has work. It selects by age, so the cadence does not decide what is stale.
        "name": "cleanup-stale-draft-credentials",
        "task": OnyxCeleryTask.CLEANUP_STALE_DRAFT_CREDENTIALS,
        "schedule": timedelta(days=30),
        "options": {
            "queue": OnyxCeleryQueues.PRIMARY,
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        # Daily: the retention window selects by age, so the cadence only bounds
        # how far past the window a run can live.
        "name": "cleanup-old-capability-check-runs",
        "task": OnyxCeleryTask.CLEANUP_OLD_CAPABILITY_CHECK_RUNS,
        "schedule": timedelta(days=1),
        "options": {
            "queue": OnyxCeleryQueues.PRIMARY,
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        # Hourly: each run handles one batch, and a page is due by the day.
        "name": "check-for-unused-hosted-pages",
        "task": OnyxCeleryTask.CHECK_FOR_UNUSED_HOSTED_PAGES,
        "schedule": timedelta(hours=1),
        "options": {
            "queue": OnyxCeleryQueues.PRIMARY,
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-stale-capability-runs",
        "task": OnyxCeleryTask.CHECK_FOR_STALE_CAPABILITY_RUNS,
        "schedule": timedelta(minutes=10),
        "options": {
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            # Gated tenants may still hold dead RUNNING marks to retire.
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-scheduled-capability-checks",
        "task": OnyxCeleryTask.CHECK_FOR_SCHEDULED_CAPABILITY_CHECKS,
        "schedule": timedelta(minutes=5),
        "options": {
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-index-attempt-cleanup",
        "task": OnyxCeleryTask.CHECK_FOR_INDEX_ATTEMPT_CLEANUP,
        "schedule": timedelta(minutes=30),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
            # Run on gated tenants too — they may still have stale index attempts.
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-connector-deletion",
        "task": OnyxCeleryTask.CHECK_FOR_CONNECTOR_DELETION,
        "schedule": timedelta(seconds=20),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
            # Gated tenants may still have connectors awaiting deletion.
            "skip_gated": False,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-vespa-sync",
        "task": OnyxCeleryTask.CHECK_FOR_VESPA_SYNC_TASK,
        "schedule": timedelta(seconds=20),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-pruning",
        "task": OnyxCeleryTask.CHECK_FOR_PRUNING,
        "schedule": timedelta(seconds=20),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": BEAT_EXPIRES_DEFAULT,
            "work_gated": True,
        },
    },
    {
        "name": "check-for-hierarchy-fetching",
        "task": OnyxCeleryTask.CHECK_FOR_HIERARCHY_FETCHING,
        "schedule": timedelta(hours=1),  # Check hourly, but only fetch once per day
        "options": {
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
        },
    },
    # Scheduled tasks (per-tenant dispatcher + stuck-run sweeper).
    # Both are lightweight DB-only coordination tasks and run on the
    # primary queue. The dedicated `scheduled_tasks` worker is reserved
    # for the long-running executor (`run_scheduled_task`); routing the
    # dispatcher there would let a saturated executor pool stall dispatch.
    {
        "name": "dispatch-due-scheduled-tasks",
        "task": OnyxCeleryTask.SCHEDULED_TASKS_DISPATCH_DUE,
        # 30 s is the spec's contract: 60 s is too coarse for a minute-
        # cadence cron schedule; 15 s would over-load the FOR UPDATE
        # SKIP LOCKED path for tenants with no due tasks.
        "schedule": timedelta(seconds=30),
        "options": {
            "priority": OnyxCeleryPriority.MEDIUM,
            # Drop redundant ticks aggressively; if a tick is more than
            # ~2 schedules behind, the next one supersedes it.
            "expires": 60,
            "queue": OnyxCeleryQueues.PRIMARY,
        },
    },
    # Keeps GitHub plugin marketplaces current; each sync is the same one a
    # user's "Sync now" sends.
    {
        "name": "sync-due-marketplaces",
        "task": OnyxCeleryTask.SYNC_DUE_MARKETPLACES,
        "schedule": timedelta(hours=1),
        "options": {
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            # The worker that runs the marketplace syncs registers it.
            "queue": OnyxCeleryQueues.SANDBOX,
        },
    },
    {
        "name": "cleanup-stuck-scheduled-runs",
        "task": OnyxCeleryTask.SCHEDULED_TASKS_CLEANUP_STUCK,
        "schedule": timedelta(hours=1),
        "options": {
            "priority": OnyxCeleryPriority.LOW,
            "expires": 60 * 60,
            "queue": OnyxCeleryQueues.PRIMARY,
        },
    },
]

# These tasks live in the Enterprise Edition code, so only a build that ships it
# can run them.
if is_ee_available():
    beat_task_templates.extend(
        [
            {
                "name": "check-for-doc-permissions-sync",
                "task": OnyxCeleryTask.CHECK_FOR_DOC_PERMISSIONS_SYNC,
                "schedule": timedelta(seconds=30),
                "options": {
                    "priority": OnyxCeleryPriority.MEDIUM,
                    "expires": BEAT_EXPIRES_DEFAULT,
                    "work_gated": True,
                },
            },
            {
                "name": "check-for-external-group-sync",
                "task": OnyxCeleryTask.CHECK_FOR_EXTERNAL_GROUP_SYNC,
                "schedule": timedelta(seconds=20),
                "options": {
                    "priority": OnyxCeleryPriority.MEDIUM,
                    "expires": BEAT_EXPIRES_DEFAULT,
                    "work_gated": True,
                },
            },
        ]
    )

if AUTO_LLM_CONFIG_URL:
    beat_task_templates.append(
        {
            "name": "check-for-auto-llm-update",
            "task": OnyxCeleryTask.CHECK_FOR_AUTO_LLM_UPDATE,
            "schedule": timedelta(seconds=AUTO_LLM_UPDATE_INTERVAL_SECONDS),
            "options": {
                "priority": OnyxCeleryPriority.LOW,
                "expires": BEAT_EXPIRES_DEFAULT,
            },
        }
    )

if SCHEDULED_EVAL_DATASET_NAMES:
    beat_task_templates.append(
        {
            "name": "scheduled-eval-pipeline",
            "task": OnyxCeleryTask.SCHEDULED_EVAL_TASK,
            "schedule": crontab(
                hour=0,
                minute=0,
                day_of_week=0,
            ),
            "options": {
                "priority": OnyxCeleryPriority.LOW,
                "expires": BEAT_EXPIRES_DEFAULT,
            },
        }
    )

if not DISABLE_TELEMETRY:
    beat_task_templates.append(
        {
            "name": "collect-fleet-telemetry",
            "task": OnyxCeleryTask.COLLECT_FLEET_TELEMETRY,
            "schedule": timedelta(seconds=COLLECTION_INTERVAL_SECONDS),
            "options": {
                "priority": OnyxCeleryPriority.LOW,
                "expires": COLLECTION_INTERVAL_SECONDS,
                "queue": OnyxCeleryQueues.MONITORING,
            },
        }
    )

beat_task_templates.append(
    {
        "name": "backfill-cc-pair-ids",
        "task": OnyxCeleryTask.BACKFILL_CC_PAIR_IDS_TASK,
        "schedule": timedelta(minutes=5),
        "options": {
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
            "queue": OnyxCeleryQueues.INDEX_RECLAIM,
        },
    }
)

# Gated here as well as in the task body, which would still cost one message
# per tenant every 5 minutes.
if TABULAR_RECHUNK_ENABLED:
    beat_task_templates.append(
        {
            "name": "tabular-rechunk",
            "task": OnyxCeleryTask.TABULAR_RECHUNK_TASK,
            "schedule": timedelta(minutes=5),
            "options": {
                # Level with a first-time index. The pool has no preemption, so
                # a lower tier is starved while a crawl keeps the queue busy.
                "priority": OnyxCeleryPriority.HIGH,
                "expires": TABULAR_RECHUNK_EXPIRES,
                "queue": OnyxCeleryQueues.DOCPROCESSING,
            },
        }
    )
_VECTOR_DB_BEAT_TASK_NAMES: set[str] = {
    "tabular-rechunk",
    "check-for-indexing",
    "check-for-port",
    "check-for-old-index-reclaim",
    "check-for-connector-deletion",
    "check-for-vespa-sync",
    "check-for-pruning",
    "check-for-hierarchy-fetching",
    "check-for-checkpoint-cleanup",
    "check-for-index-attempt-cleanup",
    "check-for-doc-permissions-sync",
    "check-for-external-group-sync",
    "backfill-cc-pair-ids",
    "check-for-chat-artifact-indexing",
}

if DISABLE_VECTOR_DB:
    beat_task_templates = [
        t for t in beat_task_templates if t["name"] not in _VECTOR_DB_BEAT_TASK_NAMES
    ]


def make_cloud_generator_task(task: dict[str, Any]) -> dict[str, Any]:
    cloud_task: dict[str, Any] = {}

    task_schedule: timedelta = task["schedule"]
    cloud_task["schedule"] = task_schedule
    cloud_task["options"] = {}
    cloud_task["options"]["priority"] = OnyxCeleryPriority.HIGHEST
    cloud_task["options"]["expires"] = BEAT_EXPIRES_DEFAULT

    cloud_task["name"] = f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_{task['name']}"
    cloud_task["task"] = OnyxCeleryTask.CLOUD_BEAT_TASK_GENERATOR
    cloud_task["kwargs"] = {}
    cloud_task["kwargs"]["task_name"] = task["task"]

    optional_fields = ["queue", "priority", "expires", "skip_gated", "work_gated"]
    for field in optional_fields:
        if field in task["options"]:
            cloud_task["kwargs"][field] = task["options"][field]

    return cloud_task


# tasks that only run in the cloud and are system wide
# the name attribute must start with ONYX_CLOUD_CELERY_TASK_PREFIX = "cloud" to be seen
# by the DynamicTenantScheduler as system wide task and not a per tenant task
beat_cloud_tasks: list[dict] = [
    {
        "name": f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_cleanup-oauth-provider-clients",
        "task": OnyxCeleryTask.CLEANUP_OAUTH_PROVIDER_CLIENTS,
        "schedule": timedelta(days=1),
        "options": {
            "queue": OnyxCeleryQueues.PRIMARY,
            "priority": OnyxCeleryPriority.LOW,
            "expires": BEAT_EXPIRES_DEFAULT,
        },
    },
    {
        "name": f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_monitor-alembic",
        "task": OnyxCeleryTask.CLOUD_MONITOR_ALEMBIC,
        "schedule": timedelta(hours=1),
        "options": {
            "queue": OnyxCeleryQueues.MONITORING,
            "priority": OnyxCeleryPriority.HIGH,
            "expires": BEAT_EXPIRES_DEFAULT,
        },
    },
    {
        "name": f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_monitor-celery-queues",
        "task": OnyxCeleryTask.CLOUD_MONITOR_CELERY_QUEUES,
        "schedule": timedelta(seconds=30),
        "options": {
            "queue": OnyxCeleryQueues.MONITORING,
            "priority": OnyxCeleryPriority.HIGH,
            "expires": BEAT_EXPIRES_DEFAULT,
        },
    },
    {
        "name": f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_check-available-tenants",
        "task": OnyxCeleryTask.CLOUD_CHECK_AVAILABLE_TENANTS,
        "schedule": timedelta(minutes=2),
        "options": {
            "queue": OnyxCeleryQueues.MONITORING,
            "priority": OnyxCeleryPriority.HIGH,
            "expires": BEAT_EXPIRES_DEFAULT,
        },
    },
    {
        "name": f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_monitor-celery-pidbox",
        "task": OnyxCeleryTask.CLOUD_MONITOR_CELERY_PIDBOX,
        "schedule": timedelta(hours=4),
        "options": {
            "queue": OnyxCeleryQueues.MONITORING,
            "priority": OnyxCeleryPriority.HIGH,
            "expires": BEAT_EXPIRES_DEFAULT,
        },
    },
]

# tasks that only run self hosted
tasks_to_schedule: list[dict] = []
if not MULTI_TENANT:
    tasks_to_schedule.extend(
        [
            {
                "name": "cleanup-oauth-provider-clients",
                "task": OnyxCeleryTask.CLEANUP_OAUTH_PROVIDER_CLIENTS,
                "schedule": timedelta(days=1),
                "options": {
                    "queue": OnyxCeleryQueues.PRIMARY,
                    "priority": OnyxCeleryPriority.LOW,
                    "expires": BEAT_EXPIRES_DEFAULT,
                },
            },
            {
                "name": "monitor-celery-queues",
                "task": OnyxCeleryTask.MONITOR_CELERY_QUEUES,
                "schedule": timedelta(seconds=10),
                "options": {
                    "priority": OnyxCeleryPriority.MEDIUM,
                    "expires": BEAT_EXPIRES_DEFAULT,
                    "queue": OnyxCeleryQueues.MONITORING,
                },
            },
            {
                "name": "monitor-process-memory",
                "task": OnyxCeleryTask.MONITOR_PROCESS_MEMORY,
                "schedule": timedelta(minutes=5),
                "options": {
                    "priority": OnyxCeleryPriority.LOW,
                    "expires": BEAT_EXPIRES_DEFAULT,
                    "queue": OnyxCeleryQueues.MONITORING,
                },
            },
            {
                "name": "celery-beat-heartbeat",
                "task": OnyxCeleryTask.CELERY_BEAT_HEARTBEAT,
                "schedule": timedelta(minutes=1),
                "options": {
                    "priority": OnyxCeleryPriority.HIGHEST,
                    "expires": BEAT_EXPIRES_DEFAULT,
                    "queue": OnyxCeleryQueues.PRIMARY,
                },
            },
        ]
    )

    # `skip_gated` and `work_gated` are cloud-only hints consumed by
    # `cloud_beat_task_generator`. Strip them before extending the self-hosted
    # schedule so they don't leak into apply_async as unrecognised options on
    # every fired task message.
    for _template in beat_task_templates:
        _self_hosted_template = copy.deepcopy(_template)
        _self_hosted_template["options"].pop("skip_gated", None)
        _self_hosted_template["options"].pop("work_gated", None)
        tasks_to_schedule.append(_self_hosted_template)


if CONTAINER_HARNESS_ENABLED:
    _harness_sweep_interval = timedelta(minutes=10)
    _harness_sweep_task: dict[str, Any] = {
        "name": f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_sweep-harness-containers"
        if MULTI_TENANT
        else "sweep-harness-containers",
        "task": OnyxCeleryTask.SWEEP_HARNESS_CONTAINERS,
        "schedule": _harness_sweep_interval,
        "options": {
            "queue": OnyxCeleryQueues.SANDBOX,
            "priority": OnyxCeleryPriority.LOW,
            "expires": int(_harness_sweep_interval.total_seconds()),
        },
    }
    if MULTI_TENANT:
        beat_cloud_tasks.append(_harness_sweep_task)
    else:
        tasks_to_schedule.append(_harness_sweep_task)


if SANDBOX_FC_NODE_DEMAND_ENABLED:
    _node_demand_interval = timedelta(seconds=30)
    _node_demand_task: dict[str, Any] = {
        "name": f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_scale-sandbox-fc-node-demand"
        if MULTI_TENANT
        else "scale-sandbox-fc-node-demand",
        "task": OnyxCeleryTask.SCALE_SANDBOX_FC_NODE_DEMAND,
        "schedule": _node_demand_interval,
        "options": {
            "queue": OnyxCeleryQueues.SANDBOX,
            "priority": OnyxCeleryPriority.MEDIUM,
            "expires": int(_node_demand_interval.total_seconds()),
        },
    }
    if MULTI_TENANT:
        beat_cloud_tasks.append(_node_demand_task)
    else:
        tasks_to_schedule.append(_node_demand_task)


if not DISABLE_VECTOR_DB:
    # Cluster-wide in cloud; never fan this probe out to each tenant.
    _resource_health_task: dict[str, Any] = {
        "name": f"{ONYX_CLOUD_CELERY_TASK_PREFIX}_monitor-opensearch-resources"
        if MULTI_TENANT
        else "monitor-opensearch-resources",
        "task": OnyxCeleryTask.MONITOR_OPENSEARCH_RESOURCES,
        "schedule": timedelta(seconds=RESOURCE_CHECK_INTERVAL_SECONDS),
        "options": {
            "queue": OnyxCeleryQueues.MONITORING,
            "priority": OnyxCeleryPriority.LOW,
            "expires": RESOURCE_CHECK_INTERVAL_SECONDS,
        },
    }
    if MULTI_TENANT:
        beat_cloud_tasks.append(_resource_health_task)
    else:
        tasks_to_schedule.append(_resource_health_task)


def generate_cloud_tasks(
    beat_tasks: list[dict], beat_templates: list[dict], beat_multiplier: float
) -> list[dict[str, Any]]:
    """
    beat_tasks: system wide tasks that can be sent as is
    beat_templates: task templates that will be transformed into per tenant tasks via
    the cloud_beat_task_generator
    beat_multiplier: a multiplier that can be applied on top of the task schedule
    to speed up or slow down the task generation rate. useful in production.

    Returns a list of cloud tasks, which consists of incoming tasks + tasks generated
    from incoming templates.
    """

    if beat_multiplier <= 0:
        raise ValueError("beat_multiplier must be positive!")

    cloud_tasks: list[dict] = []

    for beat_template in beat_templates:
        cloud_task = make_cloud_generator_task(beat_template)
        cloud_tasks.append(cloud_task)

    for cloud_task in cloud_tasks:
        cloud_task["schedule"] = cloud_task["schedule"] * beat_multiplier

    cloud_tasks.extend(copy.deepcopy(beat_tasks))
    return cloud_tasks


def get_cloud_tasks_to_schedule(beat_multiplier: float) -> list[dict[str, Any]]:
    return generate_cloud_tasks(beat_cloud_tasks, beat_task_templates, beat_multiplier)


def get_tasks_to_schedule() -> list[dict[str, Any]]:
    return tasks_to_schedule
