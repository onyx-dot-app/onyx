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


_model_configuration = sa.table(
    "model_configuration",
    sa.column("id", sa.Integer),
    sa.column("llm_provider_id", sa.Integer),
    sa.column("is_visible", sa.Boolean),
)
_llm_provider = sa.table(
    "llm_provider",
    sa.column("id", sa.Integer),
    sa.column("purpose", sa.String),
)
_llm_model_flow = sa.table(
    "llm_model_flow",
    sa.column("model_configuration_id", sa.Integer),
    sa.column("llm_model_flow_type", sa.String),
)

_decision_provider_ids = sa.select(_llm_provider.c.id).where(
    _llm_provider.c.purpose == "DECISION"
)


def upgrade() -> None:
    has_decision_flow = sa.exists().where(
        _llm_model_flow.c.model_configuration_id == _model_configuration.c.id,
        _llm_model_flow.c.llm_model_flow_type == "DECISION",
    )
    op.execute(
        _model_configuration.update()
        .where(
            _model_configuration.c.llm_provider_id.in_(_decision_provider_ids),
            _model_configuration.c.is_visible.is_(False),
            has_decision_flow,
        )
        .values(is_visible=True)
    )


def downgrade() -> None:
    op.execute(
        _model_configuration.update()
        .where(_model_configuration.c.llm_provider_id.in_(_decision_provider_ids))
        .values(is_visible=False)
    )
