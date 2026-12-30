# Sizing the Onyx chart

The chart's default resources are calibrated for a mid-size deployment
(roughly 200–1,000 users, up to ~2M documents) with everything at one
replica. This guide covers what to change as your deployment grows or
shrinks. Copy the snippets you need into **your own values file** — sizing
depends on which components you run in-cluster versus managed (an in-cluster
OpenSearch pod next to an RDS Postgres is a perfectly normal mix), so there
is no one-size preset.

Rough tiers, matching the `size` input of the terraform module in
`deployment/terraform/modules/aws` (see its README):

| Tier | Users | Documents | Node pairing (terraform) |
|---|---|---|---|
| small | up to ~200 | < ~500k | 1× 8 vCPU / 32 GiB (m7i.2xlarge)¹ |
| medium | ~200–1,000 | ~0.5–2M | m7i.4xlarge ×1–5 |
| large | 1,000+ | multi-million | m7i.4xlarge ×2–8 + dedicated index node |

¹ Only with Postgres, Redis, and object storage external (RDS / ElastiCache
/ S3). Keeping those in-cluster too needs a second node.

## Principles (learned from production fleets)

- **CPU requests set the guaranteed share; CPU limits only add throttling.**
  A pod that uses up its CPU limit stalls, even on an idle node. Requests
  already share CPU fairly when pods compete, so the chart sets no CPU limits
  on Onyx services. Memory limits stay: they stop one pod from taking all node
  memory. Steady-state usage is a fraction of the defaults' requests.
- **`numThreads` sets how many cores one model server request can use.**
  The CPU request sets the guaranteed share. `inferenceCapability.numThreads`
  and `indexCapability.numThreads` set the torch thread count (defaults 4
  and 6). The chart sets `numThreads` as `OMP_NUM_THREADS` only on a model
  server without `resources.limits.cpu`. Keep `numThreads` at or below the
  physical cores of the node. With a CPU limit, the thread count is the
  smaller of the floored CPU limit and the physical cores.
- **Scale the api-server out, not up.** Use the HPA with a CPU target only —
  idle api-server RSS (~1.1Gi) sits near the memory request, so a memory
  target pins the HPA at max.
- **More api-server replicas need more database connections.** The bundled
  Postgres accepts 300 (`postgresql.cluster.parameters.max_connections`), which
  is enough for the default replicas and a rolling upgrade. Plan 100 for each
  api-server process (`maxReplicas` × `api.workers`) plus 200 for the workers and
  bots. An open connection uses about 5 MB, so 300 use about 1.8 GB with the
  shared memory. If you set a memory limit for the database pod, use 3Gi or more
  for 300 connections, and 0.6Gi more for each further 100.
- **OpenSearch memory pressure is off-heap** (k-NN native memory + Lucene
  page cache). Raise the container memory as the index grows, but keep the
  Java heap at ~4g until you have heap-usage evidence — do not scale heap
  proportionally.
- **A starved indexing model server is not just slow.** An embedder that
  cannot get CPU for hours during a large re-index can starve docprocessing
  heartbeats and trip the indexing stall watchdog. Before a planned bulk
  re-index, raise the indexing CPU request and `numThreads` together (and add
  a replica).

## Small — trim for a single node

```yaml
webserver:
  replicaCount: 2  # keeps rolling deploys seamless

# Embedding traffic is light and bursty at this scale.
inferenceCapability:
  numThreads: 3
  resources:
    requests: {cpu: 500m, memory: 3Gi}
    limits: {memory: 10Gi}
indexCapability:
  numThreads: 3
  resources:
    requests: {cpu: 500m, memory: 3Gi}
    limits: {memory: 6Gi}

# Coordination singletons measure single-digit millicores in production.
celery_beat:
  resources:
    requests: {cpu: 250m, memory: 512Mi}
    limits: {memory: 1Gi}
celery_worker_monitoring:
  resources:
    requests: {cpu: 250m, memory: 512Mi}
    limits: {memory: 4Gi}
celery_worker_primary:
  resources:
    requests: {cpu: 250m, memory: 2Gi}
    limits: {memory: 4Gi}

# Scheduled-task worker; set back to 1 if you use scheduled tasks.
celery_worker_scheduled_tasks:
  replicaCount: 0

# If your document index is in-cluster (opensearch.enabled: true):
opensearch:
  resources:
    requests: {cpu: 1000m, memory: 4Gi}
    limits: {memory: 8Gi}
```

With an external data plane this renders ~6.9 vCPU / ~22 GiB of requests —
it fits one 8 vCPU / 32 GiB node.

## Medium — the shape production deployments converge on

```yaml
webserver:
  replicaCount: 3

api:
  autoscaling:
    enabled: true
    minReplicas: 2
    maxReplicas: 6
    targetCPUUtilizationPercentage: 70
    targetMemoryUtilizationPercentage: null  # see Principles

# 2 replicas so concurrent connector backfills don't starve each other and
# one bad fetch doesn't take out all ingestion.
celery_worker_docfetching:
  replicaCount: 2

# If your Postgres is in-cluster: 6 api-server replicas × 100 + 200.
postgresql:
  cluster:
    parameters:
      max_connections: "800"

# If your document index is in-cluster — working sets at this scale run
# 5–6Gi+ (off-heap; keep heap at the default ~4g):
opensearch:
  resources:
    requests: {cpu: 2000m, memory: 6Gi}
    limits: {memory: 12Gi}
  persistence:
    size: 128Gi  # existing PVCs must be expanded manually
  # Pin to the dedicated index node group if you provisioned one — see the
  # placement note in the Large section. The terraform module keeps the legacy
  # `vespa` names for this group so existing state is not replaced.
  nodeSelector:
    eks.amazonaws.com/nodegroup: vespa-node-group
  tolerations:
    - key: vespa-dedicated
      operator: Equal
      value: "true"
      effect: NoSchedule
```

## Large — org-wide, sustained re-indexes

Use a managed Postgres at this size. Twelve api-server replicas and the extra
workers need about 1,600 connections.

```yaml
webserver:
  replicaCount: 3

api:
  resources:
    requests: {cpu: 1000m, memory: 2Gi}
    limits: {memory: 8Gi}
  autoscaling:
    enabled: true
    minReplicas: 4
    maxReplicas: 12
    targetCPUUtilizationPercentage: 70
    targetMemoryUtilizationPercentage: null

# Two embedders with 4 guaranteed cores each. Each batch uses numThreads
# cores: the physical cores of the node (8 on m7i.4xlarge) — see Principles on
# starved embedders.
indexCapability:
  replicaCount: 2
  numThreads: 8
  resources:
    requests: {cpu: 4000m, memory: 3Gi}
    limits: {memory: 6Gi}

celery_worker_docfetching:
  replicaCount: 2
celery_worker_docprocessing:
  replicaCount: 2
# For a very large Google Drive, scale the conversion stage worker on queue
# depth (documentation: deployment/production/conversion_stage).
# celery_worker_docconversion:
#   replicaCount: 3
  resources:
    requests: {cpu: 500m, memory: 2Gi}
    limits: {memory: 18Gi}

# Metadata-sync throughput: one light worker drains ~800 tasks/min, which
# means multi-day backlogs after resyncs of multi-million-doc document sets.
celery_worker_light:
  replicaCount: 3

celery_worker_user_file_processing:
  replicaCount: 2
  resources:
    requests: {cpu: 500m, memory: 512Mi}
    limits: {memory: 4Gi}

# If your document index is in-cluster:
opensearch:
  resources:
    requests: {cpu: 2000m, memory: 12Gi}
    limits: {memory: 16Gi}
  # Keep ActiveProcessorCount: it sizes the OpenSearch thread pools.
  opensearchJavaOpts: "-Xmx6g -Xms6g -XX:ActiveProcessorCount=4"
  persistence:
    size: 512Gi
  # Pin the index to the dedicated document-index node group created by the
  # terraform module. The toleration only makes the tainted node *eligible*
  # — the nodeSelector is what actually keeps OpenSearch (and its page
  # cache) off the general-purpose pool. EKS labels each node with its node
  # group name automatically; adjust the value if you renamed the group, and
  # on non-EKS infrastructure label the node yourself and select on that.
  nodeSelector:
    eks.amazonaws.com/nodegroup: vespa-node-group
  tolerations:
    - key: vespa-dedicated
      operator: Equal
      value: "true"
      effect: NoSchedule
```

## Managed document index instead?

If you use a managed OpenSearch domain (`opensearch.enabled: false` +
`OPENSEARCH_HOST` in the configMap), skip every `opensearch:` block above and
size the domain in terraform instead. In that case the terraform module's
dedicated index node group has nothing to run — set
`vespa_node_enabled = false`.
