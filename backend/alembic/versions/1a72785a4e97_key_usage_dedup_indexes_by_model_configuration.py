"""key usage dedup indexes by model configuration

Revision ID: 1a72785a4e97
Revises: 0437efc9ed01
Create Date: 2026-10-30 12:05:00.000000

Adds COALESCE(model_configuration_id, 0) to uq_user_usage_dims and
uq_system_usage_dims, so two configurations sharing (model, provider) roll up
into separate rows. COALESCE because Postgres before 15 has no NULLS NOT
DISTINCT; the upserts name the same expression as their conflict target.

The indexes are rebuilt without CONCURRENTLY, inside the schema's migration
transaction. A concurrent build waits for the table's writers and then for
every transaction in the database, in all schemas, whose snapshot is older
than its second scan. A multi-tenant deployment runs this revision once per
tenant schema, so those waits add up. A plain rebuild waits only for
transactions that lock user_usage.

user_usage holds one row per actor, day, model, flow, provider, incognito mode
and model configuration that had LLM calls. No job deletes old rows, so the
table grows with active users and days, not with calls. For example, 1,000
users who each use two models in one flow every day add about 700k rows a
year. A large self-hosted deployment with 10,000 such users adds about 7M rows
a year. On 7M rows each index build takes about 5 seconds.

A background recorder in each API server and worker writes user_usage. LLM
calls put their usage in its buffer and do not wait for the write, which runs
every few seconds. An admin who resets a user's usage or deletes a user also
writes. The build blocks these writes until the schema's migration
transaction commits, after the later revisions of the run. Users do not
notice the blocked recorder writes: the buffer holds the usage until the write
completes. The buffer is bounded, so if it fills first, the recorder drops new
samples. The admin requests wait for the commit.

The rebuild drops the old uq_* index, and the downgrade locks the table. Both
take an ACCESS EXCLUSIVE lock, so reads of user_usage also wait until the same
commit. When a spending limit exists, the checks in
onyx/server/query_and_chat/token_limit.py read the table before each LLM
request: chat, search, Slack bot answers, scheduled tasks and gateway calls.
The admin usage views, exports and limit resets also read it. These requests
wait for the index builds and the later revisions of the run.

All pending revisions of a schema share one transaction, so the locks of
earlier revisions stay held while the rebuild waits for its lock. Other queries
on user_usage also queue behind a waiting lock request. The rebuild therefore
runs through with_bounded_lock_wait. Each attempt waits at most 5 seconds for a
lock. After a lock timeout, the attempt's savepoint rolls back and the rebuild
tries again, up to 6 attempts in about 40 seconds. This rides out a transaction
that holds user_usage for a few seconds, such as a worker that the deploy has
not stopped yet. When the last attempt times out, the migration fails and the
schema's migration transaction rolls back, so a rerun starts from the same
indexes.

A schema can hold a uq_*_swap index, valid or INVALID, from a CONCURRENTLY build
of this revision that did not finish. The upgrade and downgrade drop it.
"""

import sqlalchemy as sa
from alembic import op
from pydantic import BaseModel

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "1a72785a4e97"
down_revision = "0437efc9ed01"
branch_labels = None
depends_on = None

MODEL_KEY = "COALESCE(model_configuration_id, 0)"
LEFTOVER_SUFFIX = "_swap"


class _DedupIndex(BaseModel):
    name: str
    columns: list[str]
    predicate: str


_USER_COLUMNS = ["user_id", "window_start", "model", "flow", "provider", "incognito"]
_SYSTEM_COLUMNS = ["system_attribution", "window_start", "model", "flow", "provider"]

NEW_INDEXES = [
    _DedupIndex(
        name="uq_user_usage_dims",
        columns=[*_USER_COLUMNS, MODEL_KEY],
        predicate="actor_kind = 'USER'",
    ),
    _DedupIndex(
        name="uq_system_usage_dims",
        columns=[*_SYSTEM_COLUMNS, MODEL_KEY],
        predicate="actor_kind = 'SYSTEM'",
    ),
]
OLD_INDEXES = [
    _DedupIndex(
        name="uq_user_usage_dims",
        columns=_USER_COLUMNS,
        predicate="actor_kind = 'USER'",
    ),
    _DedupIndex(
        name="uq_system_usage_dims",
        columns=_SYSTEM_COLUMNS,
        predicate="actor_kind = 'SYSTEM'",
    ),
]

# Rows that differ only by model_configuration_id collide on the old indexes;
# fold each group into its lowest id before rebuilding them.
_MERGE_SPLIT_ROWS = """
WITH groups AS (
    SELECT
        MIN(id) AS keep_id,
        SUM(input_tokens) AS input_tokens,
        SUM(output_tokens) AS output_tokens,
        SUM(cache_read_tokens) AS cache_read_tokens,
        SUM(cache_creation_tokens) AS cache_creation_tokens,
        SUM(cost_cents) AS cost_cents,
        ARRAY_AGG(id) AS ids
    FROM user_usage
    GROUP BY actor_kind, user_id, system_attribution, window_start, model, flow,
        provider, incognito
    HAVING COUNT(*) > 1
),
merged AS (
    UPDATE user_usage AS u
    SET input_tokens = g.input_tokens,
        output_tokens = g.output_tokens,
        cache_read_tokens = g.cache_read_tokens,
        cache_creation_tokens = g.cache_creation_tokens,
        cost_cents = g.cost_cents
    FROM groups AS g
    WHERE u.id = g.keep_id
)
DELETE FROM user_usage AS u
USING groups AS g
WHERE u.id = ANY(g.ids) AND u.id <> g.keep_id
"""


def _rebuild(indexes: list[_DedupIndex], want_model_key: bool) -> None:
    bind = op.get_bind()
    for index in indexes:
        op.drop_index(
            f"{index.name}{LEFTOVER_SUFFIX}", table_name="user_usage", if_exists=True
        )
        definition = bind.execute(
            sa.text(
                "SELECT pg_get_indexdef(indexrelid) FROM pg_index "
                "WHERE indexrelid = to_regclass(:name) AND indisvalid"
            ),
            {"name": index.name},
        ).scalar_one_or_none()
        if definition is not None and ("model_configuration_id" in definition) == (
            want_model_key
        ):
            continue
        op.drop_index(index.name, table_name="user_usage", if_exists=True)
        op.create_index(  # migration-design: allow blocking-index - user_usage grows with active users and days, not with calls, and is mostly written by the background usage recorder; the lock lasts until this schema's migration commits
            index.name,
            "user_usage",
            [sa.text(column) for column in index.columns],
            unique=True,
            postgresql_where=sa.text(index.predicate),
        )


def upgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: _rebuild(NEW_INDEXES, want_model_key=True),
        "Rebuilding the user_usage dedup indexes",
    )


def downgrade() -> None:
    def merge_and_rebuild() -> None:
        # Locked before the merge, so no writer adds a split row before the rebuild.
        op.execute(sa.text("LOCK TABLE user_usage IN ACCESS EXCLUSIVE MODE"))
        op.execute(sa.text(_MERGE_SPLIT_ROWS))
        _rebuild(OLD_INDEXES, want_model_key=False)

    with_bounded_lock_wait(
        op.get_bind(), merge_and_rebuild, "Rebuilding the user_usage dedup indexes"
    )
