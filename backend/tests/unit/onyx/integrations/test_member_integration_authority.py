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
from onyx.server.features.integrations import admin_api
from onyx.server.features.integrations import api as member_api
from onyx.server.features.integrations.models import (
    IntegrationAvailability,
    IntegrationCreate,
    IntegrationUpdate,
)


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


@pytest.mark.parametrize("route", ["update", "delete"])
def test_the_member_routes_change_only_through_the_own_private_check(
    route: str,
) -> None:
    steps = MagicMock()
    user = MagicMock()
    integration = _own_off_integration(user.id)
    integration.auth_mode = IntegrationAuthMode.INDIVIDUAL
    integration.auth_method = IntegrationAuthMethod.API_KEY
    steps.get_manageable_integration.return_value = integration
    db_session = MagicMock()
    with (
        patch.object(
            member_api, "lock_integration__no_commit", steps.lock, create=True
        ),
        patch.object(
            member_api, "get_manageable_integration", steps.get_manageable_integration
        ),
        patch.object(member_api, "update_integration__no_commit") as update,
        patch.object(member_api, "delete_integration_for_user__no_commit") as delete,
        patch.object(member_api, "admin_detail"),
    ):
        if route == "update":
            member_api.update_own_integration(7, IntegrationUpdate(), user, db_session)
            assert update.call_args.kwargs == {"own_private": True}
            # The checks read the state that the lock protects.
            assert steps.mock_calls[:2] == [
                call.lock(7, db_session),
                call.get_manageable_integration(user, 7, db_session, own_private=True),
            ]
        else:
            member_api.delete_own_integration(7, user, db_session)
            assert delete.call_args.kwargs == {"own_private": True}


@pytest.mark.parametrize(
    ("owner_is_caller", "policy", "given_to_others", "owns"),
    [
        (True, PluginInstallationPolicy.NOT_AVAILABLE, False, True),
        # A manager manages another user's integration, but not on these routes.
        (False, PluginInstallationPolicy.NOT_AVAILABLE, False, False),
        # The caller's own integration that is shared with the organization.
        (True, PluginInstallationPolicy.AVAILABLE, False, False),
        # Given to a group that the caller manages: a token without
        # manage:actions must not change it.
        (True, PluginInstallationPolicy.NOT_AVAILABLE, True, False),
    ],
)
def test_only_the_callers_own_private_integration_is_theirs_to_change(
    owner_is_caller: bool,
    policy: PluginInstallationPolicy,
    given_to_others: bool,
    owns: bool,
) -> None:
    user = MagicMock()
    integration = _own_off_integration(user.id if owner_is_caller else uuid4())
    integration.installation_policy = policy
    with (
        patch.object(
            service, "has_permission", return_value=PermissionAuthority.GLOBAL
        ),
        patch.object(
            service,
            "integrations_given_to_others",
            return_value={7} if given_to_others else set(),
        ),
    ):
        assert service.owns_private_integration(user, integration, MagicMock()) is owns


@pytest.mark.parametrize("given_to_others", [False, True])
def test_the_member_list_marks_private_with_the_member_route_rule(
    given_to_others: bool,
) -> None:
    """A manager's own integration given to a group that it manages is in its
    scope, but the member routes refuse it: the list must not offer the
    Configuration tab and Delete, which call those routes."""
    user = MagicMock()
    integration = _own_off_integration(user.id)
    with (
        patch.object(service, "_shapes", return_value={7: MagicMock()}),
        patch.object(service, "integration_statuses", return_value={7: MagicMock()}),
        patch.object(service, "_access_views", return_value={7: MagicMock()}),
        patch.object(service, "managed_integration_ids", return_value={7}),
        patch.object(service, "list_mcp_servers_by_integration", return_value={}),
        patch.object(service, "_saved_credential_values", return_value={}),
        patch.object(service, "_credential_fields", return_value=[]),
        patch.object(
            service, "has_permission", return_value=PermissionAuthority.GLOBAL
        ),
        patch.object(service, "integrations_outside_manager_scope", return_value=set()),
        patch.object(
            service,
            "integrations_given_to_others",
            return_value={7} if given_to_others else set(),
        ),
        patch.object(service, "MemberIntegration") as view,
    ):
        service._member_views(user, [integration], {}, MagicMock())
    assert view.call_args.kwargs["private_to_you"] is not given_to_others


def _own_create(**sign_in: object) -> IntegrationCreate:
    return IntegrationCreate.model_validate(
        {
            "name": "Mine",
            "config": {"shape": "mcp_server", "server_url": "https://mcp.example.com"},
            **sign_in,
        }
    )


@pytest.mark.parametrize(
    "sign_in",
    [
        {"auth_mode": "shared", "auth_method": "api_key"},
        {"auth_mode": "shared", "auth_method": "oauth2"},
        {"auth_mode": "shared", "auth_method": "client_credentials"},
        # One key for the organization, sent with a personal sign-in.
        {
            "auth_mode": "individual",
            "auth_method": "api_key",
            "organization_fields": {"api_key": "k"},
        },
    ],
)
def test_a_personal_integration_refuses_organization_credentials(
    sign_in: dict[str, object],
) -> None:
    with (
        patch.object(member_api.admin_api, "create_and_commit") as create,
        pytest.raises(OnyxError) as error,
    ):
        member_api.create_own_integration(
            _own_create(**sign_in), MagicMock(), MagicMock()
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert "Admin panel" in error.value.detail
    create.assert_not_called()


@pytest.mark.parametrize(
    "sign_in",
    [
        {"auth_mode": "none"},
        {
            "auth_mode": "individual",
            "auth_method": "api_key",
            "user_fields": {"api_key": "k"},
        },
        {"auth_mode": "individual", "auth_method": "oauth2"},
    ],
)
def test_a_personal_integration_takes_a_personal_sign_in(
    sign_in: dict[str, object],
) -> None:
    user, db_session = MagicMock(), MagicMock()
    with patch.object(member_api.admin_api, "create_and_commit") as create:
        member_api.create_own_integration(_own_create(**sign_in), user, db_session)
    (request, *_), kwargs = create.call_args
    assert request.state is IntegrationAvailability.OFF
    assert kwargs == {"personal": True}


def test_the_creators_key_is_saved_as_their_own_connection() -> None:
    user, db_session = MagicMock(), MagicMock()
    integration = MagicMock(installation_policy=PluginInstallationPolicy.NOT_AVAILABLE)
    request = _own_create(
        auth_mode="individual", auth_method="api_key", user_fields={"api_key": "k"}
    )
    with (
        patch.object(
            admin_api, "create_integration__no_commit", return_value=integration
        ),
        patch.object(admin_api, "save_connection_fields__no_commit") as save,
        patch.object(admin_api, "load_unloaded_mcp_actions"),
        patch.object(admin_api, "admin_detail"),
    ):
        admin_api.create_and_commit(request, user, db_session, personal=True)
    save.assert_called_once_with(integration, user, {"api_key": "k"}, db_session)


def test_a_personal_key_that_the_service_refuses_is_not_saved_at_add() -> None:
    user, db_session = MagicMock(), MagicMock()
    integration = MagicMock(installation_policy=PluginInstallationPolicy.NOT_AVAILABLE)
    request = _own_create(
        auth_mode="individual", auth_method="api_key", user_fields={"api_key": "bad"}
    )
    with (
        patch.object(
            admin_api, "create_integration__no_commit", return_value=integration
        ),
        patch.object(
            admin_api,
            "check_api_key_fields",
            side_effect=OnyxError(OnyxErrorCode.CREDENTIAL_INVALID, "refused"),
        ) as check,
        patch.object(admin_api, "save_connection_fields__no_commit") as save,
        pytest.raises(OnyxError) as error,
    ):
        admin_api.create_and_commit(request, user, db_session, personal=True)
    assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
    check.assert_called_once_with(integration, user, {"api_key": "bad"}, db_session)
    save.assert_not_called()
    db_session.commit.assert_not_called()


@pytest.mark.parametrize(
    ("stored", "update", "refused"),
    [
        # A change to organization credentials.
        (
            (IntegrationAuthMode.INDIVIDUAL, IntegrationAuthMethod.API_KEY),
            {"auth_mode": "shared", "auth_method": "api_key"},
            True,
        ),
        (
            (IntegrationAuthMode.NONE, None),
            {"auth_mode": "shared", "auth_method": "client_credentials"},
            True,
        ),
        # An integration saved with one key before the rule keeps working.
        (
            (IntegrationAuthMode.SHARED, IntegrationAuthMethod.API_KEY),
            {"name": "Renamed"},
            False,
        ),
        (
            (IntegrationAuthMode.SHARED, IntegrationAuthMethod.API_KEY),
            {"auth_mode": "shared", "auth_method": "api_key"},
            False,
        ),
        (
            (IntegrationAuthMode.SHARED, IntegrationAuthMethod.API_KEY),
            {"auth_mode": "individual", "auth_method": "oauth2"},
            False,
        ),
        # A new client for the organization account, with the same method.
        (
            (IntegrationAuthMode.SHARED, IntegrationAuthMethod.CLIENT_CREDENTIALS),
            {
                "oauth_client": {
                    "provider_mode": "manual",
                    "token_url": "https://auth.example.com/token",
                    "client_id": "new",
                    "client_secret": "secret",
                }
            },
            True,
        ),
        # A new client for each user's own sign-in.
        (
            (IntegrationAuthMode.INDIVIDUAL, IntegrationAuthMethod.OAUTH2),
            {
                "oauth_client": {
                    "provider_mode": "manual",
                    "authorization_url": "https://auth.example.com/authorize",
                    "token_url": "https://auth.example.com/token",
                    "client_id": "new",
                }
            },
            False,
        ),
    ],
)
def test_a_personal_integration_cannot_change_to_organization_credentials(
    stored: tuple[IntegrationAuthMode, IntegrationAuthMethod | None],
    update: dict[str, object],
    refused: bool,
) -> None:
    user = MagicMock()
    integration = _own_off_integration(user.id)
    integration.auth_mode, integration.auth_method = stored
    with (
        patch.object(member_api, "lock_integration__no_commit", create=True),
        patch.object(
            member_api, "get_manageable_integration", return_value=integration
        ),
        patch.object(member_api, "update_integration__no_commit") as save,
        patch.object(member_api, "admin_detail"),
    ):
        request = IntegrationUpdate.model_validate(update)
        if refused:
            with pytest.raises(OnyxError) as error:
                member_api.update_own_integration(7, request, user, MagicMock())
            assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
            save.assert_not_called()
        else:
            member_api.update_own_integration(7, request, user, MagicMock())
            save.assert_called_once()


def test_a_personal_integration_takes_no_organization_key_on_update() -> None:
    user = MagicMock()
    integration = _own_off_integration(user.id)
    integration.auth_mode = IntegrationAuthMode.INDIVIDUAL
    integration.auth_method = IntegrationAuthMethod.API_KEY
    with (
        patch.object(member_api, "lock_integration__no_commit", create=True),
        patch.object(
            member_api, "get_manageable_integration", return_value=integration
        ),
        patch.object(member_api, "update_integration__no_commit") as save,
        pytest.raises(OnyxError) as error,
    ):
        member_api.update_own_integration(
            7,
            IntegrationUpdate(organization_fields={"api_key": "k"}),
            user,
            MagicMock(),
        )
    assert error.value.error_code is OnyxErrorCode.INVALID_INPUT
    save.assert_not_called()


def test_an_update_saves_the_organization_key_with_the_sign_in() -> None:
    user, db_session = MagicMock(), MagicMock()
    integration = MagicMock()
    order = MagicMock()
    with (
        patch.object(
            admin_api, "update_integration__no_commit", return_value=integration
        ) as update,
        patch.object(admin_api, "check_api_key_fields") as check,
        patch.object(admin_api, "save_connection_fields__no_commit") as save,
        patch.object(admin_api, "load_unloaded_mcp_actions") as load,
        patch.object(admin_api, "admin_detail"),
    ):
        order.attach_mock(update, "update")
        order.attach_mock(load, "load")
        order.attach_mock(check, "check")
        order.attach_mock(save, "save")
        order.attach_mock(db_session.commit, "commit")
        request = IntegrationUpdate(
            auth_mode="shared",
            auth_method="api_key",
            organization_fields={"api_key": "k"},
        )
        admin_api.update_integration(7, request, user, db_session)
    assert [name for name, *_ in order.mock_calls] == [
        "update",
        "check",
        "save",
        "commit",
        "load",
    ]
    check.assert_called_once_with(integration, None, {"api_key": "k"}, db_session)
    save.assert_called_once_with(integration, None, {"api_key": "k"}, db_session)


def test_an_update_with_a_refused_organization_key_saves_nothing() -> None:
    user, db_session = MagicMock(), MagicMock()
    with (
        patch.object(admin_api, "update_integration__no_commit"),
        patch.object(
            admin_api,
            "check_api_key_fields",
            side_effect=OnyxError(OnyxErrorCode.CREDENTIAL_INVALID, "refused"),
        ),
        patch.object(admin_api, "save_connection_fields__no_commit") as save,
        pytest.raises(OnyxError) as error,
    ):
        admin_api.update_integration(
            7,
            IntegrationUpdate(
                auth_mode="shared",
                auth_method="api_key",
                organization_fields={"api_key": "bad"},
            ),
            user,
            db_session,
        )
    assert error.value.error_code is OnyxErrorCode.CREDENTIAL_INVALID
    save.assert_not_called()
    db_session.commit.assert_not_called()


def test_the_configuration_of_an_own_integration_shows_its_header() -> None:
    user, db_session = MagicMock(), MagicMock()
    integration = _own_off_integration(user.id)
    with (
        patch.object(
            member_api, "get_manageable_integration", return_value=integration
        ) as get,
        patch.object(member_api, "admin_detail") as detail,
    ):
        member_api.get_own_integration_configuration(7, user, db_session)
    get.assert_called_once_with(user, 7, db_session, own_private=True)
    detail.assert_called_once_with(user, integration, db_session, own_private=True)
