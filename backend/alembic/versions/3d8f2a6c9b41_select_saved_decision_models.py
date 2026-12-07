"""select the saved models of decision providers

A decision provider stored its chosen models with is_visible false: the row
held only chosen models, so a row meant chosen. Model pickers list selected
(is_visible) models, so those models never showed. This marks every model of a
decision provider that holds the DECISION flow as selected, as on every other
provider. A model kept only for its cost override has no DECISION flow and
stays unselected.

Revision ID: 3d8f2a6c9b41
Revises: 7c2e9b1d4f60
Create Date: 2026-12-07 22:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "3d8f2a6c9b41"
down_revision = "7c2e9b1d4f60"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE model_configuration AS mc
            SET is_visible = TRUE
            FROM llm_provider AS p
            WHERE mc.llm_provider_id = p.id
              AND p.purpose = 'DECISION'
              AND mc.is_visible = FALSE
              AND EXISTS (
                  SELECT 1 FROM llm_model_flow AS f
                  WHERE f.model_configuration_id = mc.id
                    AND f.llm_model_flow_type = 'DECISION'
              )
            """
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE model_configuration AS mc
            SET is_visible = FALSE
            FROM llm_provider AS p
            WHERE mc.llm_provider_id = p.id
              AND p.purpose = 'DECISION'
            """
        )
    )
