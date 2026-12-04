"""seed_deep_research_built_in_skill

Seeds the built-in ``deep-research`` skill row. Skill names are not unique, so
the seed is idempotent by ``built_in_skill_id``. The description is a snapshot
of the SKILL.md frontmatter at this revision.

Revision ID: 1d6cf97b0e54
Revises: 6fb778103ec0
Create Date: 2026-12-03 10:00:00.000000

"""

import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "1d6cf97b0e54"
down_revision = "6fb778103ec0"
branch_labels = None
depends_on = None

_DEEP_RESEARCH_SKILL_ID = "deep-research"
# Fixed so the row is the same on every schema.
_DEEP_RESEARCH_ROW_ID = uuid.UUID("d6181e5f-fee3-404c-8cdb-c2e8392614f4")
_DEEP_RESEARCH_DESCRIPTION = (
    "Run a multi-step research project and write a long, cited report: "
    "clarify the request, plan, research with parallel agents, then report. "
    "Use only when the user picks this skill or asks in their own words for "
    "deep research or a researched report with sources. Do not use it for an "
    "ordinary question, even a hard one, or when another agent started you to "
    "carry out one research task."
)

_skill_table = sa.table(
    "skill",
    sa.column("id", postgresql.UUID(as_uuid=True)),
    sa.column("name", sa.String),
    sa.column("description", sa.Text),
    sa.column("built_in_skill_id", sa.String),
    sa.column("public_permission", sa.String),
    sa.column("is_valid", sa.Boolean),
)


def upgrade() -> None:
    bind = op.get_bind()

    existing = bind.execute(
        sa.select(_skill_table.c.id).where(
            _skill_table.c.built_in_skill_id == _DEEP_RESEARCH_SKILL_ID
        )
    ).first()
    if existing is not None:
        return

    # public_permission and is_valid are columns only old code reads. They
    # match the other seeded built-ins so a rollback shows this row.
    bind.execute(
        sa.insert(_skill_table).values(
            id=_DEEP_RESEARCH_ROW_ID,
            name=_DEEP_RESEARCH_SKILL_ID,
            description=_DEEP_RESEARCH_DESCRIPTION,
            built_in_skill_id=_DEEP_RESEARCH_SKILL_ID,
            public_permission="VIEWER",
            is_valid=True,
        )
    )


def downgrade() -> None:
    op.get_bind().execute(
        sa.delete(_skill_table).where(
            _skill_table.c.built_in_skill_id == _DEEP_RESEARCH_SKILL_ID
        )
    )
