"""image models are ordinary model rows

An image model was "connected" through a row in image_generation_config, and
its own model_configuration row stayed hidden. Now an image model follows the
rule of every other model: is_visible is its selection, the IMAGE_GENERATION
flow is its capability, and the IMAGE_GENERATION row of model_role (which
already held the default) is the model in use. This revision:

- selects (is_visible) every model a config links,
- gives each of them the IMAGE_GENERATION flow,
- drops image_generation_config.

A legacy config with its own key owned a hidden "Image Gen - <id>" provider.
That provider is already an llm_provider row; without the table it is listed
with the other AI providers, with its name and credentials as they are. Its
deployment_name stays: an image model that is its provider's one selected
model is sent to the provider's deployment (see
onyx/image_gen/generation.py:image_deployment_name), which keeps a legacy
Azure image deployment working.

The downgrade recreates the table and rebuilds a config for each selected
model with the IMAGE_GENERATION flow. A provider named "Image Gen - <id>"
gets back the owned config <id>; every other model gets a linked config with
the id the link route made. The rows this upgrade selected stay selected.

Dropping and creating the table lock model_configuration, which its foreign
key references, so both run through with_bounded_lock_wait.

Revision ID: a4c7e1f93b20
Revises: 3d8f2a6c9b41
Create Date: 2026-12-07 23:00:00.000000

"""

import hashlib
import re

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a4c7e1f93b20"
down_revision = "3d8f2a6c9b41"
branch_labels = None
depends_on = None

_LEGACY_PROVIDER_PREFIX = "Image Gen - "


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE model_configuration
            SET is_visible = TRUE
            WHERE is_visible = FALSE
              AND id IN (SELECT model_configuration_id FROM image_generation_config)
            """
        )
    )
    op.execute(
        sa.text(
            """
            INSERT INTO llm_model_flow (llm_model_flow_type, model_configuration_id)
            SELECT DISTINCT 'IMAGE_GENERATION', model_configuration_id
            FROM image_generation_config
            ON CONFLICT DO NOTHING
            """
        )
    )
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.drop_table("image_generation_config"),
        "Dropping image_generation_config",
    )


def _linked_image_provider_id(llm_provider_id: int, model_name: str) -> str:
    """The id the link route gave a config, so a downgrade restores it."""
    slug = re.sub(r"[^a-z0-9._-]+", "-", model_name.lower()).strip("-")
    digest = hashlib.sha256(model_name.encode()).hexdigest()[:8]
    return f"llm-{llm_provider_id}-{slug}-{digest}"


def _create_table() -> None:
    op.create_table(
        "image_generation_config",
        sa.Column("image_provider_id", sa.String(), primary_key=True),
        sa.Column("model_configuration_id", sa.Integer(), nullable=False),
        sa.Column(
            "llm_provider_owned",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.ForeignKeyConstraint(
            ["model_configuration_id"],
            ["model_configuration.id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_image_generation_config_model_configuration_id",
        "image_generation_config",
        ["model_configuration_id"],
        unique=False,
    )


def downgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(bind, _create_table, "Creating image_generation_config")
    rows = bind.execute(
        sa.text(
            """
            SELECT mc.id, mc.name, p.id, p.name
            FROM model_configuration AS mc
            JOIN llm_provider AS p ON p.id = mc.llm_provider_id
            WHERE mc.is_visible = TRUE
              AND EXISTS (
                  SELECT 1 FROM llm_model_flow AS f
                  WHERE f.model_configuration_id = mc.id
                    AND f.llm_model_flow_type = 'IMAGE_GENERATION'
              )
            ORDER BY mc.id
            """
        )
    ).all()
    configs: dict[str, dict[str, object]] = {}
    for model_id, model_name, provider_id, provider_name in rows:
        owned = bool(provider_name) and provider_name.startswith(
            _LEGACY_PROVIDER_PREFIX
        )
        image_provider_id = (
            provider_name[len(_LEGACY_PROVIDER_PREFIX) :]
            if owned
            else _linked_image_provider_id(provider_id, model_name)
        )
        # The first model keeps an id two rows would share.
        configs.setdefault(
            image_provider_id,
            {
                "image_provider_id": image_provider_id,
                "model_configuration_id": model_id,
                "llm_provider_owned": owned,
            },
        )
    if configs:
        bind.execute(
            sa.text(
                "INSERT INTO image_generation_config "
                "(image_provider_id, model_configuration_id, llm_provider_owned) "
                "VALUES (:image_provider_id, :model_configuration_id, "
                ":llm_provider_owned)"
            ),
            list(configs.values()),
        )
