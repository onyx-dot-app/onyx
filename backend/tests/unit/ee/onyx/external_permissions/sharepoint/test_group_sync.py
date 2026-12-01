from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from ee.onyx.db.external_perm import ExternalUserGroup
from ee.onyx.external_permissions.sharepoint import group_sync
from onyx.configs.constants import DocumentSource
from onyx.connectors.microsoft_utils.models import EntraMember, EntraMemberKind
from onyx.connectors.sharepoint.connector import SharepointConnector
from tests.unit.onyx.connectors.microsoft_utils.fake_sharepoint_reader import (
    FakeSharepointReader,
)

_SITE_URL = "https://contoso.sharepoint.com/sites/engineering"


def _cc_pair(connector_specific_config: dict[str, Any]) -> MagicMock:
    cc_pair = MagicMock()
    cc_pair.connector.source = DocumentSource.SHAREPOINT
    cc_pair.connector.connector_specific_config = connector_specific_config
    cc_pair.credential.credential_json = None
    return cc_pair


def _fake_load_credentials(
    self: SharepointConnector,
    credentials: dict[str, Any],  # noqa: ARG001
) -> None:
    self._ops = MagicMock()


@pytest.mark.parametrize("exhaustive", [True, False])
def test_group_sync_uses_the_connector_config_flag(exhaustive: bool) -> None:
    with (
        patch.object(SharepointConnector, "load_credentials", _fake_load_credentials),
        patch.object(
            group_sync, "get_sharepoint_external_groups", return_value=[]
        ) as get_groups,
        patch.object(
            group_sync, "stored_entra_group_names", return_value={}
        ) as stored_names,
    ):
        list(
            group_sync.sharepoint_group_sync(
                "tenant",
                _cc_pair(
                    {"sites": [_SITE_URL], "exhaustive_ad_enumeration": exhaustive}
                ),
            )
        )

    assert get_groups.call_args.args[1] == _SITE_URL
    assert get_groups.call_args.kwargs["enumerate_all_ad_groups"] is exhaustive
    # Tenant-wide enumeration stops at a group limit, so the stored groups
    # are read in both modes.
    stored_names.assert_called_once()


_STORED_GROUPS_MODULE = (
    "ee.onyx.external_permissions.microsoft_utils.stored_entra_groups"
)
_SITE_GROUP_ID = "11111111-1111-1111-1111-111111111111"
_FOLDER_GROUP_ID = "22222222-2222-2222-2222-222222222222"
_NESTED_GROUP_ID = "33333333-3333-3333-3333-333333333333"


def test_entra_groups_only_folders_and_files_name_are_synced() -> None:
    """A folder shared with an Entra group that no site role assignment names
    would otherwise grant no one, so its documents and nodes stay hidden."""
    reader = FakeSharepointReader(
        entra_members={
            _FOLDER_GROUP_ID: [
                EntraMember(kind=EntraMemberKind.USER, id="u1", mail="cy@example.com"),
                EntraMember(
                    kind=EntraMemberKind.GROUP,
                    id=_NESTED_GROUP_ID,
                    display_name="Nested",
                ),
            ],
            _NESTED_GROUP_ID: [
                EntraMember(kind=EntraMemberKind.USER, id="u2", mail="di@example.com")
            ],
        }
    )
    site_group = ExternalUserGroup(
        id=f"Site Members_{_SITE_GROUP_ID}", user_emails=["ada@example.com"]
    )
    stored_ids = {
        f"sharepoint_site members_{_SITE_GROUP_ID}",
        f"sharepoint_folder readers_{_FOLDER_GROUP_ID}",
        f"sharepoint_{_SITE_URL}::members",
    }

    with (
        patch.object(SharepointConnector, "load_credentials", _fake_load_credentials),
        patch.object(
            SharepointConnector, "ops", new_callable=PropertyMock, return_value=reader
        ),
        patch.object(
            group_sync, "get_sharepoint_external_groups", return_value=[site_group]
        ),
        patch(f"{_STORED_GROUPS_MODULE}.get_session_with_current_tenant"),
        patch(
            f"{_STORED_GROUPS_MODULE}.fetch_referenced_external_group_ids_for_cc_pair",
            return_value=stored_ids,
        ),
    ):
        groups = list(
            group_sync.sharepoint_group_sync("tenant", _cc_pair({"sites": [_SITE_URL]}))
        )

    assert groups[0] == site_group
    assert {group.id: group.user_emails for group in groups[1:]} == {
        f"folder readers_{_FOLDER_GROUP_ID}": ["cy@example.com"],
        f"Nested_{_NESTED_GROUP_ID}": ["di@example.com"],
    }
