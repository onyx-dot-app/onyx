from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.db.enums import AccountType, Permission
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.users import list_all_users_basic_info, verify_user_logged_in
from onyx.server.models import MinimalUserSnapshot
from onyx.server.security.models import SecuritySettings
from onyx.server.security.store import _build_env_defaults


def _settings(*, user_directory_admin_only: bool) -> SecuritySettings:
    return _build_env_defaults().model_copy(
        update={"user_directory_admin_only": user_directory_admin_only}
    )


def _request(token_scopes: list[Permission] | None = None) -> MagicMock:
    request = MagicMock()
    request.state = SimpleNamespace(token_scopes=token_scopes)
    return request


def _fake_user(
    email: str, account_type: AccountType = AccountType.STANDARD
) -> MagicMock:
    user = MagicMock()
    user.id = uuid4()
    user.email = email
    user.personal_name = None
    user.preferred_name = None
    user.profile_image_file_id = None
    user.account_type = account_type
    return user


def _snapshot(email: str) -> MinimalUserSnapshot:
    return MinimalUserSnapshot(id=uuid4(), email=email)


@patch(
    "onyx.server.manage.users.get_security_settings",
    return_value=_settings(user_directory_admin_only=True),
)
def test_list_all_users_basic_info_blocks_non_admin_when_directory_restricted(
    _mock_settings: MagicMock,
) -> None:
    """With the flag on, a caller lacking READ_USERS cannot enumerate the directory."""
    user = MagicMock()
    user.effective_permissions = [Permission.BASIC_ACCESS.value]

    with pytest.raises(OnyxError) as exc_info:
        list_all_users_basic_info(
            request=_request(),
            include_api_keys=False,
            user=user,
            db_session=MagicMock(),
        )

    assert exc_info.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS


@patch(
    "onyx.server.manage.users.get_security_settings",
    return_value=_settings(user_directory_admin_only=True),
)
@patch("onyx.server.manage.users.list_minimal_user_snapshots")
def test_list_all_users_basic_info_allows_admin_when_directory_restricted(
    mock_list_users: MagicMock,
    _mock_settings: MagicMock,
) -> None:
    """With the flag on, an admin (FULL_ADMIN_PANEL_ACCESS) still gets the directory."""
    admin = MagicMock()
    admin.effective_permissions = [Permission.FULL_ADMIN_PANEL_ACCESS.value]
    mock_list_users.return_value = [_snapshot("a@example.com")]

    result = list_all_users_basic_info(
        request=_request(),
        include_api_keys=False,
        user=admin,
        db_session=MagicMock(),
    )

    assert [u.email for u in result] == ["a@example.com"]


@patch(
    "onyx.server.manage.users.get_security_settings",
    return_value=_settings(user_directory_admin_only=False),
)
@patch("onyx.server.manage.users.list_minimal_user_snapshots")
def test_list_all_users_basic_info_allows_non_admin_when_flag_off(
    mock_list_users: MagicMock,
    _mock_settings: MagicMock,
) -> None:
    """With the flag off (default), non-admin callers continue to get the directory."""
    basic = MagicMock()
    basic.effective_permissions = [Permission.BASIC_ACCESS.value]
    mock_list_users.return_value = [_snapshot("human@example.com")]

    result = list_all_users_basic_info(
        request=_request(),
        include_api_keys=False,
        user=basic,
        db_session=MagicMock(),
    )

    assert [u.email for u in result] == ["human@example.com"]


@patch(
    "onyx.server.manage.users.get_security_settings",
    return_value=_settings(user_directory_admin_only=True),
)
@patch("onyx.server.manage.users.list_minimal_user_snapshots")
def test_list_all_users_basic_info_takes_only_a_permission_that_gives_resources(
    mock_list_users: MagicMock,
    _mock_settings: MagicMock,
) -> None:
    """Each user holds Basic Access, so as ``manageable_for`` it would
    skip the directory restriction."""
    basic = MagicMock()
    basic.effective_permissions = [Permission.BASIC_ACCESS.value]
    mock_list_users.return_value = [_snapshot("human@example.com")]

    with pytest.raises(OnyxError) as exc_info:
        list_all_users_basic_info(
            request=_request(),
            include_api_keys=False,
            user=basic,
            db_session=MagicMock(),
            manageable_for=Permission.BASIC_ACCESS,
        )

    assert exc_info.value.error_code is OnyxErrorCode.INVALID_INPUT


@patch(
    "onyx.server.manage.users.get_security_settings",
    return_value=_settings(user_directory_admin_only=True),
)
@patch("onyx.server.manage.users.list_minimal_user_snapshots")
def test_a_token_without_the_permission_gets_no_manageable_users(
    mock_list_users: MagicMock,
    _mock_settings: MagicMock,
) -> None:
    """An action manager's token capped to Basic Access cannot use
    ``manageable_for`` to read the directory."""
    manager = _fake_user("manager@example.com")
    manager.effective_permissions = [Permission.MANAGE_ACTIONS.value]
    mock_list_users.return_value = [_snapshot("human@example.com")]

    result = list_all_users_basic_info(
        request=_request([Permission.BASIC_ACCESS]),
        include_api_keys=False,
        user=manager,
        db_session=MagicMock(),
        manageable_for=Permission.MANAGE_ACTIONS,
    )

    assert result == []
    mock_list_users.assert_not_called()


@patch(
    "onyx.server.manage.users.get_security_settings",
    return_value=_settings(user_directory_admin_only=True),
)
def test_an_admin_token_without_read_users_cannot_read_the_directory(
    _mock_settings: MagicMock,
) -> None:
    admin = MagicMock()
    admin.effective_permissions = [Permission.FULL_ADMIN_PANEL_ACCESS.value]

    with pytest.raises(OnyxError) as exc_info:
        list_all_users_basic_info(
            request=_request([Permission.BASIC_ACCESS]),
            include_api_keys=False,
            user=admin,
            db_session=MagicMock(),
        )

    assert exc_info.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS


def test_me_service_account_skips_tenant_mapping_lookup() -> None:
    """/me must not consult the tenant mapping for a multi-tenant service
    account (its synthetic email has no UserTenantMapping row and the lookup
    raises). team_name is the key's own tenant."""
    user = _fake_user(
        "API_KEY__key@abc123onyxapikey.ai",
        account_type=AccountType.SERVICE_ACCOUNT,
    )
    user.oidc_expiry = None

    with (
        patch("onyx.server.manage.users.MULTI_TENANT", True),
        patch(
            "onyx.server.manage.users.get_current_tenant_id",
            return_value="tenant_current",
        ),
        patch(
            "onyx.server.manage.users.fetch_ee_implementation_or_noop",
            side_effect=AssertionError(
                "tenant mapping consulted for a service account"
            ),
        ),
        patch(
            "onyx.server.manage.users.fetch_versioned_implementation_with_fallback",
            return_value=[],
        ),
        patch("onyx.server.manage.users.list_memory_files", return_value=[]),
        patch(
            "onyx.server.manage.users.get_security_settings",
            return_value=_settings(user_directory_admin_only=False),
        ),
        patch("onyx.server.manage.users._get_token_expires_at", return_value=None),
        patch("onyx.server.manage.users.UserInfo") as mock_user_info,
    ):
        verify_user_logged_in(
            request=MagicMock(),
            response=MagicMock(),
            user=user,
            db_session=MagicMock(),
        )

    kwargs = mock_user_info.from_model.call_args.kwargs
    assert kwargs["team_name"] == "tenant_current"
    assert kwargs["tenant_info"].new_tenant is None
    assert kwargs["tenant_info"].invitation is None
