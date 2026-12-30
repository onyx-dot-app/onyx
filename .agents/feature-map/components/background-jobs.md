# Background Jobs (Celery)

> The shared asynchronous machinery: worker apps, queues, the beat schedule,
> tenant context on each task, fences and task conventions. It also owns the
> two flows that remove documents, pruning and connector deletion.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE. EE adds worker and beat entries through the versioned-app
mechanism. Cloud fans per-tenant work out through a generator task.

## Callers

The interface is a set of conventions, not one API: tasks on
`background/celery/apps/app_base.py:TenantAwareTask`, beat templates in
`background/celery/tasks/beat_schedule.py`, queues in
`configs/constants.py:OnyxCeleryQueues`, and the checker, generator and monitor
pattern with a fence.

- **Developers** add periodic tasks, queues, workers and fenced flows (see
  Recipes). A mistake here fails with no error: messages wait in a queue until
  they expire, or a task runs against the default schema. They must keep
  [[#queue-needs-worker]], [[#default-acks-late]], [[#fence-needs-validator]],
  [[#beat-interval-stretched]], [[#cloud-timedelta-schedule]],
  [[#task-kwargs-defaults]] and [[multi-tenancy#celery-task-tenant-kwarg]].
- **Components that run their flows here:** [[indexing-pipeline]],
  [[permission-sync]], [[document-index]], [[file-store-and-user-files]],
  [[connector-capability-checks]] and [[craft-scheduled-tasks]]. They rely on
  the tenant context, the ack mode and the signal handlers, and keep
  [[#idempotent-tasks]] and [[#no-session-across-external-call]].
- **[[cc-pairs-and-creds]]** starts pruning and connector deletion from the
  connector page. Architecture gives the deletion flow.

## Scope

This component owns the worker apps and the versioned stubs that workers start
from, the per-worker configs, the beat schedule and its dynamic tenant
scheduler, `TenantAwareTask`, the signal handlers, and the readiness and
liveness probes. It owns the fence and taskset pattern, `SyncRecord`,
`BackgroundError` and `TaskQueueState`. It owns the pruning and connector
deletion task flows and the shared document cleanup task they use.

The backend AGENTS file lists the workers and their roles, and states the task
rules that are not repeated here: `@shared_task`, `expires=` on every send, and
Celery time limits that do nothing in thread pools.
`configs/constants.py:CELERY_WORKER_QUEUES` is the truth for which worker reads
which queue. Each worker config reads its entry, so supervisord and the dev
launchers pass no `-Q`. The Helm worker templates keep `-Q`, because a chart can
run an older image, and the `celery-queue-consumers` pre-commit hook keeps them
equal to the map.

Its neighbours own:
- [[indexing-pipeline]]: docfetching and docprocessing.
- [[permission-sync]]: doc and group sync, which use a lease row, not a fence.
- [[document-index]]: the metadata sync, the reindex port and the index reclaim.
- [[connectors]]: the slim listing that pruning reads, and its contract.
- [[multi-tenancy]]: the rule that every task carries a tenant.
- [[observability]]: Prometheus metrics and the monitoring tasks.
- [[fleet-telemetry]]: the collection pass that reads job rows.

## Architecture

**Workers.** Each worker is a Celery app in
`background/celery/apps/<name>.py`. Processes start from
`background/celery/versioned_apps/<name>.py`, which loads the EE app when the
build ships EE code (`fetch_versioned_implementation`). Every app sets
`background/celery/apps/app_base.py:TenantAwareTask` as its task class, and all
workers use thread pools.

| Worker | Role |
| --- | --- |
| `primary` | Connector management and deletion, document-index sync, pruning checks, LLM model updates, user file sync |
| `docfetching` | Fetches documents from connectors and sends docprocessing tasks; watchdog for stuck connectors |
| `docconversion` | Turns stub batches from a listing into document batches, then sends docprocessing tasks |
| `docprocessing` | Indexing pipeline: upsert documents to Postgres, chunk, embed through the model server, write chunks to the document index, update metadata |
| `light` | Metadata sync, permissions upsert, checkpoint and index-attempt cleanup |
| `heavy` | Pruning, document permissions sync, external group sync, CSV generation |
| `monitoring` | Health monitoring and metrics collection |
| `user_file_processing` | User file indexing and project sync |
| `scheduled_tasks` | Runs user-scheduled tasks |
| `beat` | Periodic task scheduler (`DynamicTenantScheduler`) |

**Where Celery does not run.** The Helm chart with `vectorDB.enabled` off and
the Lite compose overlay start no Celery. There, a poller in the API server runs
user-file recovery and a few periodic tasks
(`background/periodic_poller.py:start_periodic_poller`). Celery runs with
`DISABLE_VECTOR_DB` only when an operator starts workers with the flag set
([[#vector-db-beat-tasks]]). A worker that is down or a queue that is backed up
shows in the product as a stale "last indexed" or "last synced" time. Queue
depth is in the monitoring ([[observability]]). On a self-hosted EE deployment
the admin Service Status page also lists them
(`ee/onyx/server/service_status/celery_status.py:collect_celery_status`,
cached 30 seconds): `inspect` broadcasts give each live worker's concurrency,
queues, and running and reserved tasks (after `stats`, each call stops when
every worker that answered it has replied); the broker lists give each queue's waiting
count, the oldest `enqueued_at`, and the task names of the first 200 messages
in worker order (highest priority first). A queue with waiting tasks and no reader gets a warning,
unless a worker answered `stats` but not `active_queues` (`queues_known`
false): its queues are then unknown. The
route refuses Cloud and the Postgres cache backend (no broker).

**Beat.** `background/celery/apps/beat.py:DynamicTenantScheduler` generates the
schedule every 60 seconds and replaces it only when it or the multiplier
changed.
- Self-hosted: it adds one entry per template and tenant, with `tenant_id`
  in the kwargs (`background/celery/apps/beat.py:_generate_schedule`).
- Cloud (`MULTI_TENANT`): the per-tenant list is empty. Each template becomes
  one `cloud_beat_task_generator` entry
  (`backend/onyx/background/celery/tasks/beat_schedule.py:make_cloud_generator_task`), which
  sends the real task once per tenant with `tenant_id` set
  (`ee/onyx/background/celery/tasks/cloud/tasks.py:cloud_beat_task_generator`).
  The interval is multiplied by a runtime `beat_multiplier`, so an operator can
  slow every tenant's checks without a deploy ([[#beat-interval-stretched]]).
  Two template options steer the fan-out. `skip_gated` (default true) skips
  gated tenants. `work_gated` (default false) skips tenants with no recent
  activity when tenant work gating is on; such a task reaches an inactive
  tenant only on a full-fanout cycle. Every template skips a tenant in the
  deleting set (`ee/onyx/server/tenants/deleting_tenants.py`) while
  [[multi-tenancy]] deletes its data.
- System-wide cloud tasks (`beat_cloud_tasks`) run once, not per tenant, and
  the multiplier does not stretch them. Their Celery task names start with the
  cloud prefix, so `on_task_postrun` skips its tenant taskset cleanup for them.

**The checker, generator and monitor pattern.** Pruning is the example.

```
check_for_pruning (beat, primary)          takes lock_beat; finds due pairs
  try_creating_prune_generator_task        dispatch lock; skip if prune or delete
                                           fenced, doc perm sync open, or pair
                                           PAUSED/DELETING; insert SyncRecord;
                                           set fence; send generator task
connector_pruning_generator_task (heavy)   slim listing of live IDs, diff against
                                           Postgres, send one cleanup task per
                                           batch of missing IDs, record progress
monitor_ccpair_pruning_taskset             called by check_for_pruning per fence
                                           in ACTIVE_FENCES; clears the fence and
                                           SyncRecord when the taskset drains
validate_pruning_fences                    rate-limited; resets a fence whose task
                                           Celery does not hold, and fails its
                                           SyncRecord (fail_orphaned_prune_records);
                                           drops a prune whose generator expired
                                           unstarted (drop_expired_prune)
```

**Priority on the heavy worker.** kombu reads every queue's higher priority
before any queue's lower one, so a heavy task sent below MEDIUM waits while doc
permission or external group syncs are queued. The prune generator is sent at
MEDIUM for this reason; at LOW it waited for hours, and its fence held off
every other prune. Within one priority, the broker uses
`queue_order_strategy: "round_robin"` (`background/celery/configs/base.py`):
the queue just read goes to the end, so the queues of one priority take turns.
With `"priority"`, the order came from a set (`active_queues`), not from the
`-Q` list. It was random for each worker process, and a busy queue could hold
off another queue of the same priority on that worker.

**Prune slots.** Without `ALLOW_SIMULTANEOUS_PRUNING`, a pair that is not a
personal index user pair starts no prune while another such pair's prune fence
is active (`background/celery/tasks/pruning/tasks.py:_prune_slot_free`). User pairs (`role = USER`)
have their own slots, `USER_PAIR_PRUNE_CONCURRENCY` (default half of
`CELERY_WORKER_HEAVY_CONCURRENCY`, at least 1), and do not take the slot of the
other pairs. A fence whose pair is gone counts as one of the other pairs.
`_dispatch_due_prunes` dispatches the other pairs in ID order, then the due
user pairs, the most overdue first, until their slots are full.

On a self-hosted start, the primary worker runs
`background/celery/tasks/pruning/tasks.py:reset_prune_fences_on_startup`
(under `MULTI_TENANT` it skips the Redis reset). It
fails every running prune record, then clears every prune fence. It holds the
prune dispatch lock throughout, with a longer timeout, and reacquires it
between the two steps. Without the lock, a prune that an API call starts during
the reset is failed before its fence exists, or runs with no fence. Do not split
the function or drop the lock.

**Explicit prune requests.** The manual prune route and file removals commit
`prune_requested_at` before dispatch. Connector edits use the same field. The
beat sends the request again after a lost task or failure, even without
`prune_freq`. Under the pair lock, the dispatcher counts the prune records since
the request. After three, it clears the request and keeps the failed records in
the run history. A dispatch whose fence write or task send fails deletes its
record and resets the fence, so it is not an attempt. So does a dispatch whose
generator expired in the queue before a worker took it: Celery discards that
message only when a worker takes it, so the validator drops the prune once
`submitted` is past the generator's expiry and `started` is unset. It checks
`started` again under the pair's row lock, which the generator holds while it
marks the start, and holds that lock until the fence is reset. Request and record
timestamps use `clock_timestamp()`, because an open beat transaction can predate
a new request. Scheduled pruning without a request keeps its retry behavior.

**Incomplete listings.** The generator deletes nothing when the listing names
an `EntityFailure`. A short or empty listing still prunes. It raises
`PruneListingIncompleteError` before any write, so the prune record fails with
the reason and the failure backoff applies. It logs "Pruning skipped, nothing
deleted".

**Pruning without a slim listing.** A connector with no slim listing is
pruned by a full load or poll
(`background/celery/celery_utils.py:extract_ids_from_runnable_connector`). It
installs a tracking raw-file callback, so tabular connectors can stage CSVs, and
reaps them in a `finally` block, because no index attempt exists for the normal
staging reapers. Which IDs stay out of the prune set is the connector contract
in [[connectors]].

**Connector deletion.** `background/celery/tasks/connector_deletion/tasks.py:check_for_connector_deletion_task`
handles each pair in `DELETING`. `try_generate_document_cc_pair_cleanup_tasks`
raises `TaskDependencyError` while indexing is in progress, a port attempt is
active (it also asks the port to cancel), a prune is fenced, or a doc
permission sync is open. On the first refusal the beat revokes those tasks and
sets the pair's stop signal. After the stop timeout it resets the prune and
cancels the open doc and group sync attempts. Then it
queues cleanup for up to `DOCUMENT_INDEX_SYNC_MAX_TASKS` documents per pass,
in tasks of `DOCUMENT_CLEANUP_BATCH_SIZE` documents. When a pass drains,
`monitor_connector_deletion_taskset` queues the next one. It fails the deletion
when a pass does not lower the linked count. The fence and the sync record
count documents, not tasks.
A File connector owns the uploads that its `file_locations` lists, so
document cleanup keeps them (`onyx/db/document.py:without_connector_owned_files`).
When the finalize deletes the connector row, it deletes those uploads from
the file store, except files that another connector still lists.

**The cleanup task.** `background/celery/tasks/shared/tasks.py:document_batch_by_cc_pair_cleanup_task`
serves both flows and takes a batch of documents. It holds the document write
lock of each document across its row and index writes
([[indexing-pipeline#no-transaction-across-index-write]]), so an indexing batch
cannot write a document while it is deleted. The last-retry fallback writes
only rows and runs without the lock. It locks the batch rows in id
order. For a document that only this pair links, it deletes the chunks from both
index generations with one `terms` delete per index, then the `Document` row.
For a document another pair still links, it removes this pair's link, bumps
`last_modified`, and updates the chunks' ACL and cc-pair IDs. It skips ids that
are already gone. On its last retry it removes the link of every remaining
document in the batch and marks them modified, so the metadata sync corrects
the index. The per-document `document_by_cc_pair_cleanup_task` only drains
messages queued before an upgrade.

**Personal index revocation.** A retrieval re-check that gets REVOKED calls
`ee/onyx/personal_index/revocation.py:handle_revoked`. It adds the documents to
the user's exclusion set (a `CacheBackend` expiring set, 10 minutes, 1,000 IDs),
sets a pending key per (pair, document) with SET NX, and sends one
`personal_index_revoke_documents_task` per user pair to the `connector_deletion`
queue. The task checks again with the source and calls
`cleanup_documents_for_cc_pair` (the cleanup task's body) only on a second
REVOKED. GRANTED, UNKNOWN and credential errors keep the rows. Then it removes
the pair's claims on folders with no document left, and the pending keys. A
document that the pair no longer holds keeps its exclusion entry and cached
REVOKED answer for a full TTL, because its chunks can name the user until the
index update is visible. A document that the pair still holds loses both. The
source calls of one task stop after `_SOURCE_CHECK_BUDGET_S`; the ids not
checked count as UNKNOWN. `personal_index_revoke_nodes_task` does the same for
hierarchy nodes. A REVOKED synced grant of a connector with
a search-time check (`SYNC_CHECK`) sends one `personal_index_revoke_sync_grant_task`
per connector instead. It checks again with the user's own sign-in and, on a
second REVOKED, removes the user's emails from `Document.external_user_emails`
and marks the document modified, so the metadata sync writes the index. Those
documents stay in the exclusion set until the entry expires. The scheduled prune of a user pair is the
safety net for documents nobody retrieves and for revoke tasks that expired:
it always runs (`PERSONAL_INDEX_DEFAULT_PRUNE_FREQ_S`, 30 days, when the
template sets no `prune_freq`), and each pair's next prune is offset by
`background/celery/tasks/pruning/tasks.py:prune_offset`, a hash of the pair ID.
The first prune counts from the creation of the pair's credential (the
connect), not from the template's creation: the first index already listed
everything. Index attempts are not the anchor, because their cleanup moves the
earliest one forward.
A listing-only user pair (its template has a content pair) has no scheduled
prune (`background/celery/tasks/pruning/tasks.py:has_scheduled_prune`): each of its index runs lists
the whole window. A run that starts from no checkpoint and ends with no
failure removes the pair's rows that it did not list, and its claims on nodes
above no listed document (`background/indexing/listing_only.py:remove_unlisted_rows`,
the same cleanup task and `prune_hierarchy_claims` as a prune), then sets
`last_pruned`. A resumed, stopped or failed run removes nothing. A prune
request (manual prune) still runs a prune.
When a personal index content pair (`role = CONTENT`) lets a document go (its
prune, or its deletion), `_plan_cleanup_batch__no_commit` also removes the rows
of the user pairs of the same template: the document is deleted unless a pair
of another connector links it. The content pair maintains the content of the
template's documents, so a user pair must not keep a document that the content
pair let go.

**User exports.** Query-history and manual usage exports claim their pending task row with a
conditional update. The hourly cleanup fails pending rows after one hour plus
five minutes, and started rows after `JOB_TIMEOUT` plus five minutes. It keeps
failures for 24 hours from the failure transition. Claiming resets the start
time, so an old queued job that just started is safe. The worker uploads the
file without a row lock, then locks the started row to publish. A late worker
whose job cleanup failed deletes its file. Before cleanup purges an expired
failure, it deletes that job's file, because without the row the file looks
published. A failed delete keeps its row and does not stop the cleanup.
Cleanup skips rows that a worker locks. The start route fails its new row when
the broker send fails. Manual usage exports follow the same rules, and delete
the job row in the same transaction that records the report. Scheduled usage
exports do not create job rows. Usage generation runs on the primary worker,
which registers that task; query-history generation and the shared hourly
cleanup run on the heavy worker.
Celery time limits do not stop these thread workers.

**Other periodic flows.** Each owner documents its flow; this list says where
it runs.
- Craft scheduled tasks ([[craft-scheduled-tasks]]): the dispatcher and the
  stuck-run sweeper run on the primary queue on purpose. Only
  `run_scheduled_task` uses the `scheduled_tasks` queue, so a full executor
  pool cannot stall dispatch.
- Capability checks ([[connector-capability-checks]]): the run tasks, the
  stale-run check, the scheduled check, and the cleanup of stale draft
  credentials and old runs.
- Hierarchy fetch: `check_for_hierarchy_fetching` runs hourly under a beat
  lock and sends a fetch for each active, indexed pair whose
  `last_time_hierarchy_fetch` is older than `HIERARCHY_FETCH_INTERVAL_SECONDS`.
  [[connectors]] owns the hierarchy that the fetch loads.
- License reclaim ([[billing]]): the license middleware schedules
  `reclaim_license_task` when the cache backend is Redis. Otherwise
  `background/periodic_poller.py:_run_license_reclaim` runs it on the poller's
  cadence.

**Signals.** `on_before_task_publish` stamps the enqueue time. `task_prerun`
clears the per-task log context. `task_postrun` removes a finished task from its
Redis taskset by task-ID prefix. Only the light worker also drains the taskset
on `task_revoked`, by the same prefixes, because an expired task never reaches
`task_postrun` (`background/celery/apps/app_base.py:on_task_revoked`).

## Contracts and traps

1. `send-expires` **Give each new send `expires=`.** The backend AGENTS file
   requires it, and `backend/lint/check_celery_task_expires.py` fails a
   commit that omits it. Nine sends carry `# celery-expires: allow (<reason>)`
   on purpose, because an expiry drops work that nothing sends again: the
   docfetching and docprocessing sends, and the four jobs a user starts once
   (targeted reindex, query history export, usage report, eval run). An expired per-document sync task of a
   document set or user group leaves its taskset through `task_revoked`, so
   the set would count as synced. A worker enforces `expires` when it takes
   the task; nothing removes an expired task from a queue with no worker. Do
   not copy a marked send to a new task.
2. `default-acks-late` **The default ack mode is late.**
   `background/celery/configs/base.py` sets `task_acks_late`, and the broker
   redelivers an unacked task after `visibility_timeout`. A task that can run
   longer must set `acks_late=False`, as docfetching, docprocessing, pruning,
   the permission syncs and the Craft scheduled run do. Otherwise a second
   worker runs the same task while the first is still running.
3. `queue-needs-worker` **A queue must be in exactly one worker of
   `configs/constants.py:CELERY_WORKER_QUEUES`.** A task sent to a queue that no
   worker reads stays in the broker, with no send-time error. The
   `celery-queue-consumers` pre-commit hook fails a queue with no worker or with
   two, a Helm `-Q` list that differs from the map, and a `-Q` in supervisord,
   the dev script or the editor launchers. A worker started with a `-Q` that
   leaves out a configured queue logs an error when it is ready
   (`background/celery/apps/app_base.py:on_worker_ready`). A deployment that
   starts workers with its own `-Q`, such as an external manifest, must add a
   new queue to that worker too.
4. `no-session-across-external-call` **Do not hold a database session across a
   long external call.** Postgres kills an idle-in-transaction session, and
   under fan-out the held sessions use up the pool. Read, close, call, then
   write in a new session. The cleanup task, the metadata sync and the group
   sync follow this.
5. `fence-needs-validator` **A new fence needs a validator.** Fences carry a
   7-day TTL as a backstop only. A fenced flow must have a validation pass, like
   `background/celery/tasks/pruning/tasks.py:validate_pruning_fences`, or a lost
   task blocks the pair for a week. Add the fence key to `ACTIVE_FENCES`, so
   checkers find it without a key scan.
6. `cloud-skips-gated` **A new cloud template skips gated tenants by default.**
   A cleanup task that must also run for gated tenants sets
   `skip_gated: False` in its template in
   `background/celery/tasks/beat_schedule.py`, as connector deletion, index
   reclaim and the cleanup tasks do.
7. `vector-db-beat-tasks` **A beat entry that needs the vector DB goes in
   `backend/onyx/background/celery/tasks/beat_schedule.py:_VECTOR_DB_BEAT_TASK_NAMES`.**
   With `DISABLE_VECTOR_DB`, the entry is dropped from the schedule and its
   task module from worker autodiscovery
   (`background/celery/apps/app_base.py:filter_task_modules`).
8. `idempotent-tasks` **Tasks must be idempotent.** Late acks, retries and
    revokes can run a task twice or stop it halfway. The cleanup task commits
    the link removal first, so a retry finishes the index write.
9. `beat-interval-stretched` **A long beat interval is not what it says.** On
   cloud, `backend/onyx/background/celery/tasks/beat_schedule.py:generate_cloud_tasks`
   multiplies every template interval by `beat_multiplier`, and
   `CLOUD_BEAT_MULTIPLIER_DEFAULT` is 8. A `timedelta(days=1)` template fires
   about every 8 days unless an operator sets the Redis value. Also,
   `background/celery/apps/beat.py:DynamicTenantScheduler._try_updating_schedule`
   rebuilds every entry with no `last_run_at`, so Celery sets it to the rebuild
   time and each interval starts again. This happens on each beat start (Helm keeps the schedule file
   on an `emptyDir`) and on each schedule change. A task whose interval is
   longer than beat's uptime does not run. For a daily task, use a
   short-interval checker that reads its own last-run time, as
   `background/celery/tasks/hierarchyfetching/tasks.py:_is_hierarchy_fetching_due`
   does. On cloud an hourly checker fires about every 8 hours, so a daily task
   can run up to that much late.
10. `cloud-timedelta-schedule` **A cloud template must use a `timedelta`
    schedule.**
    `backend/onyx/background/celery/tasks/beat_schedule.py:generate_cloud_tasks`
    multiplies each template's schedule by a float. A `crontab` raises
    `TypeError` under `MULTI_TENANT`.
    `background/celery/apps/beat.py:DynamicTenantScheduler.tick` logs and
    swallows the error, so the whole schedule stops updating. The
    `scheduled-eval-pipeline` template uses a `crontab` and is safe only on
    self-hosted.
11. `task-kwargs-defaults` **Add a task kwarg with a default.** Task kwargs have
    no shared schema: each `send_task` call site builds them by hand. During a
    rolling deploy, an old worker can receive a message from a new sender, and
    a new worker can receive a message from an old sender. Give a new kwarg a
    default, and send an optional kwarg only when it is set, as the
    docprocessing send does for `is_backfill`.

## Known issues

- **`backend/onyx/background/README.md` is out of date.** Its worker details
  omit the `scheduled_tasks` and `docconversion` workers.
- **`BackgroundError` has writers but no reader.** Only the EE group sync code
  writes it, and no route returns it. Do not expect an admin to see it.
- **A docstring points to a removed function.**
  `background/celery/tasks/pruning/tasks.py:validate_pruning_fence` refers to
  `validate_indexing_fence`. Indexing replaced its Redis fence with the attempt
  row.

## Dependencies

- [[multi-tenancy]]: the tenant contextvar and tenant-scoped Redis clients.
- [[editions-and-gating]]: the versioned apps and EE beat entries.
- [[document-index]]: workers wait for the index at startup, and the cleanup
  task writes through it.
- [[connectors]]: the slim listing that pruning diffs against.

## Recipes

- `periodic-task` **A periodic task.** Copy the hierarchy-fetch checker
  (`background/celery/tasks/hierarchyfetching/tasks.py`); list the templates in
  `background/celery/tasks/beat_schedule.py`. Add a name to
  `configs/constants.py:OnyxCeleryTask`. Write the task with `@shared_task` and
  a `tenant_id` kwarg ([[multi-tenancy#celery-task-tenant-kwarg]]); a
  system-wide cloud task takes none. Add its module to the `autodiscover_tasks`
  list of the worker app that reads its queue, such as
  `background/celery/apps/primary.py`; a module missing there is never
  registered, and its messages wait until they expire. Add a `task` line and a
  `beat` line, each with a reason, to `backend/lint/celery_task_allowlist.txt`;
  pre-commit fails a task or beat entry that is not there. A run-once backfill
  is not a periodic task. Add a template with a
  queue, a priority, `expires` and a `timedelta` schedule
  ([[#beat-interval-stretched]], [[#cloud-timedelta-schedule]]). Decide
  `skip_gated` and `work_gated`. Add it to `_VECTOR_DB_BEAT_TASK_NAMES` if it
  needs the index. If it must also run where no Celery runs (see Architecture),
  add a `_PeriodicTaskDef` to
  `background/periodic_poller.py:_build_periodic_tasks` as well, as
  `oauth-provider-cleanup` does. A daily task with no per-row last-run column
  keeps its last-run time in a `KVStore` row, as
  `background/periodic_poller.py:_try_claim_task` does. An EE-only task goes in
  `ee/onyx/background/celery/tasks/beat_schedule.py`: `ee_beat_task_templates`
  for cloud and `ee_tasks_to_schedule` for self-hosted. A system-wide cloud task
  goes in `beat_cloud_tasks`. Copy
  `backend/tests/unit/onyx/background/celery/tasks/test_port_wiring.py` to check
  that the entry is scheduled and a worker registers the task.
- `add-queue` **A queue.** Add it to `OnyxCeleryQueues` and to one worker in
  `CELERY_WORKER_QUEUES`, the worker whose app registers its tasks. Run
  `python3 backend/lint/check_celery_queue_consumers.py --fix` to update the Helm
  `-Q` list, and bump the chart version.
- `add-worker` **A worker.** Copy the light worker: its app, versioned app and
  config modules (the config reads `CELERY_WORKER_QUEUES[OnyxCeleryWorker.<NAME>]`),
  an `OnyxCeleryWorker` member named after the versioned app, a
  `CELERY_WORKER_QUEUES` entry, a supervisord program, and a Helm template with
  `-Q`. Update the worker table in the backend AGENTS file. Then add the worker
  to each list of workers, or it is missing from dev, EE and monitoring:
  `.vscode/launch.json` (the normal and k8s configs, and each compound that
  lists the other workers), `.zed/debug.json`, `.zed/tasks.json` and
  `.zed/process-compose.k8s.yaml`, `tools/ods/internal/devstack/launch.go`
  (profiles and metrics port) with its tests, an EE versioned app in
  `ee/onyx/background/celery/apps/` that loads the log export tasks,
  the metrics port in `server/metrics/metrics_server.py`, `_UNACKED_QUEUES` in
  `server/metrics/indexing_pipeline.py` and the queue log line in
  `background/celery/tasks/monitoring/tasks.py`, and the Helm CI values
  (`deployment/helm/charts/onyx/ci/ct-values.yaml`) so CI renders an optional
  worker.
- `investigate-task-not-running` **Investigate a task that does not run.** Look
  for the "Schedule updated" or "Schedule unchanged" beat log line; it gives the
  task count and the `beat_multiplier`. Read the queue depth with
  `background/celery/celery_redis.py:celery_get_queue_length`; a raw `LLEN`
  undercounts, because the transport splits a queue into one list per priority.
  Check that the worker's startup log has no "does not consume" error for the
  queue.
- `investigate-stuck-fence` **Investigate a stuck fence.** Compare the
  `sync_record` rows with status `IN_PROGRESS` against the tenant's Redis
  `active_fences` set. A fence with no live task is what the validator resets; a
  fence that stays means the flow has no validator or the validator is
  rate-limited.
- `investigate-prune` **Investigate documents that a prune removed, or did not
  remove.** Start a prune by hand with
  `POST /api/manage/admin/cc-pair/{id}/prune`. The prune task logs "Pruning set
  collected" with `docs_to_remove` before it deletes.
- `investigate-deletion` **Investigate a deletion that does not finish.** Read
  the pair's `deletion_failure_message`. A deletion waits while indexing, a port
  attempt, a prune or a doc permission sync runs on the pair. A prune fence with
  no live task is a stuck fence.

## Verification

- Unit tests: `backend/tests/unit/onyx/background/`.
- External dependency tests: `backend/tests/external_dependency_unit/celery/`
  (pruning, deletion batches, pause, fence reset) and
  `backend/tests/external_dependency_unit/background/`.
- Integration tests: `backend/tests/integration/tests/pruning/` and
  `backend/tests/integration/tests/connector/`.
