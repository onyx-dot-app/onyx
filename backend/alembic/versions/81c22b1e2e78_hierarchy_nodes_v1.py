"""hierarchy_nodes_v1

Revision ID: 81c22b1e2e78
Revises: 72aa7de2e5cf
Create Date: 2026-01-13 18:10:01.021451

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "81c22b1e2e78"
down_revision = "72aa7de2e5cf"
branch_labels = None
depends_on = None


# The DocumentSource members when this revision was written, as
# (stored enum name, raw_node_id value, display name). A literal list keeps the
# seeded rows the same whatever code runs the revision; the app creates the
# SOURCE node of a later source on first use. REQUESTTRACKER is left out: it
# was removed from DocumentSource, and the ORM cannot load a row that has it.
SOURCE_NODES: tuple[tuple[str, str, str], ...] = (
    ("INGESTION_API", "ingestion_api", "Ingestion API"),
    ("SLACK", "slack", "Slack"),
    ("WEB", "web", "Web"),
    ("GOOGLE_DRIVE", "google_drive", "Google Drive"),
    ("GMAIL", "gmail", "Gmail"),
    ("GITHUB", "github", "GitHub"),
    ("GITBOOK", "gitbook", "GitBook"),
    ("GITLAB", "gitlab", "GitLab"),
    ("GURU", "guru", "Guru"),
    ("BOOKSTACK", "bookstack", "BookStack"),
    ("OUTLINE", "outline", "Outline"),
    ("CONFLUENCE", "confluence", "Confluence"),
    ("JIRA", "jira", "Jira"),
    ("SLAB", "slab", "Slab"),
    ("PRODUCTBOARD", "productboard", "Productboard"),
    ("FILE", "file", "File"),
    ("CODA", "coda", "Coda"),
    ("NOTION", "notion", "Notion"),
    ("ZULIP", "zulip", "Zulip"),
    ("LINEAR", "linear", "Linear"),
    ("HUBSPOT", "hubspot", "HubSpot"),
    ("DOCUMENT360", "document360", "Document360"),
    ("GONG", "gong", "Gong"),
    ("GOOGLE_SITES", "google_sites", "Google Sites"),
    ("ZENDESK", "zendesk", "Zendesk"),
    ("LOOPIO", "loopio", "Loopio"),
    ("DROPBOX", "dropbox", "Dropbox"),
    ("SHAREPOINT", "sharepoint", "SharePoint"),
    ("TEAMS", "teams", "Teams"),
    ("SALESFORCE", "salesforce", "Salesforce"),
    ("DISCOURSE", "discourse", "Discourse"),
    ("AXERO", "axero", "Axero"),
    ("CLICKUP", "clickup", "ClickUp"),
    ("MEDIAWIKI", "mediawiki", "MediaWiki"),
    ("WIKIPEDIA", "wikipedia", "Wikipedia"),
    ("ASANA", "asana", "Asana"),
    ("S3", "s3", "S3"),
    ("R2", "r2", "R2"),
    ("GOOGLE_CLOUD_STORAGE", "google_cloud_storage", "Google Cloud Storage"),
    ("OCI_STORAGE", "oci_storage", "OCI Storage"),
    ("XENFORO", "xenforo", "XenForo"),
    ("NOT_APPLICABLE", "not_applicable", "Not Applicable"),
    ("DISCORD", "discord", "Discord"),
    ("FRESHDESK", "freshdesk", "Freshdesk"),
    ("FIREFLIES", "fireflies", "Fireflies"),
    ("EGNYTE", "egnyte", "Egnyte"),
    ("AIRTABLE", "airtable", "Airtable"),
    ("HIGHSPOT", "highspot", "Highspot"),
    ("DRUPAL_WIKI", "drupal_wiki", "Drupal Wiki"),
    ("IMAP", "imap", "IMAP"),
    ("BITBUCKET", "bitbucket", "Bitbucket"),
    ("TESTRAIL", "testrail", "TestRail"),
    ("MOCK_CONNECTOR", "mock_connector", "Mock Connector"),
    ("USER_FILE", "user_file", "User File"),
)


def upgrade() -> None:
    # 1. Create hierarchy_node table
    op.create_table(
        "hierarchy_node",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("raw_node_id", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("link", sa.String(), nullable=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("node_type", sa.String(), nullable=False),
        sa.Column("document_id", sa.String(), nullable=True),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        # Permission fields - same pattern as Document table
        sa.Column(
            "external_user_emails",
            postgresql.ARRAY(sa.String()),
            nullable=True,
        ),
        sa.Column(
            "external_user_group_ids",
            postgresql.ARRAY(sa.String()),
            nullable=True,
        ),
        sa.Column("is_public", sa.Boolean(), nullable=False, server_default="false"),
        sa.PrimaryKeyConstraint("id"),
        # When document is deleted, just unlink (node can exist without document)
        sa.ForeignKeyConstraint(["document_id"], ["document.id"], ondelete="SET NULL"),
        # When parent node is deleted, orphan children (cleanup via pruning)
        sa.ForeignKeyConstraint(
            ["parent_id"], ["hierarchy_node.id"], ondelete="SET NULL"
        ),
        sa.UniqueConstraint(
            "raw_node_id", "source", name="uq_hierarchy_node_raw_id_source"
        ),
    )
    op.create_index("ix_hierarchy_node_parent_id", "hierarchy_node", ["parent_id"])
    op.create_index(
        "ix_hierarchy_node_source_type", "hierarchy_node", ["source", "node_type"]
    )

    # Add partial unique index to ensure only one SOURCE-type node per source
    # This prevents duplicate source root nodes from being created
    # NOTE: node_type stores enum NAME ('SOURCE'), not value ('source')
    op.execute(
        sa.text("""
            CREATE UNIQUE INDEX uq_hierarchy_node_one_source_per_type
            ON hierarchy_node (source)
            WHERE node_type = 'SOURCE'
            """)
    )

    # 2. Create hierarchy_fetch_attempt table
    op.create_table(
        "hierarchy_fetch_attempt",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connector_credential_pair_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("nodes_fetched", sa.Integer(), nullable=True, server_default="0"),
        sa.Column("nodes_updated", sa.Integer(), nullable=True, server_default="0"),
        sa.Column("error_msg", sa.Text(), nullable=True),
        sa.Column("full_exception_trace", sa.Text(), nullable=True),
        sa.Column(
            "time_created",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("time_started", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "time_updated",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["connector_credential_pair_id"],
            ["connector_credential_pair.id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_hierarchy_fetch_attempt_status", "hierarchy_fetch_attempt", ["status"]
    )
    op.create_index(
        "ix_hierarchy_fetch_attempt_time_created",
        "hierarchy_fetch_attempt",
        ["time_created"],
    )
    op.create_index(
        "ix_hierarchy_fetch_attempt_cc_pair",
        "hierarchy_fetch_attempt",
        ["connector_credential_pair_id"],
    )

    # 3. Insert a SOURCE-type hierarchy node for each source in SOURCE_NODES
    # We insert these so every existing document can have a parent hierarchy node
    # NOTE: SQLAlchemy's Enum with native_enum=False stores the enum NAME (e.g., 'GOOGLE_DRIVE'),
    # not the VALUE (e.g., 'google_drive'), in the source column.
    # SOURCE nodes are always public since they're just categorical roots.
    for source_name, raw_node_id, display_name in SOURCE_NODES:
        op.execute(
            sa.text("""
                INSERT INTO hierarchy_node (raw_node_id, display_name, source, node_type, parent_id, is_public)
                VALUES (:raw_node_id, :display_name, :source, 'SOURCE', NULL, true)
                ON CONFLICT (raw_node_id, source) DO NOTHING
                """).bindparams(
                raw_node_id=raw_node_id,
                display_name=display_name,
                source=source_name,
            )
        )

    # 4. Add parent_hierarchy_node_id column to document table
    op.add_column(
        "document",
        sa.Column("parent_hierarchy_node_id", sa.Integer(), nullable=True),
    )
    # When hierarchy node is deleted, just unlink the document (SET NULL)
    op.create_foreign_key(
        "fk_document_parent_hierarchy_node",
        "document",
        "hierarchy_node",
        ["parent_hierarchy_node_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_document_parent_hierarchy_node_id",
        "document",
        ["parent_hierarchy_node_id"],
    )

    # 5. Set all existing documents' parent_hierarchy_node_id to their source's SOURCE node
    # For documents with multiple connectors, we pick one source deterministically (MIN connector_id)
    # NOTE: Both connector.source and hierarchy_node.source store enum NAMEs (e.g., 'GOOGLE_DRIVE')
    # because SQLAlchemy Enum(native_enum=False) uses the enum name for storage.
    op.execute(
        sa.text("""
            UPDATE document d
            SET parent_hierarchy_node_id = hn.id
            FROM (
                -- Get the source for each document (pick MIN connector_id for determinism)
                SELECT DISTINCT ON (dbcc.id)
                    dbcc.id as doc_id,
                    c.source as source
                FROM document_by_connector_credential_pair dbcc
                JOIN connector c ON dbcc.connector_id = c.id
                ORDER BY dbcc.id, dbcc.connector_id
            ) doc_source
            JOIN hierarchy_node hn ON hn.source = doc_source.source AND hn.node_type = 'SOURCE'
            WHERE d.id = doc_source.doc_id
            """)
    )

    # Create the persona__hierarchy_node association table
    op.create_table(
        "persona__hierarchy_node",
        sa.Column("persona_id", sa.Integer(), nullable=False),
        sa.Column("hierarchy_node_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["persona_id"],
            ["persona.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["hierarchy_node_id"],
            ["hierarchy_node.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("persona_id", "hierarchy_node_id"),
    )

    # Add index for efficient lookups
    op.create_index(
        "ix_persona__hierarchy_node_hierarchy_node_id",
        "persona__hierarchy_node",
        ["hierarchy_node_id"],
    )

    # Create the persona__document association table for attaching individual
    # documents directly to assistants
    op.create_table(
        "persona__document",
        sa.Column("persona_id", sa.Integer(), nullable=False),
        sa.Column("document_id", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["persona_id"],
            ["persona.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["document.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("persona_id", "document_id"),
    )

    # Add index for efficient lookups by document_id
    op.create_index(
        "ix_persona__document_document_id",
        "persona__document",
        ["document_id"],
    )

    # 6. Add last_time_hierarchy_fetch column to connector_credential_pair table
    op.add_column(
        "connector_credential_pair",
        sa.Column(
            "last_time_hierarchy_fetch", sa.DateTime(timezone=True), nullable=True
        ),
    )


def downgrade() -> None:
    # Remove last_time_hierarchy_fetch from connector_credential_pair
    op.drop_column("connector_credential_pair", "last_time_hierarchy_fetch")

    # Drop persona__document table
    op.drop_index("ix_persona__document_document_id", table_name="persona__document")
    op.drop_table("persona__document")

    # Drop persona__hierarchy_node table
    op.drop_index(
        "ix_persona__hierarchy_node_hierarchy_node_id",
        table_name="persona__hierarchy_node",
    )
    op.drop_table("persona__hierarchy_node")

    # Remove parent_hierarchy_node_id from document
    op.drop_index("ix_document_parent_hierarchy_node_id", table_name="document")
    op.drop_constraint(
        "fk_document_parent_hierarchy_node", "document", type_="foreignkey"
    )
    op.drop_column("document", "parent_hierarchy_node_id")

    # Drop hierarchy_fetch_attempt table
    op.drop_index(
        "ix_hierarchy_fetch_attempt_cc_pair", table_name="hierarchy_fetch_attempt"
    )
    op.drop_index(
        "ix_hierarchy_fetch_attempt_time_created", table_name="hierarchy_fetch_attempt"
    )
    op.drop_index(
        "ix_hierarchy_fetch_attempt_status", table_name="hierarchy_fetch_attempt"
    )
    op.drop_table("hierarchy_fetch_attempt")

    # Drop hierarchy_node table
    op.drop_index("uq_hierarchy_node_one_source_per_type", table_name="hierarchy_node")
    op.drop_index("ix_hierarchy_node_source_type", table_name="hierarchy_node")
    op.drop_index("ix_hierarchy_node_parent_id", table_name="hierarchy_node")
    op.drop_table("hierarchy_node")
