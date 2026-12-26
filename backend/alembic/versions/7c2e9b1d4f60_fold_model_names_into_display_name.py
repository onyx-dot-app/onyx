"""fold model names into display_name

Revision ID: 7c2e9b1d4f60
Revises: fdd2317444f2
Create Date: 2026-12-07 14:10:00.000000

`model_configuration.display_name` is now the admin's name for a model, or
null to show the model's suggested name, which the API computes when it reads
the model. This revision copies each admin name from `custom_display_name`
into `display_name`. Rows with no admin name keep their stored `display_name`.

`custom_display_name` stays only for older Terraform providers; a later
revision drops it. The downgrade copies `display_name` back into each custom
name that is set, so a rename saved after the upgrade survives the rollback.
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "7c2e9b1d4f60"
down_revision = "fdd2317444f2"
branch_labels = None
depends_on = None


_model_configuration = sa.table(
    "model_configuration",
    sa.column("display_name", sa.String),
    sa.column("custom_display_name", sa.String),
)


def upgrade() -> None:
    custom_name = sa.func.trim(_model_configuration.c.custom_display_name)
    op.execute(
        _model_configuration.update()
        .where(custom_name != "")
        .values(display_name=custom_name)
    )


def downgrade() -> None:
    # The previous release reads `custom_display_name` first, so a rename
    # saved after the upgrade must replace the old custom name.
    op.execute(
        _model_configuration.update()
        .where(_model_configuration.c.custom_display_name.is_not(None))
        .values(custom_display_name=_model_configuration.c.display_name)
    )
