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
from sqlalchemy.dialects import postgresql

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait

# revision identifiers, used by Alembic.
revision = "a4c7e1f93b20"
down_revision = "3d8f2a6c9b41"
branch_labels = None
depends_on = None

_LEGACY_PROVIDER_PREFIX = "Image Gen - "

_llm_provider = sa.table(
    "llm_provider",
    sa.column("id", sa.Integer),
    sa.column("name", sa.String),
    sa.column("deployment_serves_images", sa.Boolean),
)
_image_generation_config = sa.table(
    "image_generation_config",
    sa.column("image_provider_id", sa.String),
    sa.column("model_configuration_id", sa.Integer),
    sa.column("llm_provider_owned", sa.Boolean),
)
_llm_model_flow = sa.table(
    "llm_model_flow",
    sa.column("model_configuration_id", sa.Integer),
    sa.column("llm_model_flow_type", sa.String),
)
_model_role = sa.table(
    "model_role",
    sa.column("model_configuration_id", sa.Integer),
    sa.column("role", sa.String),
)


def _model_configuration(enabled_column: str) -> sa.TableClause:
    """The model table, with its selection column under the name it has at
    this step (the upgrade renames it)."""
    return sa.table(
        "model_configuration",
        sa.column("id", sa.Integer),
        sa.column("name", sa.String),
        sa.column("llm_provider_id", sa.Integer),
        sa.column(enabled_column, sa.Boolean),
    )


def upgrade() -> None:
    model_configuration = _model_configuration("is_visible")
    with_bounded_lock_wait(
        op.get_bind(),
        lambda: op.add_column(
            "llm_provider",
            sa.Column(
                "deployment_serves_images",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        ),
        "Adding llm_provider.deployment_serves_images",
    )
    owned_provider_ids = (
        sa.select(model_configuration.c.llm_provider_id)
        .join(
            _image_generation_config,
            _image_generation_config.c.model_configuration_id
            == model_configuration.c.id,
        )
        .where(_image_generation_config.c.llm_provider_owned.is_(True))
    )
    op.execute(
        _llm_provider.update()
        .where(_llm_provider.c.id.in_(owned_provider_ids))
        .values(deployment_serves_images=True)
    )
    linked_model_ids = sa.select(_image_generation_config.c.model_configuration_id)
    op.execute(
        model_configuration.update()
        .where(
            model_configuration.c.is_visible.is_(False),
            model_configuration.c.id.in_(linked_model_ids),
        )
        .values(is_visible=True)
    )
    op.execute(
        postgresql.insert(_llm_model_flow)
        .from_select(
            ["llm_model_flow_type", "model_configuration_id"],
            sa.select(
                sa.literal("IMAGE_GENERATION"),
                _image_generation_config.c.model_configuration_id,
            ).distinct(),
        )
        .on_conflict_do_nothing()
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
    model_configuration = _model_configuration("is_visible")
    has_image_flow = sa.exists().where(
        _llm_model_flow.c.model_configuration_id == model_configuration.c.id,
        _llm_model_flow.c.llm_model_flow_type == "IMAGE_GENERATION",
    )
    holds_image_default = sa.exists().where(
        _model_role.c.model_configuration_id == model_configuration.c.id,
        _model_role.c.role == "IMAGE_GENERATION",
    )
    rows = bind.execute(
        sa.select(
            model_configuration.c.id,
            model_configuration.c.name,
            _llm_provider.c.id,
            _llm_provider.c.name,
            _llm_provider.c.deployment_serves_images,
        )
        .join(
            _llm_provider, _llm_provider.c.id == model_configuration.c.llm_provider_id
        )
        .where(model_configuration.c.is_visible.is_(True), has_image_flow)
        # The image default's model first, so it keeps an id two rows share.
        .order_by(holds_image_default.desc(), model_configuration.c.id)
    ).all()
    # The previous release deletes an owned config's whole provider, so only a
    # legacy provider with one image model gets an owned config back; one with
    # several gets linked configs, and deleting one leaves the others.
    image_models_per_provider: dict[int, int] = {}
    for _, _, provider_id, _, _ in rows:
        image_models_per_provider[provider_id] = (
            image_models_per_provider.get(provider_id, 0) + 1
        )
    configs: dict[str, dict[str, object]] = {}
    for model_id, model_name, provider_id, provider_name, serves_images in rows:
        owned = (
            serves_images
            and (provider_name or "").startswith(_LEGACY_PROVIDER_PREFIX)
            and image_models_per_provider[provider_id] == 1
        )
        image_provider_id = (
            provider_name[len(_LEGACY_PROVIDER_PREFIX) :]
            if owned
            else _linked_image_provider_id(provider_id, model_name)
        )
        configs.setdefault(
            image_provider_id,
            {
                "image_provider_id": image_provider_id,
                "model_configuration_id": model_id,
                "llm_provider_owned": bool(owned),
            },
        )
    if configs:
        bind.execute(_image_generation_config.insert(), list(configs.values()))
    with_bounded_lock_wait(
        bind,
        lambda: op.drop_column("llm_provider", "deployment_serves_images"),
        "Dropping llm_provider.deployment_serves_images",
    )
