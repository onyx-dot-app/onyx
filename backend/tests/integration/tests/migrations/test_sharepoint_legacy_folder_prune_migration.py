"""Migration f03a4e9472f0 requests a prune for each SharePoint pair that owns
a folder node in the pre-v4.9 raw id format, and for no other pair."""

import pytest
from pytest_alembic.runner import MigrationContext
from sqlalchemy import Connection, Engine, text

REVISION = "f03a4e9472f0"
DOWN_REVISION = "6472d205795d"
SITE = "https://contoso.sharepoint.com/sites/Team"
DRIVE = f"{SITE}/Shared%20Documents"


def _seed_pair(
    conn: Connection, name: str, source: str, folder_raw_ids: list[str]
) -> int:
    connector_id = conn.execute(
        text(
            "INSERT INTO connector (name, source, connector_specific_config) "
            "VALUES (:name, :source, '{}') RETURNING id"
        ),
        {"name": name, "source": source},
    ).scalar_one()
    credential_id = conn.execute(
        text("INSERT INTO credential (admin_public) VALUES (true) RETURNING id")
    ).scalar_one()
    cc_pair_id = conn.execute(
        text(
            "INSERT INTO connector_credential_pair (connector_id, credential_id, "
            "name, status, access_type, total_docs_indexed) VALUES "
            "(:connector_id, :credential_id, :name, 'ACTIVE', 'SYNC', 0) "
            "RETURNING id"
        ),
        {"connector_id": connector_id, "credential_id": credential_id, "name": name},
    ).scalar_one()
    nodes = [(f"{name}-drive", DRIVE if source == "SHAREPOINT" else name, "DRIVE")]
    nodes += [
        (raw_id.rsplit("/", 1)[-1], raw_id, "FOLDER") for raw_id in folder_raw_ids
    ]
    for display_name, raw_id, node_type in nodes:
        node_id = conn.execute(
            text(
                "INSERT INTO hierarchy_node (raw_node_id, display_name, source, "
                "node_type, is_public) VALUES (:raw_id, :display_name, :source, "
                ":node_type, false) "
                "ON CONFLICT (raw_node_id, source) DO UPDATE SET "
                "display_name = EXCLUDED.display_name RETURNING id"
            ),
            {
                "raw_id": raw_id,
                "display_name": display_name,
                "source": source,
                "node_type": node_type,
            },
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO hierarchy_node_by_connector_credential_pair "
                "(hierarchy_node_id, connector_id, credential_id) "
                "VALUES (:node_id, :connector_id, :credential_id)"
            ),
            {
                "node_id": node_id,
                "connector_id": connector_id,
                "credential_id": credential_id,
            },
        )
    return cc_pair_id


@pytest.mark.alembic
def test_prune_requested_only_for_legacy_sharepoint_folders(
    alembic_runner: MigrationContext, alembic_engine: Engine
) -> None:
    alembic_runner.migrate_up_to(DOWN_REVISION, return_current=False)
    with alembic_engine.begin() as conn:
        legacy_space = _seed_pair(
            conn,
            "legacy-space",
            "SHAREPOINT",
            [f"{SITE}/Shared Documents/General", f"{DRIVE}/General"],
        )
        # A renamed library: the old id used its display name, not its URL.
        legacy_name = _seed_pair(
            conn, "legacy-name", "SHAREPOINT", [f"{SITE}/Policies/General"]
        )
        # Under the current drive prefix, but the encoder writes % as %25.
        legacy_percent = _seed_pair(
            conn,
            "legacy-percent",
            "SHAREPOINT",
            [f"{DRIVE}/General", f"{DRIVE}/General/100%Growth"],
        )
        current = _seed_pair(
            conn,
            "current",
            "SHAREPOINT",
            [
                f"{DRIVE}/General",
                f"{DRIVE}/General/00%20-%20Roadmap",
                f"{DRIVE}/General/100%25Growth",
            ],
        )
        other_source = _seed_pair(
            conn, "other-source", "GOOGLE_DRIVE", ["My Drive/Some Folder"]
        )

    alembic_runner.migrate_up_one()

    with alembic_engine.connect() as conn:
        requested = {
            cc_pair_id
            for cc_pair_id, requested_at in conn.execute(
                text("SELECT id, prune_requested_at FROM connector_credential_pair")
            ).tuples()
            if requested_at is not None
        }
    assert requested == {legacy_space, legacy_name, legacy_percent}
    assert current not in requested
    assert other_source not in requested
