"""add index on document doc_updated_at

Revision ID: c828aae2888b
Revises: f7b1d4c6e5a0
Create Date: 2026-11-20 13:59:21.894969

Adds a btree index on document (doc_updated_at DESC NULLS LAST, id DESC). The
postgres_query tool filters documents by updated date and pages them in this
order. Without the index, a date filter on a large connector joins every
document of that connector first: on a deployment with 516k Google Drive
documents, a 7-day listing took about 20s and hit the tool's statement timeout.

The index is built without CONCURRENTLY, inside the schema's migration
transaction. The build blocks writes to document until that transaction
commits, after the later revisions of the run. Reads continue. Background
indexing, permission sync and pruning write document; users do not wait on
these writes. Most tenant schemas hold few documents, and at 4M rows the build
takes seconds. A concurrent build would instead wait for every older
transaction in the database, once per tenant schema. The build runs in
with_bounded_lock_wait, so a writer that holds the table for a few seconds
does not fail the schema.

A valid index with this name is kept. An invalid one, left by an interrupted
concurrent build, is dropped and built again.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "c828aae2888b"
down_revision = "f7b1d4c6e5a0"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_document_doc_updated_at_id"


def _index_state(name: str) -> bool | None:
    """None when the index does not exist, otherwise pg_index.indisvalid.

    An interrupted concurrent build of the index leaves it invalid.
    """
    return (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT i.indisvalid FROM pg_index i "
                "WHERE i.indexrelid = to_regclass(:name)"
            ),
            {"name": f'"{name}"'},
        )
        .scalar_one_or_none()
    )


def upgrade() -> None:
    def build_index() -> None:
        state = _index_state(INDEX_NAME)
        if state is True:
            return
        if state is False:
            op.drop_index(INDEX_NAME, table_name="document")
        op.create_index(  # migration-design: allow blocking-index - document writes come from background jobs that users do not wait on; seconds at 4M rows; the lock lasts until this schema's migration commits
            INDEX_NAME,
            "document",
            [sa.text("doc_updated_at DESC NULLS LAST"), sa.text("id DESC")],
        )

    with_bounded_lock_wait(op.get_bind(), build_index, f"Building {INDEX_NAME}")


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_index(INDEX_NAME, table_name="document", if_exists=True),
        f"Dropping {INDEX_NAME}",
    )
