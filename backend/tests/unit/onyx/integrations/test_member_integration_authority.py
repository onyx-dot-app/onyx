from unittest.mock import MagicMock, call, patch
from uuid import uuid4

import pytest

from onyx.db import integration_access
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    PermissionAuthority,
    PluginInstallationPolicy,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations import oauth, service
from onyx.server.features.integrations import api as member_api
from onyx.server.features.integrations.models import IntegrationUpdate


def _own_off_integration(owner_id: object) -> MagicMock:
    integration = MagicMock()
    integration.id = 7
    integration.owner_user_id = owner_id
    integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    return integration


def test_the_creator_of_an_integration_cannot_connect_the_organization_account() -> (
    None
):
    user = MagicMock(is_anonymous=False)
    user.id = uuid4()
    integration = _own_off_integration(user.id)
    integration.auth_method = IntegrationAuthMethod.OAUTH2
    integration.auth_mode = IntegrationAuthMode.SHARED
    with (
        patch.object(service, "managed_integration_ids", return_value=set()),
        patch.object(oauth, "managed_integration_ids", return_value=set(), create=True),
        patch.object(
            service, "has_permission", return_value=PermissionAuthority.GLOBAL
        ),
        patch.object(service, "is_off", return_value=True),
        patch.object(service, "integrations_outside_manager_scope", return_value=[]),
        pytest.raises(OnyxError) as error,
    ):
        oauth._check_may_connect(integration, user, True, MagicMock())
    assert error.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS


@pytest.mark.parametrize(
    ("authority", "private"),
    [
        (PermissionAuthority.NONE, True),
        (PermissionAuthority.SCOPED, False),
        (PermissionAuthority.GLOBAL, False),
    ],
)
def test_only_an_integration_of_a_user_with_no_manager_authority_is_member_private(
    authority: PermissionAuthority, private: bool
) -> None:
    owner = MagicMock()
    db_session = MagicMock()
    db_session.get.return_value = owner
    with (
        patch.object(integration_access, "has_permission", return_value=authority),
        patch.object(
            integration_access,
            "has_global_permission",
            return_value=authority is PermissionAuthority.GLOBAL,
            create=True,
        ),
        patch.object(
            integration_access, "integrations_outside_manager_scope", return_value=[]
        ),
    ):
        result = integration_access.is_member_private(
            _own_off_integration(uuid4()), db_session
        )
    assert result is private


def test_a_member_update_locks_the_integration_before_its_checks() -> None:
    steps = MagicMock()
    user = MagicMock()
    integration = _own_off_integration(user.id)
    integration.auth_mode = IntegrationAuthMode.INDIVIDUAL
    integration.auth_method = IntegrationAuthMethod.API_KEY
    steps.get_manageable_integration.return_value = integration
    db_session = MagicMock()
    with (
        patch.object(
            member_api,
            "lock_integration__no_commit",
            steps.lock_integration__no_commit,
            create=True,
        ),
        patch.object(
            member_api, "get_manageable_integration", steps.get_manageable_integration
        ),
        patch.object(member_api.admin_api, "update_integration"),
    ):
        member_api.update_own_integration(7, IntegrationUpdate(), user, db_session)
    assert steps.mock_calls[:2] == [
        call.lock_integration__no_commit(7, db_session),
        call.get_manageable_integration(user, 7, db_session),
    ]


@pytest.mark.parametrize(
    "integration",
    [
        # A manager manages another user's integration, but not on these routes.
        _own_off_integration(uuid4()),
        # The caller's own integration that is shared with the organization.
        MagicMock(installation_policy=PluginInstallationPolicy.AVAILABLE),
    ],
)
@pytest.mark.parametrize("route", ["update", "delete"])
def test_the_member_routes_change_only_the_callers_own_private_integration(
    integration: MagicMock, route: str
) -> None:
    user = MagicMock()
    if integration.installation_policy is PluginInstallationPolicy.AVAILABLE:
        integration.owner_user_id = user.id
    db_session = MagicMock()
    with (
        patch.object(member_api, "lock_integration__no_commit", create=True),
        patch.object(
            member_api, "get_manageable_integration", return_value=integration
        ),
        patch.object(member_api.admin_api, "update_integration") as update,
        patch.object(member_api.admin_api, "delete_integration") as delete,
        pytest.raises(OnyxError) as error,
    ):
        if route == "update":
            member_api.update_own_integration(7, IntegrationUpdate(), user, db_session)
        else:
            member_api.delete_own_integration(7, user, db_session)
    assert error.value.error_code is OnyxErrorCode.NOT_FOUND
    update.assert_not_called()
    delete.assert_not_called()
