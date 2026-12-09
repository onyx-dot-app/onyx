"""drop the voice provider table and the columns the previous release kept

609429379ca0 and 6e144432ce76 kept these for one release, because the release
before them reads them while its pods serve migrated schemas:
- llm_provider.zoom_voice_provider_id, with its index and foreign key
- the voice_provider table
- llm_model_flow.is_default and image_generation_config.is_default, with their
  indexes

Some schemas already lost them to the earlier versions of those revisions, so
every drop uses IF EXISTS. A column drop also drops its indexes and foreign key.

The downgrade recreates all of them empty, in the shape the kept revisions
left: the rows cannot come back.

Revision ID: d26d57de2b06
Revises: 6f3e2a9c1b7d
Create Date: 2026-12-08 07:17:09.409680

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import column, true
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_catalog import column_names, table_exists
from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "d26d57de2b06"
down_revision = "6f3e2a9c1b7d"
branch_labels = None
depends_on = None


def _drop_zoom_link() -> None:
    op.execute("ALTER TABLE llm_provider DROP COLUMN IF EXISTS zoom_voice_provider_id")


def _drop_voice_provider() -> None:
    op.execute("DROP TABLE IF EXISTS voice_provider")


def _drop_llm_model_flow_is_default() -> None:
    op.execute("ALTER TABLE llm_model_flow DROP COLUMN IF EXISTS is_default")


def _drop_image_generation_config_is_default() -> None:
    op.execute("ALTER TABLE image_generation_config DROP COLUMN IF EXISTS is_default")


def upgrade() -> None:
    bind = op.get_bind()
    # The foreign key into voice_provider goes with the column, before the table.
    with_bounded_lock_wait(
        bind, _drop_zoom_link, "Dropping llm_provider.zoom_voice_provider_id"
    )
    with_bounded_lock_wait(bind, _drop_voice_provider, "Dropping voice_provider")
    with_bounded_lock_wait(
        bind, _drop_llm_model_flow_is_default, "Dropping llm_model_flow.is_default"
    )
    with_bounded_lock_wait(
        bind,
        _drop_image_generation_config_is_default,
        "Dropping image_generation_config.is_default",
    )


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


def _create_is_default_columns() -> None:
    op.execute(
        "ALTER TABLE llm_model_flow "
        "ADD COLUMN IF NOT EXISTS is_default BOOLEAN NOT NULL DEFAULT false"
    )
    op.execute(
        "ALTER TABLE image_generation_config "
        "ADD COLUMN IF NOT EXISTS is_default BOOLEAN NOT NULL DEFAULT false"
    )
    op.create_index(  # migration-design: allow blocking-index - llm_model_flow holds a few admin-written rows per model
        "ix_one_default_per_llm_model_flow",
        "llm_model_flow",
        ["llm_model_flow_type"],
        unique=True,
        postgresql_where=sa.text("is_default IS TRUE"),
        if_not_exists=True,
    )
    op.create_index(  # migration-design: allow blocking-index - image_generation_config holds a few admin-written rows per tenant
        "ix_image_generation_config_is_default",
        "image_generation_config",
        ["is_default"],
        unique=False,
        if_not_exists=True,
    )


def downgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(
        bind, _create_is_default_columns, "Restoring the is_default columns"
    )
    if not table_exists(bind, "voice_provider"):
        _create_voice_provider()
    if "zoom_voice_provider_id" not in column_names(bind, "llm_provider"):
        with_bounded_lock_wait(
            bind, _create_zoom_link, "Restoring llm_provider.zoom_voice_provider_id"
        )
