"""drop voice_provider and zoom_voice_provider_id

Voice providers are llm_provider rows since d691cb3d06ce, and nothing reads
voice_provider or llm_provider.zoom_voice_provider_id any more.

The downgrade recreates both empty: the rows cannot come back. Run it only to
step back to a revision that needs the shapes.

Revision ID: 6e144432ce76
Revises: c4addd9cad37
Create Date: 2026-12-04 11:34:53.103583

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import column, true
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "6e144432ce76"
down_revision = "c4addd9cad37"
branch_labels = None
depends_on = None


def _drop_zoom_link() -> None:
    op.drop_constraint(
        "fk_llm_provider_zoom_voice_provider", "llm_provider", type_="foreignkey"
    )
    op.drop_index("ix_llm_provider_zoom_voice_provider_id", table_name="llm_provider")
    op.drop_column("llm_provider", "zoom_voice_provider_id")


def _drop_voice_provider() -> None:
    op.drop_table("voice_provider")


def upgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(
        bind, _drop_zoom_link, "Dropping llm_provider.zoom_voice_provider_id"
    )
    with_bounded_lock_wait(bind, _drop_voice_provider, "Dropping voice_provider")


def _create_voice_provider() -> None:
    op.create_table(
        "voice_provider",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), unique=True, nullable=False),
        sa.Column("provider_type", sa.String(), nullable=False),
        sa.Column("api_key", sa.LargeBinary(), nullable=True),
        sa.Column("api_secret", sa.LargeBinary(), nullable=True),
        sa.Column("api_base", sa.String(), nullable=True),
        sa.Column("custom_config", postgresql.JSONB(), nullable=True),
        sa.Column("stt_model", sa.String(), nullable=True),
        sa.Column("tts_model", sa.String(), nullable=True),
        sa.Column("default_voice", sa.String(), nullable=True),
        sa.Column(
            "is_default_stt", sa.Boolean(), nullable=False, server_default="false"
        ),
        sa.Column(
            "is_default_tts", sa.Boolean(), nullable=False, server_default="false"
        ),
        sa.Column(
            "time_created",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "time_updated",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_voice_provider_one_default_stt",
        "voice_provider",
        ["is_default_stt"],
        unique=True,
        postgresql_where=column("is_default_stt") == true(),
    )
    op.create_index(
        "ix_voice_provider_one_default_tts",
        "voice_provider",
        ["is_default_tts"],
        unique=True,
        postgresql_where=column("is_default_tts") == true(),
    )


def _create_zoom_link() -> None:
    op.add_column(
        "llm_provider", sa.Column("zoom_voice_provider_id", sa.Integer(), nullable=True)
    )
    op.create_index(  # migration-design: allow blocking-index - llm_provider holds a few admin-written rows per tenant
        "ix_llm_provider_zoom_voice_provider_id",
        "llm_provider",
        ["zoom_voice_provider_id"],
        unique=True,
    )
    op.create_foreign_key(  # migration-design: allow not-valid - llm_provider holds a few admin-written rows per tenant, and the new column is all NULL
        "fk_llm_provider_zoom_voice_provider",
        "llm_provider",
        "voice_provider",
        ["zoom_voice_provider_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    bind = op.get_bind()
    _create_voice_provider()
    with_bounded_lock_wait(
        bind, _create_zoom_link, "Restoring llm_provider.zoom_voice_provider_id"
    )
