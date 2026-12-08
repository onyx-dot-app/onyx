"""image models are ordinary model rows; is_visible becomes is_enabled

An image model was "connected" through a row in image_generation_config, and
its own model_configuration row stayed hidden. Now an image model follows the
rule of every other model: is_enabled is its selection, the IMAGE_GENERATION
flow is its capability, and the IMAGE_GENERATION row of model_role (which
already held the default) is the model in use. This revision:

- enables every model a config links,
- gives each of them the IMAGE_GENERATION flow,
- adds llm_provider.deployment_serves_images and sets it on every provider
  that a config with llm_provider_owned owned,
- drops image_generation_config,
- renames model_configuration.is_visible to is_enabled. The column means
  that the admin enabled the model on its provider, so pickers show it (each
  picker also filters by capability). No index or constraint name contains
  the old name. The API still accepts and echoes is_visible as a deprecated
  alias.

A legacy config with its own key owned a hidden "Image Gen - <id>" provider.
That provider is already an llm_provider row; without the table it is listed
with the other AI providers, with its name and credentials as they are. Its
deployment_name served its image model, so deployment_serves_images is set on
it: an image call then goes to the provider's deployment (see
onyx/image_gen/generation.py:image_deployment_name), which keeps a legacy
Azure image deployment working. On every other provider the deployment serves
the chat model, and an image call goes to the deployment named like the model.

The downgrade renames is_enabled back to is_visible, recreates the table and
rebuilds a config for each enabled model with the IMAGE_GENERATION flow. A
model on a provider with deployment_serves_images gets back an owned config,
with the id <id> of a provider named "Image Gen - <id>"; every other model
gets a linked config with the id the link route made. Then it drops
deployment_serves_images. The rows this upgrade enabled stay enabled.

Dropping and creating the table lock model_configuration, which its foreign
key references, the rename locks model_configuration, and adding or dropping
the flag locks llm_provider (a small table that provider saves write), so each
runs through with_bounded_lock_wait. The flag has a constant server default,
so adding it does not rewrite the table.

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
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "llm_provider",
            sa.Column(
                "deployment_serves_images",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        ),
        "Adding llm_provider.deployment_serves_images",
    )
    op.execute(
        sa.text(
            """
            UPDATE llm_provider
            SET deployment_serves_images = TRUE
            WHERE id IN (
                SELECT mc.llm_provider_id
                FROM image_generation_config AS c
                JOIN model_configuration AS mc ON mc.id = c.model_configuration_id
                WHERE c.llm_provider_owned
            )
            """
        )
    )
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
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.alter_column(
            "model_configuration", "is_visible", new_column_name="is_enabled"
        ),
        "Renaming model_configuration.is_visible to is_enabled",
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
    with_bounded_lock_wait(
        bind,
        lambda: op.alter_column(
            "model_configuration", "is_enabled", new_column_name="is_visible"
        ),
        "Renaming model_configuration.is_enabled to is_visible",
    )
    with_bounded_lock_wait(bind, _create_table, "Creating image_generation_config")
    rows = bind.execute(
        sa.text(
            """
            SELECT mc.id, mc.name, p.id, p.name, p.deployment_serves_images
            FROM model_configuration AS mc
            JOIN llm_provider AS p ON p.id = mc.llm_provider_id
            WHERE mc.is_visible = TRUE
              AND EXISTS (
                  SELECT 1 FROM llm_model_flow AS f
                  WHERE f.model_configuration_id = mc.id
                    AND f.llm_model_flow_type = 'IMAGE_GENERATION'
              )
            -- The image default's model first, so it keeps an id two rows share.
            ORDER BY EXISTS (
                SELECT 1 FROM model_role AS r
                WHERE r.model_configuration_id = mc.id
                  AND r.role = 'IMAGE_GENERATION'
            ) DESC, mc.id
            """
        )
    ).all()
    configs: dict[str, dict[str, object]] = {}
    # The previous release deletes an owned config's whole provider, so only a
    # legacy provider with one image model gets an owned config back; one with
    # several gets linked configs, and deleting one leaves the others.
    image_models_per_provider: dict[int, int] = {}
    for _, _, provider_id, _, _ in rows:
        image_models_per_provider[provider_id] = (
            image_models_per_provider.get(provider_id, 0) + 1
        )
    for model_id, model_name, provider_id, provider_name, owned in rows:
        legacy_id = (
            provider_name[len(_LEGACY_PROVIDER_PREFIX) :]
            if owned
            and (provider_name or "").startswith(_LEGACY_PROVIDER_PREFIX)
            and image_models_per_provider[provider_id] == 1
            else None
        )
        is_owned = legacy_id is not None and legacy_id not in configs
        image_provider_id = (
            legacy_id
            if is_owned and legacy_id is not None
            else _linked_image_provider_id(provider_id, model_name)
        )
        configs.setdefault(
            image_provider_id,
            {
                "image_provider_id": image_provider_id,
                "model_configuration_id": model_id,
                "llm_provider_owned": is_owned,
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
    with_bounded_lock_wait(
        bind,
        lambda: op.drop_column("llm_provider", "deployment_serves_images"),
        "Dropping llm_provider.deployment_serves_images",
    )
