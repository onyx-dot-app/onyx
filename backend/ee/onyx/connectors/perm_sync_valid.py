from collections.abc import Callable
from typing import Any

from ee.onyx.external_permissions.azure_datalake.capability_checks import (
    build_azure_datalake_doc_permission_sync_checks,
    build_azure_datalake_group_sync_checks,
)
from ee.onyx.external_permissions.dealcloud.capability_checks import (
    build_dealcloud_doc_permission_sync_checks,
    build_dealcloud_group_sync_checks,
)
from ee.onyx.external_permissions.egnyte.capability_checks import (
    build_egnyte_doc_permission_sync_checks,
    build_egnyte_group_sync_checks,
)
from ee.onyx.external_permissions.linear.capability_checks import (
    build_linear_doc_permission_sync_checks,
    build_linear_group_sync_checks,
)
from ee.onyx.external_permissions.smb.capability_checks import (
    SHARE_PERMISSIONS_CHECK_ID,
    SID_RESOLUTION_CHECK_ID,
    build_smb_doc_permission_sync_checks,
    build_smb_group_sync_checks,
)
from ee.onyx.external_permissions.youtrack.capability_checks import (
    build_youtrack_doc_permission_sync_checks,
    build_youtrack_group_sync_checks,
)
from ee.onyx.external_permissions.zendesk.capability_checks import (
    build_zendesk_doc_permission_sync_checks,
    build_zendesk_group_sync_checks,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.azure_datalake.config import AzureDataLakeConnectorConfig
from onyx.connectors.azure_datalake.connector import AzureDataLakeConnector
from onyx.connectors.box.connector import BoxConnector
from onyx.connectors.canvas.connector import CanvasConnector
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CapabilityCheckResult,
    CapabilityCheckStatus,
    CheckErrorKind,
)
from onyx.connectors.capability_checks.runner import run_capability_checks
from onyx.connectors.confluence.connector import ConfluenceConnector
from onyx.connectors.dealcloud.connector import DealCloudConnector
from onyx.connectors.egnyte.config import EgnyteConnectorConfig
from onyx.connectors.egnyte.connector import EgnyteConnector
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    InconclusiveValidationError,
    NothingToCheckError,
    UnexpectedValidationError,
)
from onyx.connectors.factory import identify_connector_class
from onyx.connectors.google_drive.connector import GoogleDriveConnector
from onyx.connectors.hubspot.capability_checks import (
    build_hubspot_doc_permission_sync_checks,
)
from onyx.connectors.hubspot.connector import HubSpotConnector
from onyx.connectors.interfaces import BaseConnector
from onyx.connectors.linear.config import LinearConnectorConfig
from onyx.connectors.linear.connector import LinearConnector
from onyx.connectors.onedrive.capability_checks import (
    build_onedrive_doc_permission_sync_checks,
    build_onedrive_group_sync_checks,
)
from onyx.connectors.onedrive.connector import OneDriveConnector
from onyx.connectors.registry import CONNECTOR_CLASS_MAP
from onyx.connectors.sharepoint.capability_checks import (
    build_sharepoint_doc_permission_sync_checks,
    build_sharepoint_group_sync_checks,
)
from onyx.connectors.sharepoint.connector import SharepointConnector
from onyx.connectors.smb.connector import SmbConnector
from onyx.connectors.youtrack.config import YouTrackConnectorConfig
from onyx.connectors.youtrack.connector import YouTrackConnector
from onyx.connectors.zendesk.config import ZendeskConnectorConfig
from onyx.connectors.zendesk.connector import ZendeskConnector
from onyx.connectors.zoom.connector import ZoomConnector
from onyx.utils.logger import setup_logger

logger = setup_logger()


def validate_canvas_perm_sync(connector: CanvasConnector) -> None:
    connector.probe_course_user_email_visibility()
    connector.probe_account_user_listing_permission()


def validate_confluence_perm_sync(connector: ConfluenceConnector) -> None:
    """
    Validate that the connector is configured correctly for permissions syncing.

    For Confluence Data Center 9.1+, the REST space-permissions endpoint
    returns HTTP 500 (rather than 403) for non-admin callers
    (CONFSERVER-99908). Probe it once during validation so a missing-admin
    misconfiguration surfaces at connector creation time -- with an
    actionable InsufficientPermissionsError -- instead of as a
    per-space-per-sync HTTP 500 with no clear remediation.
    """
    connector.probe_rest_space_permissions_admin_access()


def validate_drive_perm_sync(connector: GoogleDriveConnector) -> None:
    """
    Validate that the connector is configured correctly for permissions syncing.

    Group sync calls `admin.directory.users.get` for the configured primary
    admin. Probe it here so a misconfigured primary admin (403) fails at
    connector creation instead of every external-group-sync tick.
    """
    connector.probe_directory_admin_permission()


def validate_box_perm_sync(connector: BoxConnector) -> None:
    """
    Group sync enumerates enterprise groups and users, which the indexing path
    never touches. Probe those scopes here so a Box app missing the 'Manage
    groups' / 'Manage users' scopes fails at connector creation instead of
    every group-sync tick.
    """
    connector.probe_group_listing_permission()


def validate_sharepoint_perm_sync(connector: SharepointConnector) -> None:
    """Runs the named checks the way the runner does, so a check whose
    setting is off stays skipped. A failed or incomplete required check
    raises. An inconclusive sample does not: it keeps its report row, but
    proves nothing wrong with the credential."""
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.SHAREPOINT,
        credential_json={},
        connector=connector,
        connector_specific_config={
            "sites": connector.sites,
            "excluded_sites": connector.excluded_sites,
            "excluded_paths": connector.excluded_paths,
            "include_site_pages": connector.include_site_pages,
            "include_site_documents": connector.include_site_documents,
            "treat_sharing_link_as_public": connector.treat_sharing_link_as_public,
            "authority_host": connector.authority_host,
            "graph_api_host": connector.graph_api_host,
        },
        source_operations=connector.ops,
    )
    checks: list[CapabilityCheck] = (
        build_sharepoint_doc_permission_sync_checks()
        + build_sharepoint_group_sync_checks()
    )
    results: list[CapabilityCheckResult] = run_capability_checks(checks, context)
    for result in results:
        if not result.required:
            continue
        if result.status is CapabilityCheckStatus.FAILED:
            raise ConnectorValidationError(result.message)
        if result.status is not CapabilityCheckStatus.INCOMPLETE:
            continue
        if result.error_kind is CheckErrorKind.INCONCLUSIVE:
            logger.info(
                "SharePoint check %s found nothing to test: %s",
                result.check_id,
                result.message,
            )
            continue
        raise UnexpectedValidationError(result.message)


def validate_onedrive_perm_sync(connector: OneDriveConnector) -> None:
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.ONEDRIVE,
        credential_json={},
        connector=connector,
        connector_specific_config=connector.settings.model_dump(),
        source_operations=connector.ops,
    )
    checks = (
        build_onedrive_doc_permission_sync_checks() + build_onedrive_group_sync_checks()
    )
    for check in checks:
        check.run(context)


def validate_linear_perm_sync(connector: LinearConnector) -> None:
    """Scheduled syncs validate through here, not the named-check runner, so
    the same checks run before each sync: a user who became a guest after
    setup would otherwise hide every issue outside the guest's own teams."""
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.LINEAR,
        credential_json={},
        connector=connector,
        connector_specific_config=LinearConnectorConfig(
            team_keys=connector.team_keys, projects=connector.projects
        ).model_dump(mode="json"),
        source_operations=connector.ops,
    )
    for check in (
        build_linear_doc_permission_sync_checks() + build_linear_group_sync_checks()
    ):
        check.run(context)


def _run_each_once(
    checks: list[CapabilityCheck], context: CapabilityCheckContext
) -> None:
    """Checks mirrored across both capabilities share an id and run once."""
    for check in {check.check_id: check for check in checks}.values():
        check.run(context)


def validate_dealcloud_perm_sync(connector: DealCloudConnector) -> None:
    """Index runs and scheduled doc syncs validate through here, so they stop
    when the API user loses the User Management capability."""
    _run_each_once(
        build_dealcloud_doc_permission_sync_checks()
        + build_dealcloud_group_sync_checks(),
        CapabilityCheckContext(
            source=DocumentSource.DEALCLOUD,
            credential_json={},
            source_operations=connector.ops,
        ),
    )


def validate_youtrack_perm_sync(connector: YouTrackConnector) -> None:
    """Scheduled syncs validate through here, so a token that lost admin read
    or Override Visibility Restrictions fails the sync instead of hiding every
    restricted issue."""
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.YOUTRACK,
        credential_json={},
        connector=connector,
        connector_specific_config=YouTrackConnectorConfig(
            base_url=connector.base_url, projects=connector.projects
        ).model_dump(mode="json"),
        source_operations=connector.ops,
    )
    _run_each_once(
        build_youtrack_doc_permission_sync_checks()
        + build_youtrack_group_sync_checks(),
        context,
    )


def validate_zendesk_perm_sync(connector: ZendeskConnector) -> None:
    """Scheduled syncs validate through here, so a token that lost admin
    access fails the sync instead of shrinking every group and ACL."""
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.ZENDESK,
        credential_json={},
        connector=connector,
        connector_specific_config=ZendeskConnectorConfig(
            content_type=connector.content_type,
            calls_per_minute=connector.calls_per_minute,
            grant_end_users=connector.grant_end_users,
        ).model_dump(mode="json"),
        source_operations=connector.ops,
    )
    form_state = context.form_state
    if form_state is None:
        raise RuntimeError("Bug: the Zendesk config did not validate.")
    checks: dict[str, CapabilityCheck] = {
        check.check_id: check
        for check in build_zendesk_doc_permission_sync_checks()
        + build_zendesk_group_sync_checks()
        if check.applies(form_state)
    }
    for check in checks.values():
        check.run(context)


def _run_egnyte_checks(
    connector: EgnyteConnector, checks: list[CapabilityCheck]
) -> None:
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.EGNYTE,
        credential_json={},
        connector=connector,
        connector_specific_config=EgnyteConnectorConfig(
            folder_path=connector.folder_path
        ).model_dump(mode="json"),
        source_operations=connector.ops,
    )
    _run_each_once(checks, context)


def validate_egnyte_perm_sync(connector: EgnyteConnector) -> None:
    """Scheduled syncs validate through here, so a token that lost its
    administrator or a scope fails the sync instead of narrowing access."""
    _run_egnyte_checks(
        connector,
        build_egnyte_doc_permission_sync_checks() + build_egnyte_group_sync_checks(),
    )


def validate_egnyte_group_sync(connector: EgnyteConnector) -> None:
    """Group membership does not depend on the configured folder, so a
    renamed folder does not stop group sync."""
    _run_egnyte_checks(connector, build_egnyte_group_sync_checks())


def validate_azure_datalake_perm_sync(connector: AzureDataLakeConnector) -> None:
    """Scheduled syncs validate through here, so an app that lost a role or a
    Graph permission fails the sync instead of making files private."""
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.AZURE_DATALAKE,
        credential_json=connector.ops.credentials_provider.get_credentials(),
        connector=connector,
        connector_specific_config=AzureDataLakeConnectorConfig(
            account_name=connector.account_name,
            container_name=connector.container_name,
            path_prefix=connector.path_prefix,
        ).model_dump(mode="json"),
        source_operations=connector.ops,
    )
    checks: dict[str, CapabilityCheck] = {
        check.check_id: check
        for check in build_azure_datalake_doc_permission_sync_checks()
        + build_azure_datalake_group_sync_checks()
    }
    for check in checks.values():
        try:
            check.run(context)
        except InconclusiveValidationError as e:
            logger.info(
                "Azure Data Lake check %s could not decide: %s", check.check_id, e
            )


def smb_check_context(connector: SmbConnector) -> CapabilityCheckContext:
    return CapabilityCheckContext(
        source=DocumentSource.SMB,
        credential_json=connector.ops.credentials_provider.get_credentials(),
        connector=connector,
        connector_specific_config=connector.config().model_dump(mode="json"),
        source_operations=connector.ops,
    )


def validate_smb_perm_sync(connector: SmbConnector) -> None:
    """Scheduled syncs validate through here, so a service account that lost
    its directory access fails the sync instead of emptying every group. The
    share permissions check does not stop a sync: the doc sync removes
    access on a share that is not shown to let in every domain user, which a
    stopped sync could not do."""
    context: CapabilityCheckContext = smb_check_context(connector)
    # Checks mirrored across both capabilities share an id and run once. The
    # SID check is for setup only: files whose readers Onyx cannot name get
    # no access from the sync, which a stopped sync could not give them.
    checks: dict[str, CapabilityCheck] = {
        check.check_id: check
        for check in build_smb_doc_permission_sync_checks()
        + build_smb_group_sync_checks()
        if check.check_id not in (SID_RESOLUTION_CHECK_ID, SHARE_PERMISSIONS_CHECK_ID)
    }
    for check in checks.values():
        check.run(context)


def validate_smb_group_sync(connector: SmbConnector) -> None:
    """The group sync validates the directory only. The file checks read a
    sample of access lists, and a sample that turned private must not stop
    the group memberships from being refreshed."""
    context: CapabilityCheckContext = smb_check_context(connector)
    for check in build_smb_group_sync_checks():
        check.run(context)


def validate_zoom_perm_sync(connector: ZoomConnector) -> None:
    """
    Permission sync reads each recording's share settings, its registered
    viewers and the account's sign-in rules, three scopes the indexing path
    never touches, and its group sync lists the account's users. Probe them
    here so an app missing one fails at connector creation instead of indexing
    every transcript as readable by its owner alone.
    """
    connector.probe_recording_access_permissions()


def validate_hubspot_perm_sync(connector: HubSpotConnector) -> None:
    """A missing scope fails the attempt with the refused call named, instead of
    a sync that leaves every record hidden."""
    context: CapabilityCheckContext = CapabilityCheckContext(
        source=DocumentSource.HUBSPOT,
        credential_json={},
        connector=connector,
        connector_specific_config=connector.settings.model_dump(),
        source_operations=connector.ops,
    )
    for check in build_hubspot_doc_permission_sync_checks():
        try:
            check.run(context)
        except NothingToCheckError as e:
            logger.info("HubSpot check %s found nothing to test: %s", check.check_id, e)


# The single source of truth for which connectors carry a real perm-sync probe:
# ``validate_perm_sync`` dispatches through it, and the capability check
# framework derives probe-bearing sources from it via
# ``source_has_perm_sync_probe``. Values take the matching connector subclass;
# ``Any`` because a heterogeneous dict cannot express the per-entry pairing.
_VALIDATOR_BY_CONNECTOR_CLASS: dict[type[BaseConnector], Callable[[Any], None]] = {
    AzureDataLakeConnector: validate_azure_datalake_perm_sync,
    BoxConnector: validate_box_perm_sync,
    CanvasConnector: validate_canvas_perm_sync,
    DealCloudConnector: validate_dealcloud_perm_sync,
    EgnyteConnector: validate_egnyte_perm_sync,
    ConfluenceConnector: validate_confluence_perm_sync,
    GoogleDriveConnector: validate_drive_perm_sync,
    LinearConnector: validate_linear_perm_sync,
    HubSpotConnector: validate_hubspot_perm_sync,
    OneDriveConnector: validate_onedrive_perm_sync,
    SharepointConnector: validate_sharepoint_perm_sync,
    SmbConnector: validate_smb_perm_sync,
    YouTrackConnector: validate_youtrack_perm_sync,
    ZendeskConnector: validate_zendesk_perm_sync,
    ZoomConnector: validate_zoom_perm_sync,
}


def validate_perm_sync(connector: BaseConnector) -> None:
    """
    Override this if your connector needs to validate permissions syncing.
    Raise an exception if invalid, otherwise do nothing.

    Default is a no-op (always successful).
    """
    for connector_class, validator in _VALIDATOR_BY_CONNECTOR_CLASS.items():
        if isinstance(connector, connector_class):
            validator(connector)
            return


def source_has_perm_sync_probe(source: DocumentSource) -> bool:
    """
    Returns whether ``validate_perm_sync`` reaches a real probe for a source.

    Mirrors the isinstance dispatch above (``issubclass``, so a connector class
    deriving from a probe-bearing one counts the same way). A source without a
    connector class reaches no probe.
    """
    if source not in CONNECTOR_CLASS_MAP:
        return False
    connector_class = identify_connector_class(source)
    return any(
        issubclass(connector_class, probe_class)
        for probe_class in _VALIDATOR_BY_CONNECTOR_CLASS
    )
