"""add user theme colors

The base color, accent color and contrast a user picks in Appearance settings.
Null follows the workspace theme.

ADD COLUMN of a nullable column with no default rewrites no row. The three adds
run together with a short lock_timeout and retry, so /me and preference saves
do not queue long behind a waiting ALTER TABLE.

Revision ID: c7e3dabc835a
Revises: d2149f6e033c
Create Date: 2026-12-16 12:52:01.205044
"""

import sqlalchemy as sa
from alembic import op

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "c7e3dabc835a"
down_revision = "d2149f6e033c"
branch_labels = None
depends_on = None

_TABLE = "user_preferences"


def upgrade() -> None:
    def add_columns() -> None:
        op.add_column(_TABLE, sa.Column("theme_base_color", sa.String(length=7)))
        op.add_column(_TABLE, sa.Column("theme_accent_color", sa.String(length=7)))
        op.add_column(_TABLE, sa.Column("theme_contrast", sa.Integer()))

    with_bounded_lock_wait(
        op.get_bind(), add_columns, f"Adding theme colors to {_TABLE}"
    )


def downgrade() -> None:
    def drop_columns() -> None:
        op.drop_column(_TABLE, "theme_contrast")
        op.drop_column(_TABLE, "theme_accent_color")
        op.drop_column(_TABLE, "theme_base_color")

    with_bounded_lock_wait(
        op.get_bind(), drop_columns, f"Dropping theme colors of {_TABLE}"
    )
