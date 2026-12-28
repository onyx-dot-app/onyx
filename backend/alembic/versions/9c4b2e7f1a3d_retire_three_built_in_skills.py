"""Retire the company-search, image-generation and browser built-in skills

Revision ID: 9c4b2e7f1a3d
Revises: 6ab506e3279f
Create Date: 2026-12-10 12:00:00.000000

Chat has its own tools for search, images and browsing, so these built-in
skills go. The upgrade deletes their skill rows. Their rows have no
preferences or shares: every user got built-ins with no row of their own.
The downgrade puts the rows back.

The skill table holds a few built-in rows for each tenant, so the delete
reads only a few rows; it runs in with_bounded_lock_wait in the schema's
migration transaction.
"""

import uuid

from alembic import op
import sqlalchemy as sa

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "9c4b2e7f1a3d"
down_revision = "6ab506e3279f"
branch_labels = None
depends_on = None

# The rows that the downgrade puts back, by built_in_skill_id.
_RETIRED_BUILT_INS = {
    "image-generation": "Generate or edit raster images (photos, illustrations, textures, sprites, mockups, logos, infographics) using the workspace's configured image-generation provider via `onyx-cli image`. Use when the task should produce a brand-new bitmap image, transform an existing image, or derive variants from references — not when the output is better as code-native SVG/vector or built directly in HTML/CSS/canvas. If no image provider is configured, tell the user to set one up at /admin/configuration/image-generation.",
    "company-search": "Search company knowledge using onyx-cli. Returns permissioned, citation-rich results from connected sources.",
    "browser": "Core browser usage guide. Read this before running any browser commands. Covers the snapshot-and-ref workflow, navigating pages, interacting with elements (click, fill, type, select), extracting text and data, taking screenshots, managing tabs, handling forms and auth, waiting for content, running multiple browser sessions in parallel, and troubleshooting common failures. Use when the user asks to interact with a website, fill a form, click something, extract data, take a screenshot, log into a site, test a web app, or automate any browser task.",
}


def upgrade() -> None:
    def change() -> None:
        op.get_bind().execute(
            sa.text("DELETE FROM skill WHERE built_in_skill_id IN :ids").bindparams(
                sa.bindparam("ids", expanding=True)
            ),
            {"ids": list(_RETIRED_BUILT_INS)},
        )

    with_bounded_lock_wait(op.get_bind(), change, "Retire three built-in skills")


def downgrade() -> None:
    def change() -> None:
        bind = op.get_bind()
        present = set(
            bind.execute(
                sa.text(
                    "SELECT built_in_skill_id FROM skill "
                    "WHERE built_in_skill_id IS NOT NULL"
                )
            ).scalars()
        )
        for built_in_skill_id, description in _RETIRED_BUILT_INS.items():
            if built_in_skill_id in present:
                continue
            bind.execute(
                sa.text(
                    "INSERT INTO skill (id, name, description, built_in_skill_id, "
                    "public_permission) VALUES (:id, :name, :description, :name, "
                    "'VIEWER')"
                ),
                {
                    "id": uuid.uuid4(),
                    "name": built_in_skill_id,
                    "description": description,
                },
            )

    with_bounded_lock_wait(op.get_bind(), change, "Restore three built-in skills")
