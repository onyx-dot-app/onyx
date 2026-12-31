"""add index on document external_user_group_ids

Revision ID: e4b82d6f1a93
Revises: b7d1e4a92c36
Create Date: 2026-12-30 11:00:00.000000

Adds a GIN index on document (external_user_group_ids). When a group becomes
public or stops being public, external group sync finds the documents of the
cc-pair that grant access to it. Without the index, one statement reads every
document of the cc-pair, also when none matches. With 1.2M documents in the
cc-pair that took 6s to 22s on a local database, and a larger deployment passed
the 60s statement_timeout of its role, which failed the whole group sync.

The index is built without CONCURRENTLY, inside the schema's migration
transaction, as in c828aae2888b. The build blocks writes to document until that
transaction commits. Reads continue. Almost all writes come from background
jobs. An admin who changes the boost or the hidden flag of a document waits for
the build. A concurrent build would instead wait for every older transaction in
the database, once per tenant schema. The build took 25s at 3.4M documents.
It runs with no statement_timeout, because a limit on the role would otherwise
fail the deploy.

A deployment can create this index by hand before it upgrades. A valid index
with this name is kept. An invalid one, left by an interrupted concurrent
build, is dropped and built again.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "e4b82d6f1a93"
down_revision = "b7d1e4a92c36"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_document_external_user_group_ids"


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
    bind = op.get_bind()

    def build_index() -> None:
        state = _index_state(INDEX_NAME)
        if state is True:
            return
        if state is False:
            op.drop_index(INDEX_NAME, table_name="document")
        bind.execute(sa.text("SET LOCAL statement_timeout = 0"))
        op.create_index(  # migration-design: allow blocking-index - almost all document writes come from background jobs, and only a rare admin edit of boost or hidden waits; 25s at 3.4M rows; the lock lasts until this schema's migration commits
            INDEX_NAME,
            "document",
            ["external_user_group_ids"],
            postgresql_using="gin",
        )

    with_bounded_lock_wait(bind, build_index, f"Building {INDEX_NAME}")
    bind.execute(sa.text("SET LOCAL statement_timeout = DEFAULT"))


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_index(INDEX_NAME, table_name="document", if_exists=True),
        f"Dropping {INDEX_NAME}",
    )
