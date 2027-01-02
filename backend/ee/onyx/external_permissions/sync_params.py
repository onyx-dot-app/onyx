from collections.abc import Callable, Generator
from typing import TYPE_CHECKING, Optional

from pydantic import BaseModel, model_validator

from ee.onyx.configs.app_configs import (
    AZURE_DATALAKE_PERMISSION_DOC_SYNC_FREQUENCY,
    AZURE_DATALAKE_PERMISSION_GROUP_SYNC_FREQUENCY,
    BOX_PERMISSION_DOC_SYNC_FREQUENCY,
    BOX_PERMISSION_GROUP_SYNC_FREQUENCY,
    CANVAS_PERMISSION_DOC_SYNC_FREQUENCY,
    CANVAS_PERMISSION_GROUP_SYNC_FREQUENCY,
    CONFLUENCE_PERMISSION_DOC_SYNC_FREQUENCY,
    CONFLUENCE_PERMISSION_GROUP_SYNC_FREQUENCY,
    DEALCLOUD_PERMISSION_SYNC_FREQUENCY,
    DEFAULT_PERMISSION_DOC_SYNC_FREQUENCY,
    EGNYTE_PERMISSION_DOC_SYNC_FREQUENCY,
    EGNYTE_PERMISSION_GROUP_SYNC_FREQUENCY,
    GITHUB_PERMISSION_DOC_SYNC_FREQUENCY,
    GITHUB_PERMISSION_GROUP_SYNC_FREQUENCY,
    GMAIL_PERMISSION_GROUP_SYNC_FREQUENCY,
    GOOGLE_DRIVE_PERMISSION_GROUP_SYNC_FREQUENCY,
    HUBSPOT_PERMISSION_DOC_SYNC_FREQUENCY,
    JIRA_PERMISSION_DOC_SYNC_FREQUENCY,
    JIRA_PERMISSION_GROUP_SYNC_FREQUENCY,
    LINEAR_PERMISSION_DOC_SYNC_FREQUENCY,
    LINEAR_PERMISSION_GROUP_SYNC_FREQUENCY,
    ONEDRIVE_PERMISSION_DOC_SYNC_FREQUENCY_S,
    ONEDRIVE_PERMISSION_GROUP_SYNC_FREQUENCY_S,
    OUTLOOK_PERMISSION_DOC_SYNC_FREQUENCY,
    SHAREPOINT_PERMISSION_DOC_SYNC_FREQUENCY,
    SHAREPOINT_PERMISSION_GROUP_SYNC_FREQUENCY,
    SLACK_PERMISSION_DOC_SYNC_FREQUENCY,
    SMB_PERMISSION_DOC_SYNC_FREQUENCY,
    SMB_PERMISSION_GROUP_SYNC_FREQUENCY,
    TEAMS_PERMISSION_DOC_SYNC_FREQUENCY,
    TEAMS_PERMISSION_GROUP_SYNC_FREQUENCY,
    YOUTRACK_PERMISSION_DOC_SYNC_FREQUENCY,
    YOUTRACK_PERMISSION_GROUP_SYNC_FREQUENCY,
    ZENDESK_PERMISSION_DOC_SYNC_FREQUENCY,
    ZENDESK_PERMISSION_GROUP_SYNC_FREQUENCY,
    ZOOM_PERMISSION_DOC_SYNC_FREQUENCY,
    ZOOM_PERMISSION_GROUP_SYNC_FREQUENCY,
)
from ee.onyx.external_permissions.perm_sync_types import (
    CensoringFuncType,
    CheckpointedDocSyncFuncType,
    DocSyncCheckpointer,
    DocSyncFuncType,
    FetchAllDocumentsFunction,
    FetchAllDocumentsIdsFunction,
    GroupSyncFuncType,
)
from onyx.configs.constants import DocumentSource
from onyx.db.enums import ConnectorCredentialPairStatus

if TYPE_CHECKING:
    from ee.onyx.db.external_perm import ExternalUserGroup  # noqa
    from ee.onyx.external_permissions.models import SyncEntityFailure  # noqa
    from onyx.access.models import DocExternalAccess, ElementExternalAccess  # noqa
    from onyx.context.search.models import InferenceChunk  # noqa
    from onyx.db.models import ConnectorCredentialPair  # noqa
    from onyx.indexing.indexing_heartbeat import IndexingHeartbeatInterface  # noqa


# Sync implementations import their connector SDKs (box_sdk_gen, office365,
# google, github, ...), which cost ~60 MB. Load them on first call so workers
# that only read this config stay small.
def _lazy_doc_sync(load: Callable[[], DocSyncFuncType]) -> DocSyncFuncType:
    def run(
        cc_pair: "ConnectorCredentialPair",
        fetch_all_docs_fn: FetchAllDocumentsFunction,
        fetch_all_docs_ids_fn: FetchAllDocumentsIdsFunction,
        callback: Optional["IndexingHeartbeatInterface"],
    ) -> Generator["ElementExternalAccess", None, None]:
        return load()(cc_pair, fetch_all_docs_fn, fetch_all_docs_ids_fn, callback)

    return run


def _lazy_checkpointed_doc_sync(
    load: Callable[[], CheckpointedDocSyncFuncType],
) -> CheckpointedDocSyncFuncType:
    def run(
        cc_pair: "ConnectorCredentialPair",
        fetch_all_docs_fn: FetchAllDocumentsFunction,
        fetch_all_docs_ids_fn: FetchAllDocumentsIdsFunction,
        callback: Optional["IndexingHeartbeatInterface"],
        checkpointer: DocSyncCheckpointer,
    ) -> Generator["ElementExternalAccess", None, None]:
        return load()(
            cc_pair, fetch_all_docs_fn, fetch_all_docs_ids_fn, callback, checkpointer
        )

    return run


def _lazy_group_sync(load: Callable[[], GroupSyncFuncType]) -> GroupSyncFuncType:
    def run(
        tenant_id: str, cc_pair: "ConnectorCredentialPair"
    ) -> Generator["ExternalUserGroup | SyncEntityFailure", None, None]:
        return load()(tenant_id, cc_pair)

    return run


def _lazy_censoring(load: Callable[[], CensoringFuncType]) -> CensoringFuncType:
    def run(chunks: list["InferenceChunk"], user_email: str) -> list["InferenceChunk"]:
        return load()(chunks, user_email)

    return run


def _load_smb_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.smb.doc_sync import smb_doc_sync

    return smb_doc_sync


def _load_smb_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.smb.group_sync import smb_group_sync

    return smb_group_sync


def _load_azure_datalake_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.azure_datalake.doc_sync import (
        azure_datalake_doc_sync,
    )

    return azure_datalake_doc_sync


def _load_azure_datalake_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.azure_datalake.group_sync import (
        azure_datalake_group_sync,
    )

    return azure_datalake_group_sync


def _load_box_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.box.doc_sync import box_doc_sync

    return box_doc_sync


def _load_box_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.box.group_sync import box_group_sync

    return box_group_sync


def _load_canvas_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.canvas.doc_sync import canvas_doc_sync

    return canvas_doc_sync


def _load_canvas_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.canvas.group_sync import canvas_group_sync

    return canvas_group_sync


def _load_confluence_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.confluence.doc_sync import confluence_doc_sync

    return confluence_doc_sync


def _load_confluence_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.confluence.group_sync import confluence_group_sync

    return confluence_group_sync


def _load_dealcloud_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.dealcloud.doc_sync import dealcloud_doc_sync

    return dealcloud_doc_sync


def _load_dealcloud_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.dealcloud.group_sync import dealcloud_group_sync

    return dealcloud_group_sync


def _load_egnyte_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.egnyte.doc_sync import egnyte_doc_sync

    return egnyte_doc_sync


def _load_egnyte_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.egnyte.group_sync import egnyte_group_sync

    return egnyte_group_sync


def _load_zendesk_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.zendesk.doc_sync import zendesk_doc_sync

    return zendesk_doc_sync


def _load_zendesk_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.zendesk.group_sync import zendesk_group_sync

    return zendesk_group_sync


def _load_github_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.github.doc_sync import github_doc_sync

    return github_doc_sync


def _load_github_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.github.group_sync import github_group_sync

    return github_group_sync


def _load_gmail_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.gmail.doc_sync import gmail_doc_sync

    return gmail_doc_sync


def _load_gmail_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.gmail.group_sync import gmail_group_sync

    return gmail_group_sync


def _load_hubspot_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.hubspot.doc_sync import hubspot_doc_sync

    return hubspot_doc_sync


def _load_gdrive_checkpointed_doc_sync() -> CheckpointedDocSyncFuncType:
    from ee.onyx.external_permissions.google_drive.doc_sync import gdrive_doc_sync

    return gdrive_doc_sync


def _load_gdrive_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.google_drive.group_sync import gdrive_group_sync

    return gdrive_group_sync


def _load_jira_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.jira.doc_sync import jira_doc_sync

    return jira_doc_sync


def _load_jira_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.jira.group_sync import jira_group_sync

    return jira_group_sync


def _load_outlook_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.outlook.doc_sync import outlook_doc_sync

    return outlook_doc_sync


def _load_censor_salesforce_chunks() -> CensoringFuncType:
    from ee.onyx.external_permissions.salesforce.postprocessing import (
        censor_salesforce_chunks,
    )

    return censor_salesforce_chunks


def _load_sharepoint_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.sharepoint.doc_sync import sharepoint_doc_sync

    return sharepoint_doc_sync


def _load_sharepoint_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.sharepoint.group_sync import sharepoint_group_sync

    return sharepoint_group_sync


def _load_onedrive_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.onedrive.doc_sync import onedrive_doc_sync

    return onedrive_doc_sync


def _load_onedrive_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.onedrive.group_sync import onedrive_group_sync

    return onedrive_group_sync


def _load_slack_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.slack.doc_sync import slack_doc_sync

    return slack_doc_sync


def _load_teams_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.teams.doc_sync import teams_doc_sync

    return teams_doc_sync


def _load_teams_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.teams.group_sync import teams_group_sync

    return teams_group_sync


def _load_linear_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.linear.doc_sync import linear_doc_sync

    return linear_doc_sync


def _load_linear_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.linear.group_sync import linear_group_sync

    return linear_group_sync


def _load_youtrack_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.youtrack.doc_sync import youtrack_doc_sync

    return youtrack_doc_sync


def _load_youtrack_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.youtrack.group_sync import youtrack_group_sync

    return youtrack_group_sync


def _load_zoom_doc_sync() -> DocSyncFuncType:
    from ee.onyx.external_permissions.zoom.doc_sync import zoom_doc_sync

    return zoom_doc_sync


def _load_zoom_group_sync() -> GroupSyncFuncType:
    from ee.onyx.external_permissions.zoom.group_sync import zoom_group_sync

    return zoom_group_sync


class DocSyncConfig(BaseModel):
    doc_sync_frequency: int
    initial_index_should_sync: bool
    # Every indexing run reads each document's access, not only the first. For
    # sources whose content can change who may read it (a Zendesk ticket that
    # gains an internal note), so the new content never waits for a doc sync.
    every_index_should_sync: bool = False
    # Exactly one sync func. The checkpointed one is for crawls long enough that a
    # stopped attempt (stall, stop signal, lost lease) must continue where it stopped.
    doc_sync_func: DocSyncFuncType | None = None
    checkpointed_doc_sync_func: CheckpointedDocSyncFuncType | None = None

    @model_validator(mode="after")
    def _one_sync_func(self) -> "DocSyncConfig":
        if (self.doc_sync_func is None) == (self.checkpointed_doc_sync_func is None):
            raise ValueError(
                "Set exactly one of doc_sync_func and checkpointed_doc_sync_func"
            )
        return self


class GroupSyncConfig(BaseModel):
    group_sync_frequency: int
    group_sync_func: GroupSyncFuncType
    group_sync_is_cc_pair_agnostic: bool


class CensoringConfig(BaseModel):
    chunk_censoring_func: CensoringFuncType
    # Whether documents under only private connectors of this source go through
    # the censor too, on top of their private ACL.
    censors_private_connectors: bool


class SyncConfig(BaseModel):
    # None means we don't perform a doc_sync
    doc_sync_config: DocSyncConfig | None = None
    # None means we don't perform a group_sync
    group_sync_config: GroupSyncConfig | None = None
    # None means we don't perform a chunk_censoring
    censoring_config: CensoringConfig | None = None


# No-op doc sync: the mock connector sets permissions while indexing instead.
def mock_doc_sync(
    cc_pair: "ConnectorCredentialPair",  # noqa: ARG001
    fetch_all_docs_fn: FetchAllDocumentsFunction,  # noqa: ARG001
    fetch_all_docs_ids_fn: FetchAllDocumentsIdsFunction,  # noqa: ARG001
    callback: Optional["IndexingHeartbeatInterface"],  # noqa: ARG001
) -> Generator["DocExternalAccess", None, None]:
    """Yields nothing: permissions are set as each document is indexed, and
    nothing here recomputes them."""
    yield from []


_SOURCE_TO_SYNC_CONFIG: dict[DocumentSource, SyncConfig] = {
    DocumentSource.GOOGLE_DRIVE: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=DEFAULT_PERMISSION_DOC_SYNC_FREQUENCY,
            initial_index_should_sync=True,
            checkpointed_doc_sync_func=_lazy_checkpointed_doc_sync(
                _load_gdrive_checkpointed_doc_sync
            ),
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=GOOGLE_DRIVE_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_gdrive_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.CONFLUENCE: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=CONFLUENCE_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_confluence_doc_sync),
            initial_index_should_sync=False,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=CONFLUENCE_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_confluence_group_sync),
            group_sync_is_cc_pair_agnostic=True,
        ),
    ),
    DocumentSource.JIRA: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=JIRA_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_jira_doc_sync),
            initial_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=JIRA_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_jira_group_sync),
            group_sync_is_cc_pair_agnostic=True,
        ),
    ),
    DocumentSource.CANVAS: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=CANVAS_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_canvas_doc_sync),
            initial_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=CANVAS_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_canvas_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.BOX: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=BOX_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_box_doc_sync),
            initial_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=BOX_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_box_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.SLACK: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=SLACK_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_slack_doc_sync),
            initial_index_should_sync=True,
        ),
    ),
    DocumentSource.GMAIL: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=DEFAULT_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_gmail_doc_sync),
            initial_index_should_sync=False,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=GMAIL_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_gmail_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.GITHUB: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=GITHUB_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_github_doc_sync),
            initial_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=GITHUB_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_github_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    # Private Salesforce connectors were indexed with the open ACL before the
    # ACL was keyed on access type, so the censor still covers their records.
    DocumentSource.SALESFORCE: SyncConfig(
        censoring_config=CensoringConfig(
            chunk_censoring_func=_lazy_censoring(_load_censor_salesforce_chunks),
            censors_private_connectors=True,
        ),
    ),
    # HubSpot names the users who may view each record, so there are no groups.
    DocumentSource.HUBSPOT: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=HUBSPOT_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_hubspot_doc_sync),
            # Indexing never fetches viewers (the runner carries access only for
            # checkpointed connectors), so the first doc sync is what grants access.
            initial_index_should_sync=False,
        ),
    ),
    DocumentSource.ZOOM: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=ZOOM_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_zoom_doc_sync),
            initial_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=ZOOM_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_zoom_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.LINEAR: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=LINEAR_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_linear_doc_sync),
            # The runner tells only checkpointed connectors to carry access, so
            # an issue stays private until the first doc sync lists it.
            initial_index_should_sync=False,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=LINEAR_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_linear_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.YOUTRACK: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=YOUTRACK_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_youtrack_doc_sync),
            # Indexing carries no access, so an issue stays private until the
            # first doc sync lists it.
            initial_index_should_sync=False,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=YOUTRACK_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_youtrack_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.ZENDESK: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=ZENDESK_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_zendesk_doc_sync),
            initial_index_should_sync=True,
            # A ticket that gains an internal note must lose its end users when
            # the note is indexed, not at the next doc sync.
            every_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=ZENDESK_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_zendesk_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.DEALCLOUD: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=DEALCLOUD_PERMISSION_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_dealcloud_doc_sync),
            initial_index_should_sync=True,
            # An entry's access is its object's group, which costs no request,
            # so a new entry does not wait hidden for the next doc sync.
            every_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=DEALCLOUD_PERMISSION_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_dealcloud_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.EGNYTE: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=EGNYTE_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_egnyte_doc_sync),
            initial_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=EGNYTE_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_egnyte_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.AZURE_DATALAKE: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=AZURE_DATALAKE_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_azure_datalake_doc_sync),
            # Indexing carries no access, so a file stays private until the
            # first doc sync lists it.
            initial_index_should_sync=False,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=AZURE_DATALAKE_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_azure_datalake_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.SMB: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=SMB_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_smb_doc_sync),
            # Indexing carries no access, so a file stays private until the
            # first doc sync lists it.
            initial_index_should_sync=False,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=SMB_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_smb_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.MOCK_CONNECTOR: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=DEFAULT_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=mock_doc_sync,
            initial_index_should_sync=True,
        ),
    ),
    DocumentSource.TEAMS: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=TEAMS_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_teams_doc_sync),
            initial_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=TEAMS_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_teams_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.OUTLOOK: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=OUTLOOK_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_outlook_doc_sync),
            initial_index_should_sync=True,
        ),
    ),
    DocumentSource.SHAREPOINT: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=SHAREPOINT_PERMISSION_DOC_SYNC_FREQUENCY,
            doc_sync_func=_lazy_doc_sync(_load_sharepoint_doc_sync),
            initial_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=SHAREPOINT_PERMISSION_GROUP_SYNC_FREQUENCY,
            group_sync_func=_lazy_group_sync(_load_sharepoint_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
    DocumentSource.ONEDRIVE: SyncConfig(
        doc_sync_config=DocSyncConfig(
            doc_sync_frequency=ONEDRIVE_PERMISSION_DOC_SYNC_FREQUENCY_S,
            doc_sync_func=_lazy_doc_sync(_load_onedrive_doc_sync),
            initial_index_should_sync=True,
        ),
        group_sync_config=GroupSyncConfig(
            group_sync_frequency=ONEDRIVE_PERMISSION_GROUP_SYNC_FREQUENCY_S,
            group_sync_func=_lazy_group_sync(_load_onedrive_group_sync),
            group_sync_is_cc_pair_agnostic=False,
        ),
    ),
}


def source_requires_doc_sync(source: DocumentSource) -> bool:
    """Checks if the given DocumentSource requires doc syncing."""
    if source not in _SOURCE_TO_SYNC_CONFIG:
        return False
    return _SOURCE_TO_SYNC_CONFIG[source].doc_sync_config is not None


def source_requires_external_group_sync(source: DocumentSource) -> bool:
    """Checks if the given DocumentSource requires external group syncing."""
    if source not in _SOURCE_TO_SYNC_CONFIG:
        return False
    return _SOURCE_TO_SYNC_CONFIG[source].group_sync_config is not None


def doc_permission_sync_seconds(
    source: DocumentSource, status: ConnectorCredentialPairStatus, indexed: bool
) -> int | None:
    """Seconds between a pair's doc permission syncs, before the Cloud multiplier.
    None when its doc sync cannot run now: the source has none, the pair is not
    active, or the source waits for the pair's first successful index."""
    config: SyncConfig | None = _SOURCE_TO_SYNC_CONFIG.get(source)
    doc: DocSyncConfig | None = config.doc_sync_config if config else None
    if doc is None or status != ConnectorCredentialPairStatus.ACTIVE:
        return None
    if doc.initial_index_should_sync and not indexed:
        return None
    return doc.doc_sync_frequency


def external_group_sync_seconds(
    source: DocumentSource, status: ConnectorCredentialPairStatus
) -> int | None:
    """Seconds between a pair's group syncs. None when its group sync cannot run
    now: the source has none, or the pair is paused, invalid, or being deleted."""
    config: SyncConfig | None = _SOURCE_TO_SYNC_CONFIG.get(source)
    group: GroupSyncConfig | None = config.group_sync_config if config else None
    if group is None or not status.is_active():
        return None
    return group.group_sync_frequency


def get_source_perm_sync_config(source: DocumentSource) -> SyncConfig | None:
    """Returns the frequency of the external group sync for the given DocumentSource."""
    return _SOURCE_TO_SYNC_CONFIG.get(source)


def source_group_sync_is_cc_pair_agnostic(source: DocumentSource) -> bool:
    """Checks if the given DocumentSource requires external group syncing."""
    if source not in _SOURCE_TO_SYNC_CONFIG:
        return False

    group_sync_config = _SOURCE_TO_SYNC_CONFIG[source].group_sync_config
    if group_sync_config is None:
        return False

    return group_sync_config.group_sync_is_cc_pair_agnostic


def get_all_cc_pair_agnostic_group_sync_sources() -> set[DocumentSource]:
    """Returns the set of sources that have external group syncing that is cc_pair agnostic."""
    return {
        source
        for source, sync_config in _SOURCE_TO_SYNC_CONFIG.items()
        if sync_config.group_sync_config is not None
        and sync_config.group_sync_config.group_sync_is_cc_pair_agnostic
    }


def check_if_valid_sync_source(source_type: DocumentSource) -> bool:
    return source_type in _SOURCE_TO_SYNC_CONFIG


def get_censoring_only_sources() -> set[DocumentSource]:
    """Sources that check access only at query time (no document permission
    sync). The index opens their perm-synced documents, and the censor decides
    per user."""
    return {
        source
        for source, sync_config in _SOURCE_TO_SYNC_CONFIG.items()
        if sync_config.censoring_config is not None
        and sync_config.doc_sync_config is None
    }


def get_all_censoring_enabled_sources() -> set[DocumentSource]:
    """Returns the set of sources that have censoring enabled."""
    return {
        source
        for source, sync_config in _SOURCE_TO_SYNC_CONFIG.items()
        if sync_config.censoring_config is not None
    }


def source_fetches_permissions_on_every_index(source: DocumentSource) -> bool:
    sync_config = _SOURCE_TO_SYNC_CONFIG.get(source)
    doc_sync_config = sync_config.doc_sync_config if sync_config else None
    return doc_sync_config is not None and doc_sync_config.every_index_should_sync


def source_should_fetch_permissions_during_indexing(source: DocumentSource) -> bool:
    """Returns True if the given DocumentSource requires permissions to be fetched during indexing."""
    if source not in _SOURCE_TO_SYNC_CONFIG:
        return False

    doc_sync_config = _SOURCE_TO_SYNC_CONFIG[source].doc_sync_config
    if doc_sync_config is None:
        return False

    return doc_sync_config.initial_index_should_sync
