"""remove the decision model role

Nothing reads the deployment's decision model, so its role goes. Decision
providers and their models stay.

Revision ID: 060e1af48385
Revises: 609429379ca0
Create Date: 2026-12-02 14:09:04.078074

"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "060e1af48385"
down_revision = "609429379ca0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM model_role WHERE role = 'DECISION'")


def downgrade() -> None:
    # Not restored on downgrade. Rolled-back code (get_decision_client) finds no
    # decision model until one is selected again.
    pass
