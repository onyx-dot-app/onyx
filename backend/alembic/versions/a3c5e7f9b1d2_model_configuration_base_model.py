"""model_configuration.base_model

The model behind an aliased deployment, e.g. "gpt-5" for an Azure deployment
named "gpt-5-api-version-test". When set it is the model's identity for
capability, routing and cost decisions; null keeps the model name.

model_configuration is small (tens to thousands of rows), and the admin
provider save and model sync are its writers.

Revision ID: a3c5e7f9b1d2
Revises: d8a1c4e6f205
Create Date: 2026-12-08 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_catalog import column_names
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "a3c5e7f9b1d2"
down_revision = "d8a1c4e6f205"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "base_model" not in column_names(bind, "model_configuration"):
        with_bounded_lock_wait(
            bind,
            lambda: op.add_column(
                "model_configuration",
                sa.Column("base_model", sa.String(), nullable=True),
            ),
            "Adding model_configuration.base_model",
        )


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_column("model_configuration", "base_model"),
        "Dropping model_configuration.base_model",
    )
