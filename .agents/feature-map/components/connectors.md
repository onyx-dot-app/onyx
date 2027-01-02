# Connectors

> The boundary between Onyx and an outside source: the connector interfaces, the
> registry and factory, typed configs with the edit plan, and source gateways. A
> connector yields documents, hierarchy nodes and failures; it never chunks,
> embeds or writes to the index.

**Verified against:** `a4e97fcea1` (2026-10-29)
**Edition:** CE. EE adds the permission-sync callers and the permission-sync
settings probe (`validate_perm_sync`).

---

## User experience

- **An admin adds a connector.** They pick a source, connect an account (a
  token, an OAuth sign-in or a service-account key), and set the scope, such
  as Confluence spaces or Slack channels. On sources with capability checks,
  the form runs the checks before Create ([[connector-capability-checks]]).
  Saving pairs the connector with the account and starts the first index run.
  The status page then shows a document count and the last successful run.
- **Background jobs keep the index current.** An update run fetches new and
  changed documents on a schedule. A prune run removes deleted documents.
- **An admin edits a connector.** The edit page shows a plan before it saves:
  which steps the change needs, such as a full re-index, a scoped backfill or a
  prune. The admin confirms, and the steps run in the background.
- **When it fails.** A wrong credential shows as an error at creation only
  when the source has a settings probe or named checks. Without them, the first
  index run fails or finds nothing. A document that fails to fetch shows in the
  pair's failure list, and the admin can re-index it.
- **A chat user** sees connector documents as search results and citations.

---

## Scope

This component owns the contract between Onyx and every source: the connector
interfaces and document model, the registry and factory, typed configs and
their field policies, the config edit planner, the gateway base, and the source
packages. Per-source rules that the code does not show quickly are in the
per-connector documents, such as [[confluence]], [[slack]], [[google-drive]],
[[microsoft-graph]], [[outlook]] and [[teams]].

Its neighbours own:
- [[connector-capability-checks]]: the named checks on a credential and config.
- [[indexing-pipeline]]: the docfetching loop and everything after a batch.
- [[background-jobs]]: the fetch, prune, hierarchy and re-index tasks.
- [[cc-pairs-and-creds]]: the connector, credential and pair tables,
  encryption, sharing, and the rule for who may use a credential.
- [[permission-sync]] and [[access-control]]: what `external_access` becomes.

---

## Architecture

```
DocumentSource ── registry.py:CONNECTOR_CLASS_MAP ──> ConnectorMapping(module, class, config_class)
                                                       │ class imported lazily on first use
factory.py:instantiate_connector                       │ config_class imported eagerly
  ├─ build_connector_kwargs        stored config -> typed config -> __init__ kwargs
  ├─ personal index credential (integration_connection_id, or a user pair's unlinked credential)?
  │                         yes -> IntegrationTokenConnector.set_integration_token_source; no load_credentials
  ├─ CredentialsConnector?  yes -> set_credentials_provider(DB provider)
  │                         no  -> load_credentials(decrypted JSON); a returned dict is written back
  └─ set_allow_images, set_raw_file_callback
        │
        ├─ docfetching:   ConnectorRunner.run(checkpoint)   -> [[indexing-pipeline]]
        ├─ pruning:       celery_utils.py:extract_ids_from_runnable_connector -> id diff
        ├─ hierarchy:     HierarchyConnector.load_hierarchy
        └─ re-index:      Resolver.reindex(failures)
```

**Two construction paths.** Docfetching, pruning, hierarchy fetching,
targeted re-index, the creation validation and the capability check runner
(`connectors/capability_checks/runner.py`) call `instantiate_connector`. EE
permission sync constructs each class itself in
`ee/onyx/external_permissions/<source>/`, with
`build_connector_kwargs` and `external_permissions/utils.py:credential_json`
([[permission-sync]]). User-file ingestion also builds `LocalFileConnector`
directly. [[#one-credential-path]] gives the rule for a change to construction.

**Interfaces.** A connector subclasses bases in `connectors/interfaces.py`. Prefer
`CheckpointedConnector`: it returns the next checkpoint, so an interrupted
attempt resumes. `ConnectorRunner` runs a `LoadConnector` or `PollConnector` as
one pass with a finished checkpoint, so a failure restarts the window.
`connectors/factory.py:_validate_connector_supports_input_type` accepts a
checkpointed connector for `InputType.POLL` and rejects `InputType.EVENT`.

**Checkpointed slim listing.** `CheckpointedSlimConnector` is optional. It lists
ids with the contract of `CheckpointedConnector`, so a long listing resumes. A
connector can yield `SlimDocumentStub` (`connectors/models.py`): a slim document
with the modified time, mime type, size and a `ListingPayload` that a later
conversion step reads. No worker calls this interface yet. Google Drive is the
only implementer ([[google-drive]]).

**New-parent backfill.** `NewParentBackfillConnector` is optional. It is for a
source whose update run reads a parent (a channel, a space) only over the run's
window. Each run that yields hierarchy nodes links them to the pair
(`backend/onyx/db/hierarchy.py:persist_hierarchy_nodes_for_cc_pair`). When the
link of a node of `backfill_parent_node_type` is new, and the run does not
read that parent from the indexing start, the same transaction queues a
backfill of the parent from the indexing start
(`db/new_parent_backfill.py:request_new_parent_backfill__no_commit`). New
parents join the newest request that waits for its first attempt, up to
`NEW_PARENT_BACKFILL_MAX_PARENTS` parents (`db/backfill_models.py`), so a run
that links thousands of parents adds few requests to the pair's row. The beat
runs a request as it runs the backfill of an edit, and it first folds the
pair's requests of this kind that have had no attempt into one, up to the same
limit (`db/connector_edit_requests.py:create_pending_backfill_attempt__no_commit`).
A backfill does not resume a checkpoint, so the limit is the most reading
that a failed or interrupted attempt loses. Many new parents are a series of
attempts, and a due update run goes between two of them
(`background/celery/tasks/docprocessing/tasks.py:_update_run_goes_first`). The
attempt uses the saved config. It starts from
`build_parent_backfill_checkpoint`, which limits the run to the parents in
`IndexAttempt.backfill_parent_raw_node_ids`. A request that is made during a
port-flow reindex waits in the beat until the swap, as the backfill of an edit
does. A pair queues no backfill until one complete run has linked its parents
(`ConnectorCredentialPair.hierarchy_nodes_linked`). Slack ([[slack]])
and DealCloud implement it. DealCloud's parent is the folder of an object
(`connectors/dealcloud/connector.py:build_parent_backfill_checkpoint`).

**Permission fetching.** Two interfaces return `external_access` for EE
permission sync ([[permission-sync]]). `SlimConnectorWithPermSync` lists every
id with its access. An id listed only to protect documents from pruning has
`external_access=None`, and the source's doc sync skips it: Gmail lists a
thread that holds only group mail this way, because indexing builds the group
documents and no document for the thread. Doc sync needs the interface
(`ee/onyx/external_permissions/utils.py:generic_doc_sync`), and prune uses it
when the connector has no plain slim listing.
`CheckpointedConnectorWithPermSync` fetches documents with their access.
Docfetching asks for it on a perm-synced pair's first index or a run from the
beginning, when the source's doc sync config sets `initial_index_should_sync`.
`connectors/connector_runner.py:ConnectorRunner` then raises when the connector
does not implement it.
A run that does not read permissions gives `external_access=None` on its
hierarchy nodes, never an invented public or empty access.
`onyx/db/hierarchy.py:upsert_hierarchy_node` then keeps the stored node
access. A new node is private, or public on a PUBLIC pair.

**Checkpoints.** `background/indexing/run_docfetching.py` loops while `checkpoint.has_more`. It
starts from `build_dummy_checkpoint` for a run from the beginning, a backfill
(a backfill of new parents starts from `build_parent_backfill_checkpoint`),
a run after a successful attempt, or a config whose
`connectors/config_hash.py:compute_connector_config_hash` changed since the last attempt.
Otherwise it resumes the latest checkpoint of a failed attempt with the same
window and config hash
(`background/indexing/checkpointing_utils.py:get_latest_valid_checkpoint`).

**Pruning.** The prune task lists the source's ids and deletes every indexed
id that is not in the list. `extract_ids_from_runnable_connector` uses the slim
listing when the connector has one. Otherwise it runs a full load, poll or
checkpoint pass, which downloads every body. Ids from `ConnectorFailure` items
are kept, so a document that failed to fetch is not pruned. A failure with an
`EntityFailure` means the listing is incomplete, so the prune deletes nothing
and fails (`background/celery/tasks/pruning/tasks.py:_incomplete_listing_reason`).

**Typed config.** Each `ConnectorMapping` carries a `ConnectorConfig`
subclass whose fields mirror the `__init__` kwargs, with `extra="forbid"`. A
config can inherit a `CredentialBinding` for fields that depend on the account,
such as a site URL. `connectors/factory.py:validate_credential_binding` checks
them against what the credential records. [[cc-pairs-and-creds]] describes the
rule for using another user's credential
(`connectors/factory.py:credential_use_refusal`). Related sources can share one
stored credential, and `to_source_credential_json` converts it to the source's
own keys first.

**Config edits.** An edit computes a plan before it saves
(`server/documents/connector_edit.py`). `connectors/config_diff.py:classify_config_change`
classes each changed field by its `FieldPolicy`, and `connectors/edit_plan/planner.py`
maps the class to steps: IDENTITY (in the document id) needs a full re-index
and a prune; BEHAVIOR needs a full re-index; COSMETIC needs nothing. A SCOPE
field that widens needs a scoped backfill, or a full re-index when the source
cannot run a window. A SCOPE field that narrows needs a prune, and an unknown
direction makes the admin pick. A planning rule (`connectors/planning_rule_registry.py`)
handles mode fields that change what other fields mean. `connectors/edit_plan/apply.py`
writes the state and the steps in one transaction, and beat tasks run the
steps. During a port-flow reindex, a Full Re-index or a backfill is refused with
CONFLICT. Such a run fetches documents with old source timestamps into PRESENT,
and the incremental FUTURE polls never ask for those, so they would be missing
from the new index ([[document-index]]). The check is
`db/search_settings.py:raise_if_port_reindex_in_progress`, on an edit plan
with a full re-index or backfill step and on a run-once from the beginning
(`server/documents/connector.py:trigger_indexing_for_cc_pair`). A request that
is already queued waits in the beat, untouched, until the swap
(`background/celery/tasks/docprocessing/tasks.py:_kickoff_indexing_tasks` and
`_try_creating_pending_backfill`), and then runs on the new index. A reindex
cannot start while such a run is in progress
(`db/search_settings.py:cc_pairs_with_full_run_in_progress`). A stored plan
applies only to the pair state it was computed from
(`connectors/edit_plan/store.py:ensure_base_state_matches`).

**Pushed events.** A source that pushes instead of being polled declares one
`WebhookSourceSpec` (`onyx/connectors/event_inbox/source_registry.py`): a
parser, a signature verifier, and an optional handshake responder. Deliveries
become rows in `connector_event_inbox` (`onyx/db/connector_event_inbox.py`),
keyed `(pair, event_key)` so a redelivery writes nothing, and
`EventInboxConnector` (`onyx/connectors/event_inbox/connector.py`) drains them
inside an ordinary docfetching run. A claim takes every due row of each
document it touches, not a flat row count, and claims for one pair are
serialized, so one document never splits across batches or attempts. The
drain keeps only the newest change per document: `claim_events` picks it in
SQL and loads only the winners, and `superseded_by_newer_events` checks it
against rows earlier claims took. An event pair has no poll interval:
`background/celery/tasks/docprocessing/utils.py:should_index` runs it when
its inbox holds a due or unsettled row (`event_pair_has_work`), whatever its
`refresh_freq`. After a failed attempt it waits a fixed backoff before the
next run. The factory returns
that drain for an
`EVENT` pair, so the source's own connector class is never loaded, and the run
injects the pair and attempt ids because neither is stored config. One
consequence: the probes dispatch on the connector class
(`ee/onyx/connectors/perm_sync_valid.py:_VALIDATOR_BY_CONNECTOR_CLASS`), so an
event pair runs neither the source's `validate_perm_sync` nor its
`validate_connector_settings`. Both pass silently rather than failing.

A spec gets one `POST /webhook/<slug>` on the webhook server
(`onyx/webhook_server/routes.py`), built at startup. The route exists whether
or not the source is set up; what opens it is an active `EVENT` pair, because
without one there is no ACL to attribute a document to
([[#handshake-after-verification]] governs the order within it). A source's
parser, verifier and responder are each contained: the parser and responder
answer 400 and the verifier 401, because a 5xx makes a provider retry a body
that will never parse. A delivery belongs to the active pair whose secret it verifies
against, so each account of a source signs with its own; an unsigned source
serves one pair and refuses a delivery when several are active. Single tenant only; the webhook server refuses to start under
`MULTI_TENANT`.

A handler is given the pair's decrypted credential JSON alongside the row
(`onyx/connectors/event_inbox/credentials.py:pair_secrets`), so a provider
that pushes a link rather than a body can fetch it. That fetch is why the
claim session closes before any handler runs, and why a failed handler
returns to the queue with backoff until `MAX_EVENT_ATTEMPTS`, then fails: a
timeout is not a payload the next run will also reject. A claim whose index
attempt was deleted is released for the same reason -- nothing else would
ever settle it, and `claim_events` reads only PENDING rows. An attempt that
ends `COMPLETED_WITH_ERRORS` completes the rows whose documents stored and
retries the rest the same bounded way, by its `IndexAttemptError` rows.

Every write of a connector for a registered event source stores `input_type`
as `EVENT` whatever the caller sent
(`onyx/db/connector.py:_settle_event_input_type`, called from both
`create_connector` and `update_connector`), because the registry settles it
and a client cannot know. A pair stored as `poll` would never drain its
queue, and would look healthy doing it, whether it was created that way or
edited into it.

**Source gateways.** A source can put every remote call in one
`SourceOperations` subclass in `<source>/source_operations.py`, which indexing,
EE permission sync and capability checks all call. To list them, run
`git ls-files 'backend/onyx/connectors/*/source_operations.py'`.

**Spreadsheets.** A connector turns a tabular file into sections with
`connectors/cross_connector_utils/tabular_section_utils.py:tabular_file_to_sections`.
With `SKIP_SPREADSHEET_CONTENT` on, it passes `skip_content`, and the file
becomes one placeholder text section. The placeholder is part of the content
hash, so a change to the setting re-indexes each file on its next fetch. Pass
the setting at every extraction site; list them with
`git grep -n 'skip_content=' -- backend/onyx/connectors`. [[indexing-pipeline]]
owns the chunking of the sections.

**Storage files.** An object-storage connector builds each `Document` from a
downloaded file with
`connectors/cross_connector_utils/storage_file_document.py:build_storage_file_document`.

---

## Contracts and traps

1. `slim-listing-raises-on-auth-failure` **A slim listing must raise on an auth
   or fetch failure, never return a short or empty list.** The prune diff in
   `background/celery/tasks/pruning/tasks.py:connector_pruning_generator_task` has no minimum-count or
   ratio check, because a user can delete most or all of a source. An empty
   listing deletes every document of the pair. Only an exception or an
   `EntityFailure` aborts the prune.
   [[google-drive]] raises when a requested target is visible to no user.
   SharePoint and Airtable pass `fail_on_error=True` on their prune listings,
   so a site, drive, page set, base or table that perm sync or indexing skips
   aborts the prune instead. SharePoint still skips a site or page set that
   Graph refuses for good (403, 404, 423): it was unshared or locked, so the
   prune deletes its documents. The file connector's prune listing
   (`connectors/file/connector.py:LocalFileConnector.retrieve_all_slim_docs`) keeps the id
   of a file that failed to process, and raises when the zip metadata that
   sets document ids is unreadable.
2. `slim-and-index-same-ids` **The slim listing must return the same id set as
   the indexing pass.** An id the slim pass omits is pruned. An id the main
   pass never indexes leaves a row with `chunk_count IS NULL`, unless the
   listing gives it no access and the source's doc sync skips it (Permission
   fetching). This applies to
   `include_attachments` too: gate both passes on the flag
   (`backend/onyx/connectors/README.md`). The flag defaults to `False`, except
   on a connector that indexed attachments before it had the flag: its stored
   rows have no key, so it defaults to `True`.
3. `stable-document-id` **`Document.id` must be stable across runs.** It is the
   dedup key. An id built from a mutable field creates a duplicate document on
   every run.
4. `failure-id-is-document-id` **`DocumentFailure.document_id` must equal the
   `Document.id`, not a native source id.** The docprocessing task,
   `background/indexing/run_targeted_reindex.py` and the prune failure guard
   (`background/celery/celery_utils.py:_get_failure_id`) compare it with
   document ids. A mismatch breaks targeted re-index and lets prune delete the
   document. Copy an existing connector's failure site.
5. `checkpoint-compatible` **A checkpoint must round-trip through
   `validate_checkpoint_json`, and the dummy checkpoint must have
   `has_more=True`.** Otherwise the docfetching loop never starts. Saved
   checkpoints of in-flight attempts outlive a deploy: a change to a
   checkpoint's fields makes them unreadable, and
   `background/indexing/checkpointing_utils.py:get_latest_valid_checkpoint`
   then logs the error and starts the attempt over from the dummy checkpoint.
   Accept the old shape with a field alias, as
   `connectors/sharepoint/connector.py:SharepointConnectorCheckpoint` does.
6. `honor-time-window` **Honor the `start` and `end` window.** A poll or
   checkpointed connector that ignores it re-reads everything or misses
   changes. The event drain is the exception: its queue holds exactly the
   reported changes. A slim listing that filters by the indexing start must set
   `slim_listing_honors_indexing_start`. Prune then lists only documents from
   that date, and deletes older ones
   (`connectors/interfaces.py:prune_listing_honors_indexing_start`). A dated
   listing omits unchanged folders, so
   `background/celery/tasks/pruning/tasks.py:_get_live_hierarchy_node_ids` keeps the hierarchy nodes
   above each kept document. A source filter with only day precision must
   filter exact times on the client. IMAP `SEARCH SINCE/BEFORE` compares
   only the date of `INTERNALDATE`, in the server's timezone.
   `connectors/imap/connector.py:_fetch_email_ids_in_mailbox` searches one
   extra day on each side, then keeps messages whose `INTERNALDATE` is in
   `[start, end)`.
7. `one-credential-path` **Pick one credential path.**
   `connectors/factory.py:instantiate_connector` calls `set_credentials_provider` for a `CredentialsConnector` and
   `load_credentials` for the others. A personal index credential (a user pair
   of a template) holds no secret: the connector must be an
   `IntegrationTokenConnector`, and it gets an `IntegrationTokenSource`
   (`connectors/personal_index/token_source.py`) that reads the user's
   integration connection through `ensure_fresh_connection`. A connector that implements the provider
   path makes `load_credentials` raise `NotImplementedError`, as Confluence and
   Slack do. Entering the provider takes its lock. When the provider's
   `is_dynamic()` is true, wrap each renewal in `with <provider>:`, or
   parallel attempts race on a refresh
   (`connectors/interfaces.py:CredentialsProviderInterface`). The
   [[confluence]] gateway shows the pattern. EE permission sync does not call
   `instantiate_connector`, so a change to construction (the credential
   write-back, `set_allow_images`, the raw-file callback) does not reach it.
   Check each perm-sync builder too.
8. `field-policy-required` **Each config field needs a `FieldPolicy`.** A field
   without one counts as BEHAVIOR, so every edit of it forces a full re-index.
   `tests/unit/onyx/connectors/test_config_diff.py` asserts that
   `connectors/config_diff.py:build_field_policy_report` is empty, and
   `tests/unit/onyx/connectors/test_connector_config_models.py` asserts that the config mirrors the
   `__init__` kwargs. Config modules must stay light to import, because the
   registry imports all of them.
9. `url-ids-need-normalize-url` **A connector whose document ids are URLs
   should override `normalize_url`**
   (`connectors/interfaces.py:BaseConnector.normalize_url`). The open-URL tool
   (`tools/tool_implementations/open_url/url_normalization.py`) uses it to map
   a pasted URL to an indexed document ([[web-search]]). A connector that
   prefixes its ids and shares another source's URLs (Jira Service Management
   on Jira URLs) cannot be reached that way. The open-URL normalizer adds its
   prefixed id as an extra candidate.
10. `gateway-fenced-and-thread-safe` **A gateway is fenced at import time, must
    be thread safe, and returns plain data.** The class shape
    (`connectors/source_operations.py:SourceOperations.__init_subclass__`) fails
    at import. `tests/unit/onyx/connectors/test_source_operation_import_fence.py`
    keeps the SDKs in `sdk_modules` out of other files, and
    `tests/unit/onyx/connectors/test_source_operation_coverage.py` needs a check
    for each new operation or an `untested="<reason>"` stamp. Nothing enforces thread safety, and the check runner calls one gateway from
    parallel checks: follow the rules in the
    `connectors/source_operations.py:SourceOperations` docstring. An operation
    must never return an SDK object. Lazy SDK objects (PyGithub attributes,
    office365 fluent chains) make network calls outside the gateway when a
    caller reads them.
11. `hierarchy-before-documents` **Hierarchy nodes must arrive before the
    documents under them.** `connectors/connector_runner.py:ConnectorRunner`
    flushes pending nodes before each document batch and at the end.
    Docfetching (`background/indexing/run_docfetching.py`) caches each node
    batch, then resolves each document's parent from that cache. A parent it
    cannot find becomes the SOURCE root, with no error. Yield a parent node
    before its documents, and keep this order in any change to the runner's
    batching.
12. `realm-not-in-config` **The account realm never reaches the connector
    config.** The realm (site, host or subdomain) is stored in the credential
    only. The add-connector form shows it as a form-only field
    (`web/src/lib/connectors/utils.ts:formOnlyFieldNames`) to fill a new account
    and filter saved accounts. Every request that sends form values as config
    goes through `web/src/lib/connectors/utils.ts:withoutFormOnlyFields`. A new
    call site that skips it fails validation, because typed configs use
    `extra="forbid"`.
13. `handshake-after-verification` **A webhook handshake responder runs only
    after the signature verifies.** A responder answers a provider's
    endpoint-validation challenge with the shared secret applied to
    caller-chosen input, so running it on an unverified request is a signing
    oracle: ask for the secret over the exact message the verifier checks,
    then replay the answer as a signature. `WebhookSourceSpec` offers no way
    to reverse the order, and `onyx/webhook_server/routes.py` calls the
    responder after `spec.verifier`. A provider that signs challenges
    differently needs its own challenge verifier, not an earlier responder.
14. `first-link-queues-parent-backfill` **The first link of a parent to a pair
    is the only signal for its backfill.** A path that links such a node and
    does not ask hides the parent: later runs find the link and queue
    nothing. So `new_parent_backfill` is a required argument of
    `backend/onyx/db/hierarchy.py:persist_hierarchy_nodes_for_cc_pair`, and
    `connectors/factory.py:source_new_parent_backfill` builds it for a
    `NewParentBackfillConnector` source. A caller passes None only when its
    run and the update runs after it read the parent from the indexing
    start: a first index, a run from the beginning, and the backfill of an
    edit that goes from the indexing start to the window of the update runs
    (`background/indexing/run_docfetching.py:_new_parent_backfill`). A
    backfill of new parents passes None too, because it reads only linked
    parents. An update run asks, and so does the backfill of an edit over a
    part of the history (an earlier indexing start). The conversion of an
    attempt's stubs asks as the attempt does. Pruning, the retry of failed
    documents and the hierarchy fetch read no parent in full, so they ask
    for every new parent.
    A link shows a new parent only after one complete run has linked the
    pair's parents. `ConnectorCredentialPair.hierarchy_nodes_linked` records
    that, and the request reads it under the pair's row lock: docfetching
    sets it when a run that is not a backfill reads to the end, and the
    migration sets it for a pair that has a link and a successful index.
    Without it, a pair from a version that stored no links (before March
    2026) would backfill every parent on its first update. The connector
    yields a parent's node only when the run can read the parent, and the
    backfill run skips a parent that it cannot open: the request retries
    until a run succeeds. The request ends when its attempt succeeds, also
    for a parent that the attempt skipped. If that parent opens again while
    its link is there (before a prune removes it), no run asks again, and its
    older documents need a full re-index. The requests that the beat folds
    into one attempt fail and retry as one.
    The request takes the pair's row with FOR NO KEY UPDATE, because
    two writers that hold the key share lock of their link inserts would
    deadlock on FOR UPDATE.

---

## Decisions

- **The registry stores module paths, not classes.** Importing the registry
  must not import every source SDK. The cost: a missing entry raises
  `ConnectorMissingException` when a pair first runs, not at import.
- **Stored configs that fail validation still run.** Rows written before typed
  configs may not conform, so `build_connector_kwargs` logs a warning and passes
  them through. An upgrade does not break running pairs. The exception is a
  playground limit: a stored web pair in recursive mode, or with a sitemap
  over the playground's page limit, stops at `WebConnector.__init__`
  ([[rate-and-usage-limits]]).

---

## Known issues

- **A model swap can lose pushed events.** `check_for_indexing` can run a
  PRESENT and a FUTURE attempt for one pair, and both drain
  `connector_event_inbox`. The claim is exclusive, so whichever attempt takes
  a row indexes it into its own index alone and the other index never sees
  that change. A polled source re-reads and recovers; a queue consumed once
  does not. Unreachable while no source is registered. Resolve it before the
  first one is: either scope the claim per index, or keep event pairs out of
  the two-run path.
- **A delete event leaves its document indexed.** A handler returns None for
  a delete, so the row settles and nothing removes the document. An event
  pair has no prune run either. Resolve it before a source that reports
  deletes ships.
- **`backend/onyx/connectors/README.md` lags the code.** It names `connectors/factory.py`
  for the source mapping (in `connectors/registry.py`) and omits configs and gateways.
  Do not follow it as the add-a-connector checklist; use the recipe below.
- **`SourceOperations` is opt-in.** Many sources still call their SDK inline,
  so the one-gateway guarantee holds only for sources with a
  gateway module.

---

## Dependencies

- [[cc-pairs-and-creds]]: stored config, credential JSON and the credential use rule.
- [[file-store-and-user-files]]: `RawFileCallback` staging and file text extraction.
- [[editions-and-gating]]: EE permission-sync probes load through `fetch_ee_implementation_or_noop`.

---

## Recipes

- `new-connector` **A new connector.** Copy the `youtrack` source. List the sources in
  `connectors/registry.py:CONNECTOR_CLASS_MAP`. Add a `DocumentSource` member,
  a package with the connector class and a config module whose fields carry a
  `FieldPolicy` ([[#field-policy-required]]), and a registry entry. Implement
  `CheckpointedConnector` and a slim listing that raises on auth failure
  ([[#slim-listing-raises-on-auth-failure]], [[#slim-and-index-same-ids]]).
  Register named capability checks ([[connector-capability-checks]]) or
  override `validate_connector_settings`; a source with neither gets no check
  at creation. With named checks, pairing does not run the settings probe
  (`connectors/factory.py:validate_proposed_pairing`). To find every registration point, run
  `git grep -il youtrack -- backend web` and repeat each hit that is not in the
  source's own package. A config with a `CredentialBinding` also needs
  `backend/scripts/generate_credential_bound_fields.py` run again. For
  permission sync, implement the permission interfaces (Architecture,
  Permission fetching). A connector that subclasses another (`jira_service_management`
  extends `jira`) needs a `[[contract.exception]]` in `backend/lint/import_boundaries.toml`.
  Add daily tests and a docs page
  (`documentation/AGENTS.md`).
- `source-gateway` **A source gateway.** Copy
  `connectors/youtrack/source_operations.py:YouTrackSourceOperations`; list the gateways with
  `git ls-files 'backend/onyx/connectors/*/source_operations.py'`. Subclass
  `SourceOperations`, declare `source`, `sdk_modules` and `config_keys`, and
  stamp every public method ([[#gateway-fenced-and-thread-safe]]).
- `oauth-sign-in` **An OAuth sign-in.** Implement `OAuthConnector`. The generic
  `/connector/oauth/*` routes find every subclass in `onyx.connectors`
  (`server/documents/standard_oauth.py:_discover_oauth_connectors`), so no
  route change is needed. Do not copy Google Drive or Gmail, which have their
  own routes in `server/documents/connector.py`.
- `config-field` **A config field.** Add it to `__init__` and the config with a `FieldPolicy`,
  plus `depends_on` or a planning rule when a mode field changes its meaning.
  Copy a source with a planning rule; list them in `connectors/planning_rule_registry.py`.
- `investigate-prune-deletions` **Investigate documents that left the index after a prune.** Find the prune
  run in the backend log directory by the "Pruning set collected" line, which gives
  `docs_to_remove`. A large count with no error means the listing returned
  less than it should: an auth failure that returned empty
  ([[#slim-listing-raises-on-auth-failure]]), a slim pass that differs from the
  index pass ([[#slim-and-index-same-ids]]), or a listing that honors the
  indexing start ([[#honor-time-window]]). To reproduce, delete one document at
  the source and select **Manage Index > Prune Docs Now** on the connector page
  (`POST /api/manage/admin/cc-pair/{id}/prune`). Only that document must leave the index.
- `investigate-unrepaired-failure` **Investigate a failed document that re-index never repairs.** Compare the
  failure's `document_id` with the indexed `Document.id`
  ([[#failure-id-is-document-id]]). A source-native id never matches.

---

## Verification

- Unit tests: `backend/tests/unit/onyx/connectors/`, with the gateway harnesses
  in `tests/unit/onyx/connectors/source_operation_harnesses.py` (import fence and check coverage over every
  registered gateway).
- External dependency tests: `backend/tests/external_dependency_unit/connectors/`
  and the prune tests in `backend/tests/external_dependency_unit/celery/`.
- Integration tests: `backend/tests/integration/tests/connector_edit/` and
  `backend/tests/integration/tests/pruning/`.
- Daily tests against live sources: `backend/tests/daily/connectors/`.
