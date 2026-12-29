# Backend

Rules for `backend/`. Pre-commit lints enforce the mechanical rules (asserts, direct `requests` and
`httpx` timeouts, datetimes, models, database access, Redis, routes, errors, imports, Celery tasks
and queues, migrations). This file holds what they cannot check.

## Code

- Replace an `assert` in application code with a check that raises: `RuntimeError("Bug: ...")`
  for an internal invariant, `ValueError` for a bad argument or configuration,
  `OnyxError(OnyxErrorCode.INVALID_INPUT, ...)` on a request path, and
  `ConnectorMissingCredentialError` for missing connector credentials.
- Give every HTTP call a finite timeout. Ruff `S113` does not see calls on a `requests.Session`
  or a client object, and Celery cannot stop a worker thread that waits forever.
- Declare owned protocol implementations through explicit inheritance.
- A value that depends only on startup configuration is a module-level constant, not a
  zero-argument function. If the configuration can be invalid, the loader returns `None` and logs,
  so a bad value turns the feature off and does not break imports. Tests patch the constant.
- OpenSearch is the only document index. Celery names that say "vespa" (the `vespa_metadata_sync`
  queue, `check_for_vespa_sync_task`, `onyx.background.celery.tasks.vespa`) sync the document index
  and keep their names for running deployments.
- Every `User` row load computes the user's permissions. Bulk loads use `SKIP_USER_PERMISSIONS`
  from `onyx/db/permissions.py` or select only the columns they need.

## Tool exposure and the prompt cache

The provider caches the prompt from its start, and tool definitions come first. When the DIRECT
tools change between two steps or turns of a chat (a tool added or removed, or a changed name,
description or schema), the provider reads the whole prompt again. A change to the
`execute_code` description, which lists the IMMEDIATE functions, has the same cost.

- Only these tools are DIRECT: the code mode operations (run and wait), tools that suspend
  the turn for the user, control child agents, or render their arguments to the user as the
  model writes them (the visualizer tools and `library_write`), and the Library list, read and
  publish tools beside `library_write`. `DIRECT_TOOLS` in
  `tests/unit/onyx/tools/test_tool_classes.py` gives each one with its reason. Every other tool
  is an IMMEDIATE or DEFERRED code mode function (`CodeModeExposure`).
- In code mode, a DIRECT tool's description names each program function as `tools.<name>`
  (`Tool.call_style`). A DIRECT tool in the `sequence_group` of a program function takes turns
  with the programs of its step.
- The DIRECT tools and the IMMEDIATE set depend only on what is fixed for a chat: the agent
  and its tool configuration, the model family, the chat's user and whether that user is
  signed in, and the deployment's settings. Each tool's `code_mode_exposure` is a class
  attribute.
- These exceptions are accepted, because the user changes them on purpose: the chat's tool
  toggles (web search, open_url and the internal search options), whether the sandbox is
  available, the number of selected models, and the user's memory-tool setting. A request with
  another token than the turn before can also change the set, as the token's scopes decide
  whether the turn has the Library tools.
- Every other tool that can appear or disappear during a chat is DEFERRED: tools that depend
  on files, connections, integration tool lists, the browser extension or the user's skills.
  The model learns about the change from a message that the chat appends, never from a
  changed tool definition or description.
- Tool descriptions and schemas contain no per-turn data, such as dates, counts, user data or
  file lists.

## Celery

- Workers use thread pools, so Celery time limits do not work. Put timeout logic in the task.
- Beat adds `tenant_id` to each task's kwargs. A direct send must pass `tenant_id` itself, because
  `TenantAwareTask` falls back to the default schema without it.
- Work that must happen eventually keeps durable state (a DB row or a `CacheBackend` set) and a
  periodic check that retries it. Best-effort work with a deadline uses
  `send_task(countdown=..., expires=<deadline>)` and rechecks its preconditions when it runs. Keep
  each countdown well under the broker `visibility_timeout`.
- There is no auto-restart. To test a worker change, ask the user to restart the worker.

## Migrations

Run `uv run alembic ...` from `backend/`. Add `-n schema_private` for the multi-tenant chain.
`uv run alembic revision -m "<description>"` creates the file; write the migration by hand.

While you write a migration, use a test for that one migration to check its upgrade, downgrade
and data changes. Delete that test before the PR merges. The suite in
`tests/integration/tests/migrations/` checks the migrations as a whole, so it stays fast as the
number of revisions increases.

- A deploy runs all pending revisions in one transaction. Run DDL that locks an existing table in
  `with_bounded_lock_wait` from `onyx/db/engine/migration_lock_wait.py`. The change inside it must
  not commit, because a retry rolls back to its savepoint.
- A new CHECK or foreign key on an existing table uses `postgresql_not_valid=True`. Commit, then
  `VALIDATE CONSTRAINT`, as `9d8f310ac672` does. The lint does not check that the validation
  happens. On a small table, add it valid inside `with_bounded_lock_wait` and record the table size
  and its writers in the allow marker.
- Add a CHECK constraint only when a race or another writer can break the rule that application
  code keeps. Name that case in a comment.
- Use a concurrent index build when blocked writes would affect users on a large table. Commit
  the deploy transaction first and use a separate AUTOCOMMIT connection, as in `9d8f310ac672`.
  The commit makes the earlier revisions permanent, so the revision must be safe to retry. A
  concurrent build waits for old snapshots across all tenant schemas and can leave an INVALID
  index on failure.
- For a plain index build, use `with_bounded_lock_wait`. Record the expected table size and
  its writers in the blocking-index allow marker.
- For a unique or primary key constraint on a large table, build the unique index concurrently
  and attach it with `ADD CONSTRAINT ... USING INDEX` inside `with_bounded_lock_wait`. For a
  primary key, set the columns to NOT NULL first using a validated CHECK constraint.

### Removing a table or column

Cloud migrates while old API pods and workers still serve traffic. Split the change across releases.

1. Stop all reads and writes to the old object. For a rename, add the new column or table first.
   Keep old writes valid during the transition. Backfill and synchronize data as needed.
   Give a retained NOT NULL column a server default if new writers omit it. Update the kept
   objects in `alembic/env.py` when the model drops a mapping.
2. In the same PR, write the cleanup as a separate Alembic revision with its own ID, upgrade
   and downgrade. Put it in `pending/` beside the chain's `versions/` directory. Use exactly
   `down_revision = None`. Keep the revision self-contained. Describe which reads and writes
   stopped in the docstring. Test it locally against the current head before moving it to
   `pending/`. Alembic does not run pending files.
3. The daily **Review deferred migration drops** workflow opens a draft PR for pending files
   that match both the live Cloud tag and the latest stable self-hosted tag. This gives
   operators a compatible release to upgrade through. A beta does not qualify. The workflow
   sets each parent to the current head. Changes to a pending file must ship again.
4. Before merging, check all API and worker versions, the rollback plan, and self-hosted
   upgrade paths. Remove obsolete exclusions from `env.py`. If another revision merged,
   rebase the cleanup by changing only its parent. To cancel a cleanup, close any draft
   containing it and delete its pending file on main. The next run can propose the rest.
   Keep cleanup on main for a later release. Do not backport it to the transition release.
   Document a required upgrade step if skipping the transition would break an upgrade.

The local hook checks common Alembic calls and SQL. Database Tests also compare PostgreSQL
tables and columns before and after each changed upgrade in both chains. These checks cannot
prove that old writers still satisfy new constraints or that a backfill preserves data.

## Tests

Run pytest from the repo root with `uv run`:

- Unit (`backend/tests/unit`): no services; mock the outside world. Write them only for complex,
  isolated modules.
- External dependency unit (`backend/tests/external_dependency_unit`, with
  `--env-file .vscode/.env`): real Postgres, Redis, S3, OpenSearch and LLMs; call the function
  directly; mock only what is flaky or must be observed.
- Integration (`backend/tests/integration`, with `--env-file .vscode/.env`): a real deployment; do
  not mock Onyx code. Prefer these. Use the fixtures in `conftest.py` (for example `admin_user`) and
  the Manager classes in `common_utils/` instead of raw `requests`. They use the mock LLM server;
  see `backend/tests/integration/README.md`.
- Playwright: see `web/AGENTS.md`.
- A real LLM call in a test takes its model from `backend/tests/common/models.py`: `CI_OPENAI_MODEL` or `CI_ANTHROPIC_MODEL`.

More detail: `backend/tests/README.md`.

## LLM tracing

Every LLM, embedding, rerank, image, voice and intent call opens a generation span tagged with a
value from `LLMFlow` in `backend/onyx/tracing/flows.py`:

- `GenerationContext(flow=LLMFlow.X)` for calls through the shared `LLM` client.
- `llm_generation_span(llm=llm, flow=LLMFlow.X, ...)` for raw provider calls in protocol gateways.
- `traced_llm_call(flow=LLMFlow.X, ...)` for direct SDK, `litellm` or model server calls.

Add a new `LLMFlow` value for a new operation. A flow names the operation, not the provider.
`UNTAGGED_INVOKE` and `UNTAGGED_STREAM` in traces mean a call site lacks a flow; fix it.
