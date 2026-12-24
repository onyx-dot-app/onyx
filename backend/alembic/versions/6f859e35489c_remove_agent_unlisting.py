"""remove agent unlisting

Sharing replaces persona.is_listed. Before this revision, an unlisted agent
was hidden from everyone except its owners, so each unlisted agent becomes
private and loses its user and group shares. The ORM no longer maps the
column. It stays, with a server default, for the old pods of a rolling
deploy; alembic/pending/0c7e2f5b9a14 drops it.

Downgrade does not restore the deleted shares or the old is_public values.

Revision ID: 6f859e35489c
Revises: a6b6d3d0da83
Create Date: 2026-12-23 16:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "6f859e35489c"
down_revision = "a6b6d3d0da83"
branch_labels = None
depends_on = None

_UNLISTED = "SELECT id FROM persona WHERE is_listed IS FALSE"


def upgrade() -> None:
    op.execute(sa.text(f"DELETE FROM persona__user WHERE persona_id IN ({_UNLISTED})"))
    op.execute(
        sa.text(f"DELETE FROM persona__user_group WHERE persona_id IN ({_UNLISTED})")
    )
    op.execute(sa.text("UPDATE persona SET is_public = false WHERE is_listed IS FALSE"))
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.alter_column("persona", "is_listed", server_default=sa.true()),
        "Adding a default to persona.is_listed",
    )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.alter_column("persona", "is_listed", server_default=None),
        "Removing the default of persona.is_listed",
    )
