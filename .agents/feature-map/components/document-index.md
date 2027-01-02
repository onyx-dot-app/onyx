# Document Index

> The OpenSearch index that stores document chunks with their vectors and
> metadata, with the query and filter builder, the metadata sync that pushes ACL
> and document-set changes into chunks, and the reindex that moves search to a
> new embedding model.

**Verified against:** `a4e97fcea1` (2026-10-29)
**Edition:** CE. Multi-tenant cloud adds a tenant field and filter, and uses
different shard settings on AWS-managed OpenSearch.

## User experience

- **An end user's search** matches and sees only the chunks this index lets
  through. When a document's permissions or document sets change, search
  reflects it after the next metadata sync, seconds to minutes later.
- **An admin changes the embedding model** on the Index Settings page. Onyx
  builds a second index in the background with the new model, while the old
  index keeps serving search. A progress view shows the reindex and its
  errors. When the new index is ready, live search switches to it without a
  click. Rankings can shift after the switch, because the new model scores
  chunks differently. The admin can cancel a reindex in progress. A second
  reindex is refused with a conflict until the first one ends. A port unit that
  stops on failure waits for the admin to resume it, and the switch waits too.
- **Model choice.** For a provider whose model list Onyx owns, only models that
  the registry marks `SELECTABLE` can be a new target. LiteLLM, Azure, Bifrost
  and OpenAI-compatible providers take free-form model names
  (`server/manage/search_settings.py:_REGISTRY_ONLY_CLOUD_PROVIDERS`). A
  `LEGACY` model is a valid target only for a same-model reindex of the PRESENT
  model. Before Onyx saves a selectable cloud model, or a Bifrost or
  OpenAI-compatible model, it embeds a test string and rejects a failed call or
  a wrong dimension.
- **The cluster resource health check** reads disk, JVM heap and vector memory
  every 5 minutes for fleet telemetry. Admins see cluster issues on the Service
  Status page and as notifications (below), not as a separate banner or popup.
- **A full admin on a self-hosted Enterprise deployment** reads the
  cluster status (`GET /admin/service-status/opensearch`, EE): cluster health,
  each data node's disk, heap and vector memory against its file cache, the
  current and reindex indexes, and the issues with their severity. The result is
  shared for 60 seconds. Multi-tenant Cloud refuses it. A second route
  (`/admin/service-status/opensearch/searches`) returns the last 30 minutes of
  main search queries (hybrid, keyword and semantic, one per user search; the
  ID fetches that follow are left out): per minute the count, failures and the
  p10 and p90 of the
  successful searches, the window's p90, the slow p90 threshold (700 ms), each
  slow or failed search, and up to 20 random other searches per minute. The
  current minute reports its elapsed seconds, so its rate is not understated.
  A third route (`/admin/service-status/workers`) reads the Celery workers
  for the same page ([[background-jobs]]).
  The admin **Service Status** page (Monitoring section, hidden on Cloud) shows
  both: a cluster card, the search rate with failed searches, the search
  latency (one faint dot per listed search in its minute's column, the p10 to
  p90 band, and the p90 line, green until both ends of a segment pass the
  threshold; hovering a minute shows its p90 and p10),
  each data node's disk and vector memory, the indexes, and an issues panel.
  Below them it shows the workers and the chat sandbox status
  ([[craft-sandboxes]]). When the first cluster read fails, an error card
  replaces the cluster part, and the workers and the sandbox stay.
  An admin can dismiss a warning in their browser until it changes; critical
  issues stay. Every 5 minutes the OpenSearch monitoring task also sends each
  critical issue to every active full admin as an ERROR notification (bell and
  banner) that links to the page (EE, Enterprise tier). Red health and a missing
  index notify at once; unanswered nodes, critical disk, critical vector memory
  and an unreachable cluster need two checks in a row. A cleared issue's
  notifications are dismissed, and a returning one notifies again.
- **An operator** sees the old index deleted about a day after a switch, once
  the new index is healthy. A reclaim that fails repeatedly stops and needs a
  person.

## Scope

This component owns the `DocumentIndex` interface and its OpenSearch
implementation, the chunk schema and the hybrid query. It owns the
`SearchSettings` generations (PAST, PRESENT, FUTURE), the reindex port, the
swap and the reclaim of old indices. It owns the metadata sync: the `needs_sync`
predicate and `document_index_metadata_sync_task`. Their module keeps the name
`vespa`; the backend AGENTS file explains why. It owns the embedding model registry,
how the model server loads a self-hosted model, the cluster resource health
check, the cluster status for the admin Service Status page and
the `cc_pair_ids` backfill.

Its neighbours own:
- [[indexing-pipeline]]: building the chunks that cross `index()`.
- [[internal-search]]: what to search, query expansion, and merging results.
- [[access-control]]: the ACL values in each chunk, the user's ACL filter, and
  the cc-pair access filter modes.
- [[permission-sync]]: the Postgres permission changes that the metadata sync
  pushes into the index.
- [[background-jobs]]: the workers and beat entries that run these tasks, and
  the document cleanup task of pruning and connector deletion.

## Architecture

**The interface.** `document_index/interfaces.py:DocumentIndex` combines small
capability classes (`Indexable`, `Updatable`, `Deletable`, `HybridCapable` and
others), so a caller can depend on one capability.
`document_index/opensearch/opensearch_document_index.py:OpenSearchIndexPair`
wraps a primary and an optional secondary index. `index` and retrieval use the
primary only. `update`, `delete` and index creation reach both.
`DISABLE_VECTOR_DB` makes `document_index/factory.py:get_default_document_index`
return `DisabledDocumentIndex`, which raises on use.

**The factory.** Most callers pass `None` as the secondary and get one index for
the generation they work on. Callers that update or delete existing chunks pass
the FUTURE settings as the secondary, so both generations stay in step. Examples
are the metadata sync, the document cleanup task, and user-file updates and
deletes. Search the callers of `get_default_document_index` for the current set.
`primary_backfill_in_progress` marks a PRESENT index that an INSTANT reindex
promoted while the port still fills it.

**A hybrid query.** `document_index/opensearch/search.py:DocumentQuery` builds
one OpenSearch `hybrid` query with a vector subquery and a keyword subquery. A
search pipeline normalizes and combines their scores, not application code
(`get_normalization_pipeline_name_and_config`). Every retrieval query compiles
its filters in one place, `DocumentQuery._get_search_filters`: ACL, the cc-pair
access filter, sources, tags, document sets, projects, personas, time ranges,
hierarchy nodes, excluded document ids (the personal index exclusion set)
and tenant. `document_index/opensearch/README.md` explains why
time decay and boosts cannot be applied inside the hybrid query.

**The metadata sync.** A chunk stores a copy of its document's ACL, document
sets, boost, hidden flag and cc-pair IDs. Postgres is the source of truth.

```
writer changes a Document's metadata in Postgres, bumps last_modified
beat: check_for_vespa_sync_task                 tasks/vespa/tasks.py
  try_generate_stale_document_sync_tasks        tasks/vespa/document_sync.py
    last_modified > last_synced OR last_synced IS NULL,
    or secondary_only_sync_pending
    -> one DOCUMENT_INDEX_METADATA_SYNC_TASK per 500 documents, up to
       DOCUMENT_INDEX_SYNC_MAX_TASKS documents, behind one tenant fence
document_index_metadata_sync_task               vespa_metadata_sync queue (light worker)
  read the documents and build_metadata_update_requests
  OpenSearchIndexPair.update (primary and secondary) for each document, no re-embed
  mark_documents_as_synced(each document's last_modified from step 1)
  retry only the documents that are not written yet
```

The same beat task also syncs document sets and user groups through their own
fenced tasksets. It bumps `last_modified` of each batch before it sends the task.
A taskset also drains when a task fails, so the stale check is what recovers a
document whose task failed or was lost.
`backend/onyx/background/celery/tasks/vespa/document_sync.py:reset_stalled_metadata_sync`
drops the fence of a
sync whose tasks are lost: no progress for 90 seconds, an empty queue
and no running task.
A killed task can have written an older state after a newer sync stamped the
documents. Each task records its documents in Redis until it ends, and the beat
task marks the documents of a record whose task no longer runs
(`backend/onyx/redis/redis_metadata_sync.py:iterate_killed_metadata_sync_tasks`).
A sync transaction never waits for a document row while it holds another one
(`backend/onyx/db/document.py:_commit_free_documents_first`), so it adds
no deadlock with a writer that marks many documents in the order of its query plan.
The mark waits at most 2 seconds for a row, and an error of one document set or
group does not stop the others. The next check tries it again.

**A reindex.**

```
set_new_search_settings        server/manage/search_settings.py
  create FUTURE row (use_port_flow), mark PRESENT for reclaim, seed poll cursors
check_for_port / run_port_attempt          tasks/port/tasks.py
  copy PRESENT chunks to FUTURE, re-embedded (indexing/port_reembed.py), create-only
  all connector ports SUCCESS -> finalizing  db/port_attempt.py:reindex_finalizing
check_and_perform_index_swap               db/swap_index.py, run by check_for_indexing
  INSTANT: swap at once, the port keeps filling the live index
  REINDEX / ACTIVE_ONLY: swap when _port_swap_ready
_perform_index_swap: PRESENT -> PAST, FUTURE -> PRESENT, one commit, and in it
  _clear_what_future_missed: hashes PRESENT wrote after FUTURE's last poll -> NULL
  flag_chat_artifacts_for_reindex: every published file not REMOVED PENDING, attempts 0
check_for_old_index_reclaim                tasks/index_reclaim/tasks.py
  PENDING -> SOAKING -> DELETING -> RECLAIMED (row kept), or BLOCKED
```

The reindex never fetches sources again. It copies and re-embeds stored chunks
(`document_index/opensearch/port_copy.py`), and connectors keep indexing new
changes into both generations. Once every connector port succeeds, the reindex
is finalizing. The swap then waits for every required port to succeed, for
pending user-file reconciles, and for any running FUTURE index attempt of a
required pair (`db/swap_index.py:_port_swap_ready`, `_no_writer_left_in_flight`).
On single-tenant deployments it also waits for one bounded run of vector
queries that loads the new index into memory, because preload runs only when
shards open and AWS managed domains drop it
(`document_index/opensearch/pre_swap_warmup.py`, task `WARM_INDEX_BEFORE_SWAP`
on the port queue). A failed run releases the swap too.
It does not wait for FUTURE to catch up with what PRESENT wrote during the
port: it clears the content hash of those documents instead, so the next poll
on the new PRESENT re-indexes them ([[#swap-clears-what-future-missed]]).
[[indexing-pipeline#future-attempts-first]] keeps those attempts from waiting
behind PRESENT refreshes. Reclaim waits `OLD_INDEX_RETENTION_HOURS` in SOAKING,
then requires the new index to be not red and to answer a count query
(`background/celery/tasks/index_reclaim/tasks.py:_new_index_can_serve`) before
it deletes the old one.

## Contracts and traps

1. `bump-last-modified` **A per-document metadata change must bump
   `last_modified`.** A writer that changes a document's ACL inputs, boost,
   hidden state or cc-pair links in Postgres must bump `Document.last_modified`
   (`backend/onyx/db/document.py:mark_document_as_modified__no_commit` or
   `mark_cc_pair_documents_for_sync__no_commit`). Without it, the index keeps
   the old value and nothing reports an error. A document set or user group
   change syncs through its own taskset, keyed on the set's or group's
   `is_up_to_date` flag, and `redis/redis_metadata_sync.py:send_metadata_sync_tasks`
   bumps the documents.
2. `sync-stamps-watermark` **Stamp the watermark, not the clock.**
   `backend/onyx/db/document.py:mark_documents_as_synced__no_commit` sets each
   document's `last_synced` to its own `last_modified` read before the index
   write. A document changed during the write is not stamped, and its
   `last_modified` moves again, because an overlapping sync can have written the
   newer state before the older one landed. Using `now()` loses the change.
3. `index-writes-primary-only` **A pair's `index` writes the primary only.**
   `document_index/opensearch/opensearch_document_index.py:OpenSearchIndexPair.index`
   ignores the secondary, so a caller that passes FUTURE as secondary does not
   get its chunks in FUTURE. Only the port fills it.
4. `port-orphan-record` **The port writes create-only, so a delete during a port
   needs an orphan record.** A copy can recreate a document that was deleted
   after the copy read it. The cleanup task records a port orphan candidate
   before it deletes
   (`background/celery/tasks/shared/tasks.py:document_batch_by_cc_pair_cleanup_task`),
   and the port sweeps it.
5. `missing-secondary-defers-sync` **A sync to a document the port has not
   copied is deferred, not failed.** This applies to FUTURE, and to a PRESENT
   that an INSTANT reindex promoted while its port still runs.
   `document_index/opensearch/opensearch_document_index.py:OpenSearchIndexPair.update`
   raises `SecondaryIndexDocumentMissingError` in both cases. The sync then sets
   `secondary_only_sync_pending` and keeps re-syncing the document until the
   copy lands. The swap does not wait for those documents: it turns the flag
   into a plain needs-sync ([[#swap-clears-what-future-missed]]), so the new
   PRESENT gets their permissions on the next sync. Clearing `needs_sync`
   instead lets the port install a stale ACL. A document with no indexable cc-pair
   (`backend/onyx/db/document.py:filter_document_ids_with_indexable_cc_pair`) is marked
   synced instead: the port never copies it, so its flag would never clear.
6. `filters-in-one-place` **All index-side filtering goes through one
   builder.**
   `document_index/opensearch/search.py:DocumentQuery._get_search_filters` is
   the only place ACL and public visibility apply at the index. A query with a
   filter built by hand bypasses permissions. It raises `ValueError` when the ACL has more than
   `MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY` (65,536) entries. The tenant clause,
   and the `tenant_id` field in the mapping, exist only when
   `tenant_state.multitenant` is true. Maintenance queries such as
   `DocumentQuery.delete_port_written_chunks_query` and `set_cc_pair_ids_query`
   build their own tenant clause. Keep them in step with `_get_search_filters`.
7. `hybrid-weights-positional` **The hybrid weights are positional.** The
   pipeline matches weights to subqueries by order, and
   `document_index/opensearch/search.py:_get_hybrid_search_normalization_weights`
   asserts they sum to 1. Change the subqueries and the weights together, and
   run a retrieval eval.
8. `strict-mapping` **The mapping is strict.**
   `document_index/opensearch/schema.py:DocumentSchema.get_document_schema`
   sets `"dynamic": "strict"`, so a chunk with an unmapped field fails on
   write. The pydantic `DocumentChunk` and the
   mapping are kept in step by hand. Index setup
   (`document_index/opensearch/opensearch_document_index.py:OpenSearchDocumentIndex.verify_and_create_index_if_necessary`,
   run by `setup.py:setup_document_index`) adds a new field to an existing
   index, but a changed field type fails there and needs a reindex. Chunks
   written before the change have no value for the new field. OpenSearch also
   rejects a change to most field parameters, such as `store`,
   `index_options` or a vector encoder; a few, such as `ignore_above`, update
   in place and apply only to chunks written after the change. Index setup
   keeps two known older values: `store: true` on `content`, and the 7-bit
   encoder without `confidence_interval`. Any other rejected change fails
   setup and needs a reindex.
9. `swap-one-commit` **Swap both statuses in one commit.**
   `db/swap_index.py:_perform_index_swap` uses
   `db/search_settings.py:update_search_settings_status__no_commit` twice and
   one commit. Two commits leave a moment with no PRESENT row, and
   `get_current_search_settings` raises. The clear pass of
   [[#swap-clears-what-future-missed]] runs in that same transaction, after the
   two status updates. So does `db/chat.py:flag_chat_artifacts_for_reindex__no_commit`:
   the port does not copy published files, so every artifact that is not
   `REMOVED` becomes `PENDING` and the published-file beat writes it into the
   new PRESENT. Until then its content hits are missing: ordinary search does
   not find it, and `library_search` finds it by name only
   ([[file-store-and-user-files]] "Published file text and search").
10. `swap-clears-what-future-missed` **The swap clears what FUTURE may lack
   instead of waiting for it.** During a port-flow reindex PRESENT keeps
   indexing and stamping `content_hash`, so a document edited after its port
   copy is newer in PRESENT, and the hash gate would make the new PRESENT skip
   it for good. `db/swap_index.py:_clear_what_future_missed__no_commit` nulls
   the hash of each required pair's documents modified at or after
   `db/reindex_clear.py:get_pair_clear_bounds`' `clear_from` (FUTURE's last
   successful poll end minus the poll overlap; the reindex start when FUTURE
   never polled; the epoch, so everything, for a pair with neither a seed nor
   a port attempt), nulls the hash of documents with an `IndexAttemptError` on a
   FUTURE attempt, and turns `secondary_only_sync_pending` into a plain
   needs-sync. It runs inside the flip's transaction with `FOR UPDATE SKIP
   LOCKED`, and once more right after the commit. A batch locks its document
   rows first and takes the settings share lock only at its stamp, so the flip
   waits for every stamp in flight and the in-flip pass sees them all; a row a
   batch still holds is skipped, never waited for (waiting could deadlock with
   that batch, which reads PAST and stamps nothing), and the pass after the
   commit clears it. Accepted: about one poll period
   of lag after the swap; documents a FUTURE attempt failed on need Retry; a
   load-only connector needs a manual run; a crash between the flip's commit
   and the pass after it leaves a skipped document's old hash in place (no
   retry, that would need a persisted marker).
11. `reclaim-forward-only` **Reclaim moves forward one step at a time.** Each
    `advance_to_*` helper in `db/search_settings.py` acts only from the exact
    prior status. Do not set `reclaim_status` outside those helpers. An
    abandoned FUTURE goes straight to DELETING
    (`db/search_settings.py:mark_abandoned_future_for_reclaim__no_commit`),
    because it never served search.
12. `registry-entries-immutable` **Do not change a model that indices use.** The
    dimension, prefixes and normalization of a registry entry are baked into
    every vector. Add a new entry instead.
    `web/src/lib/searchSettings/constants.ts` must match the registry
    (`backend/tests/unit/shared_configs/test_web_embedding_model_registry_parity.py`).
13. `contextual-rag-validator` **Contextual-RAG settings pass one validator, and
    a missing model falls back to PRESENT.**
    `server/manage/search_settings.py:validate_contextual_rag_model` rejects a
    model without the CHAT flow type, and rejects enabling the feature with no
    model when PRESENT has none either. PRESENT keeps its model while the
    feature is off, and a request that names none inherits it. The reindex endpoint and
    `update_saved_search_settings` both call it.
    `llm/factory.py:get_contextual_rag_llm_for_search_settings` uses the
    PRESENT model, even with the feature off there, when the given settings
    name none, so the `ENABLE_CONTEXTUAL_RAG` env flag still finds a model. Contextual RAG is not a
    [[llm-providers]] role; the search settings are its only source. The in-place
    endpoint refuses to turn the feature off while the `ENABLE_CONTEXTUAL_RAG`
    env flag is set ([[indexing-pipeline]]).
14. `index-prefix-at-client` **`OPENSEARCH_INDEX_PREFIX` applies only in the
    client.** `document_index/opensearch/client.py` adds the prefix to each
    index name and search pipeline ID that it sends, and removes it from the
    index names that it lists, so Postgres and the rest of the code keep the
    names without it. Several deployments can then keep their data in one
    cluster (ODS own-data stacks do this). Cluster settings have no prefix;
    all such deployments share them. `cat_shards` and `allocation_explain`
    take the name in the cluster.

## Decisions

- **Vector memory is estimated from the vector files, not k-NN memory.**
  Lucene reads vectors through the OS file cache, so k-NN graph memory stays 0
  for Onyx indexes. `document_index/opensearch/client.py:get_node_vector_bytes` sums each shard copy's
  graph (`vex`) plus the vectors the graph walk reads: the quantized copy
  (`veq`, `veb`) when there is one, else the float32 `vec`. The file cache is
  the smaller of host RAM and the cgroup limit, minus the heap. The resource
  warning and the status page share this estimate.
- **Search samples are buffered per process, not written per search.** Each
  search adds a small sample to an in-process buffer
  (`document_index/opensearch/search_samples.py`). A daemon thread flushes it
  every 5 seconds as one member of a per-minute set in the shared cache, so a
  search pays no cache round trip. Prometheus keeps only latency buckets per
  pod. Every OpenSearch search request is recorded, but the read counts only
  the main search queries, since one user search also makes about 16 cheap ID
  fetches that would hide a slow query. It returns per-minute percentiles of
  the successful ones and lists the latest 1,000 slow or failed searches. It also lists up to 20
  other searches per minute, picked at random with the minute as the seed, so
  a refresh shows the same ones.
  Multi-tenant deployments record nothing.
- **Reindex copies stored chunks instead of fetching sources again.** A full
  refetch is slow and fails when a connector is broken. The port re-embeds what
  PRESENT holds, and the reindex endpoint creates every FUTURE row with
  `use_port_flow`. The non-port branches of `check_and_perform_index_swap` serve
  only rows without the flag.
- **The old index is kept for a soak period.** It allows a rollback while the new
  model is judged, and the PAST row stays forever as a record.
- **Hybrid search reads chunk keys first, then the top hits.** On a
  single-shard index, OpenSearch fetches every hybrid candidate before
  normalization keeps the top hits: up to `DEFAULT_NUM_HYBRID_SUBQUERY_CANDIDATES`
  per subquery, about 1,000 chunks at the default of 500.
  `OpenSearchDocumentIndex.hybrid_retrieval` asks for doc values only and
  fetches the source of the top hits in a second request. That request applies
  the search filters again and builds the match highlights from the keyword
  subquery. This path runs only on a single-shard index with explain off (the
  default). A multi-shard search already fetches only the top hits, and a
  second request would go to every shard. Explain describes the hybrid
  scoring, so it keeps one request.
- **New self-hosted indexes preload their search files.**
  `DocumentSchema.get_index_settings_based_on_environment` sets
  `index.store.preload` to the vectors, HNSW graph, postings, terms, doc
  values and compound files. When a shard opens, OpenSearch reads them in one
  sequential pass. Without it, the first searches after a restart each wait on
  thousands of random reads, and search stays slow for minutes. A quantized
  index preloads `.veq`, not the float32 `.vec`, so it keeps its memory saving.
  Stored text is not preloaded: only the top hits read it. AWS managed indexes
  do not set it. The setting applies only when the index is created.
- **A new self-hosted deployment starts with 7-bit quantization.**
  `document_index/opensearch/new_deployment.py:set_new_deployment_vector_quantization`
  changes a SearchSettings row from NONE to 7-bit just before its first index
  is created. Two paths can create it, so both call the rule: startup
  (`setup.py:setup_onyx`) and the swap (`db/swap_index.py`). On a new
  deployment the migrations leave the old default as PRESENT and the default
  model as FUTURE, and the first swap, often from a Celery worker before the
  API starts, creates the index. A column default cannot do this: the first
  rows predate quantization. If an index for the row already exists (Postgres
  reset, OpenSearch kept, as the integration-test reset does), the row takes
  that index's quantization instead, so its mapping update does not fail. The
  rule skips on any sign of earlier use: documents, connectors, user files, a
  FUTURE row, multi-tenant, or a cluster not reachable. It sets 7-bit only on
  OpenSearch 2.16 or later. Quantization is part of the mapping, so it must not
  change once the index exists.

## Known issues

- **`hybrid_alpha` is almost a no-op.** `context/search/retrieval/search_runner.py`
  maps it to a `QueryType` that `OpenSearchDocumentIndex.hybrid_retrieval`
  ignores. Only `hybrid_alpha == 0.0` changes behaviour: it skips embedding and
  runs a keyword query.
- **`RerankingModel` is dead code.** Its only constructor call is in
  `natural_language_processing/search_nlp_models.py:warm_up_cross_encoder`,
  which a comment marks unused. Search runs no cross-encoder ([[internal-search]]).
- **Disk pressure looks like a connection error.** At the OpenSearch high
  watermark, index creation fails, and startup reports "Could not connect to a
  document index". Check disk and cluster health first. The dev compose file
  turns the disk threshold off, so dev stacks do not show this.

## Dependencies

- [[indexing-pipeline]]: the chunks and the counts of chunks per document.
- [[access-control]]: `get_access_for_document`, the ACL filter values, and the
  cc-pair access mode.
- [[background-jobs]]: the beat entries and the light worker that run the sync,
  port and reclaim.
- [[multi-tenancy]]: the tenant field, the tenant filter, and tenant-scoped
  fences.

## Recipes

- `chunk-field` **A chunk field.** Copy an existing optional field, such as the
  hierarchy ancestors, through `document_index/opensearch/schema.py`: add it to
  the mapping in `DocumentSchema.get_document_schema` and to `DocumentChunk`
  ([[#strict-mapping]]). If a metadata change can alter it, add it to
  `MetadataUpdateRequest` and the metadata sync.
- `add-filter` **A filter.** Copy a clause builder under `_get_search_filters`,
  such as the document set filter, so every query type gets it
  ([[#filters-in-one-place]]). Add the field to `IndexFilters`.
- `embedding-model` **An embedding model.** Add a `SELECTABLE` entry to the
  registry in `backend/shared_configs/embedding_models.py` and to
  `web/src/lib/searchSettings/constants.ts`. Copy an entry of the same provider.
  A new default also needs the model-server image to bake it.
- `investigate-ranking` **Investigate a ranking.** Set
  `OPENSEARCH_EXPLAIN_ENABLED=true` on the API server. Each hit of a hybrid
  query then carries OpenSearch's score breakdown in `SearchHit.explanation`;
  read it at the breakpoint that `OpenSearchDocumentIndex.hybrid_retrieval`
  marks. It slows queries; turn it off after.
- `investigate-stale-acl` **Investigate a stale ACL in search.** Compare
  `last_modified` and `last_synced` on the `document` row. `last_synced` behind
  means the sync has not run or failed; check the light worker. Equal values
  with a wrong chunk mean the writer did not bump `last_modified`
  ([[#bump-last-modified]]).
- `reproduce-reindex` **Reproduce a reindex.** Start a reindex from the Index
  Settings page. Search must keep working during the port. After the swap, the
  old `SearchSettings` row moves to RECLAIMED after the soak, and the row stays.

## Verification

- Unit tests: `backend/tests/unit/onyx/document_index/`.
- External dependency tests: `backend/tests/external_dependency_unit/document_index/`,
  `backend/tests/external_dependency_unit/opensearch/`,
  `backend/tests/external_dependency_unit/search_settings/`, and the sync tests
  in `backend/tests/external_dependency_unit/celery/`.
- Integration tests: `backend/tests/integration/tests/search_settings/` and
  `backend/tests/integration/tests/reindex_port/`.
