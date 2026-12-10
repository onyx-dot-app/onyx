"""request a prune for sharepoint pairs with legacy folder ids

Before v4.9, a SharePoint folder node's raw_node_id was
``{site_url}/{drive name}/{unencoded path}``. Since then it is
``{drive web_url}/{percent-encoded path}``. Stored nodes were not rewritten.
Incremental indexing yields only the folders of changed files, so the stored
ids stay old until a prune lists every file. Until then permission sync
looks up ids that do not exist and does not save folder permissions.

This revision requests a prune for each SharePoint pair that owns a folder in
the old format. The prune stores the folders under the new ids, moves the
documents to them, and deletes the old nodes. A folder is in the old format
when no drive node of the pair is a prefix of its id, or when it holds a
character that percent-encoding changes, such as a ``%`` that does not start
an escape. A false match costs one prune.

Revision ID: f03a4e9472f0
Revises: 6472d205795d
Create Date: 2026-12-09 16:02:11.720986

"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "f03a4e9472f0"
down_revision = "6472d205795d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE connector_credential_pair AS cc
            SET prune_requested_at = clock_timestamp()
            FROM connector AS c
            WHERE c.id = cc.connector_id
              AND c.source = 'SHAREPOINT'
              AND cc.prune_requested_at IS NULL
              AND EXISTS (
                SELECT 1
                FROM hierarchy_node_by_connector_credential_pair AS fx
                JOIN hierarchy_node AS f ON f.id = fx.hierarchy_node_id
                WHERE fx.connector_id = cc.connector_id
                  AND fx.credential_id = cc.credential_id
                  AND f.source = 'SHAREPOINT'
                  AND f.node_type = 'FOLDER'
                  AND (
                    f.raw_node_id ~ '[^A-Za-z0-9_.~/%:-]'
                    OR f.raw_node_id ~ '%(?![0-9A-Fa-f]{2})'
                    OR NOT EXISTS (
                      SELECT 1
                      FROM hierarchy_node_by_connector_credential_pair AS dx
                      JOIN hierarchy_node AS d ON d.id = dx.hierarchy_node_id
                      WHERE dx.connector_id = cc.connector_id
                        AND dx.credential_id = cc.credential_id
                        AND d.source = 'SHAREPOINT'
                        AND d.node_type = 'DRIVE'
                        AND starts_with(
                          f.raw_node_id, rtrim(d.raw_node_id, '/') || '/'
                        )
                    )
                  )
              )
            """
        )
    )


def downgrade() -> None:
    # The request is cleared when the prune runs; nothing to undo.
    pass
