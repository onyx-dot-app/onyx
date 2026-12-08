"""add model_role table

Revision ID: 609429379ca0
Revises: 3f1c9a7e2d4b
Create Date: 2026-11-25 15:31:09.986790

Moves the deployment's model choices ("which model answers chats") out of the
`is_default` flags on `llm_model_flow` and `image_generation_config` into
`model_role`, one row per role. `llm_model_flow` keeps only capabilities, so
the job rows (CHAT_NAMING, SEARCH_SELECTION, CRAFT, CONTEXTUAL_RAG), which
existed only to carry a default, are deleted. The contextual RAG model stays
on `search_settings`, which was already its source.

Both `is_default` columns and their indexes stay for one release: the previous
release reads them, and its pods still serve migrated schemas during the
deploy. The current code does not map them, so `image_generation_config` gets
a `false` server default for its inserts (`llm_model_flow` already has one).
The next release drops both columns with IF EXISTS. Some schemas already lost
them to the earlier version of this revision.

The job flow rows are still deleted: the current code cannot load their flow
types. The previous release then falls back to the chat model for chat naming
and search selection, and reads contextual RAG from `search_settings`.
"""

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "609429379ca0"
down_revision = "3f1c9a7e2d4b"
branch_labels = None
depends_on = None

MODEL_ROLES = (
    "CHAT",
    "IMAGE_PROCESSING",
    "CHAT_NAMING",
    "SEARCH_SELECTION",
    "DECISION",
    "IMAGE_GENERATION",
)

# Role -> the flow whose default held it before this revision.
ROLE_FROM_FLOW = {
    "CHAT": "CHAT",
    "IMAGE_PROCESSING": "VISION",
    "CHAT_NAMING": "CHAT_NAMING",
    "SEARCH_SELECTION": "SEARCH_SELECTION",
    "DECISION": "DECISION",
}

JOB_FLOWS = ("CHAT_NAMING", "SEARCH_SELECTION", "CRAFT", "CONTEXTUAL_RAG")


def upgrade() -> None:
    op.create_table(
        "model_role",
        sa.Column(
            "role",
            sa.Enum(*MODEL_ROLES, name="modelrole", native_enum=False),
            primary_key=True,
        ),
        sa.Column(
            "model_configuration_id",
            sa.Integer(),
            sa.ForeignKey("model_configuration.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    for role, flow in ROLE_FROM_FLOW.items():
        op.execute(
            sa.text(
                "INSERT INTO model_role (role, model_configuration_id) "
                "SELECT :role, model_configuration_id FROM llm_model_flow "
                "WHERE llm_model_flow_type = :flow AND is_default IS TRUE "
                "LIMIT 1"
            ).bindparams(role=role, flow=flow)
        )
    op.execute(
        "INSERT INTO model_role (role, model_configuration_id) "
        "SELECT 'IMAGE_GENERATION', model_configuration_id "
        "FROM image_generation_config WHERE is_default IS TRUE "
        "ORDER BY image_provider_id LIMIT 1"
    )

    # A role's model needs the role's capability, and models behind configs
    # made with their own key never got the image generation one.
    op.execute(
        "INSERT INTO llm_model_flow (llm_model_flow_type, model_configuration_id) "
        "SELECT 'IMAGE_GENERATION', model_configuration_id "
        "FROM image_generation_config "
        "ON CONFLICT DO NOTHING"
    )

    op.execute(
        sa.text(
            "DELETE FROM llm_model_flow WHERE llm_model_flow_type IN :flows"
        ).bindparams(sa.bindparam("flows", value=JOB_FLOWS, expanding=True))
    )

    with_bounded_lock_wait(
        op.get_bind(),
        _default_image_generation_is_default,
        "Setting the image_generation_config.is_default server default",
    )


def _default_image_generation_is_default() -> None:
    op.alter_column(
        "image_generation_config", "is_default", server_default=sa.text("false")
    )


def _restore_is_default_columns() -> None:
    # The earlier version of this revision dropped the columns.
    op.execute(
        "ALTER TABLE llm_model_flow "
        "ADD COLUMN IF NOT EXISTS is_default BOOLEAN NOT NULL DEFAULT false"
    )
    op.execute(
        "ALTER TABLE image_generation_config "
        "ADD COLUMN IF NOT EXISTS is_default BOOLEAN NOT NULL DEFAULT false"
    )
    op.alter_column("image_generation_config", "is_default", server_default=None)


def downgrade() -> None:
    with_bounded_lock_wait(
        op.get_bind(), _restore_is_default_columns, "Restoring the is_default columns"
    )

    # The job flows existed only to carry a default; restore the held ones.
    for role in ("CHAT_NAMING", "SEARCH_SELECTION"):
        op.execute(
            sa.text(
                "INSERT INTO llm_model_flow "
                "(llm_model_flow_type, model_configuration_id, is_default) "
                "SELECT :role, model_configuration_id, false FROM model_role "
                "WHERE role = :role AND model_configuration_id IS NOT NULL "
                "ON CONFLICT DO NOTHING"
            ).bindparams(role=role)
        )
    op.execute(
        "INSERT INTO llm_model_flow "
        "(llm_model_flow_type, model_configuration_id, is_default) "
        "SELECT 'CONTEXTUAL_RAG', contextual_rag_model_configuration_id, true "
        "FROM search_settings WHERE status = 'PRESENT' "
        "AND enable_contextual_rag IS TRUE "
        "AND contextual_rag_model_configuration_id IS NOT NULL "
        "ORDER BY id DESC LIMIT 1 "
        "ON CONFLICT DO NOTHING"
    )

    # A role in model_role is current; the kept flag of its flow can be stale.
    for role, flow in ROLE_FROM_FLOW.items():
        op.execute(
            sa.text(
                "UPDATE llm_model_flow SET is_default = false "
                "WHERE is_default AND llm_model_flow_type = :flow "
                "AND EXISTS (SELECT 1 FROM model_role WHERE role = :role)"
            ).bindparams(role=role, flow=flow)
        )
        op.execute(
            sa.text(
                "UPDATE llm_model_flow SET is_default = true FROM model_role "
                "WHERE model_role.role = :role "
                "AND llm_model_flow.model_configuration_id "
                "= model_role.model_configuration_id "
                "AND llm_model_flow.llm_model_flow_type = :flow"
            ).bindparams(role=role, flow=flow)
        )
    op.execute(
        "UPDATE image_generation_config SET is_default = false "
        "WHERE is_default "
        "AND EXISTS (SELECT 1 FROM model_role WHERE role = 'IMAGE_GENERATION')"
    )
    op.execute(
        "UPDATE image_generation_config SET is_default = true "
        "WHERE image_provider_id = ("
        "SELECT c.image_provider_id FROM image_generation_config c "
        "JOIN model_role r ON r.model_configuration_id = c.model_configuration_id "
        "WHERE r.role = 'IMAGE_GENERATION' "
        "ORDER BY c.image_provider_id LIMIT 1)"
    )

    op.create_index(
        "ix_one_default_per_llm_model_flow",
        "llm_model_flow",
        ["llm_model_flow_type"],
        unique=True,
        postgresql_where=sa.text("is_default IS TRUE"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_image_generation_config_is_default",
        "image_generation_config",
        ["is_default"],
        unique=False,
        if_not_exists=True,
    )
    op.drop_table("model_role")
