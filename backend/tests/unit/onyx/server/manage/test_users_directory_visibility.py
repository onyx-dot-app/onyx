from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.db.enums import AccountType, Permission
from onyx.db.users import _get_accepted_user_where_clause
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.users import (
    list_accepted_users,
    list_all_accepted_users,
    list_all_users_basic_info,
    verify_user_logged_in,
)
from onyx.server.security.models import SecuritySettings
from onyx.server.security.store import _build_env_defaults


def _settings(*, user_directory_admin_only: bool) -> SecuritySettings:
    return _build_env_defaults().model_copy(
        update={"user_directory_admin_only": user_directory_admin_only}
    )


def _fake_user(
    email: str, account_type: AccountType = AccountType.STANDARD
) -> MagicMock:
    user = MagicMock()
    user.id = uuid4()
    user.email = email
    user.account_type = account_type
    return user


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
            include_api_keys=False,
            user=user,
            db_session=MagicMock(),
        )

    assert exc_info.value.error_code is OnyxErrorCode.INSUFFICIENT_PERMISSIONS


@patch(
    "onyx.server.manage.users.get_security_settings",
    return_value=_settings(user_directory_admin_only=True),
)
@patch("onyx.server.manage.users.get_all_users")
def test_list_all_users_basic_info_allows_admin_when_directory_restricted(
    mock_get_all_users: MagicMock,
    _mock_settings: MagicMock,
) -> None:
    """With the flag on, an admin (FULL_ADMIN_PANEL_ACCESS) still gets the directory."""
    admin = MagicMock()
    admin.effective_permissions = [Permission.FULL_ADMIN_PANEL_ACCESS.value]
    mock_get_all_users.return_value = [_fake_user("a@example.com")]

    result = list_all_users_basic_info(
        include_api_keys=False,
        user=admin,
        db_session=MagicMock(),
    )

    assert [u.email for u in result] == ["a@example.com"]


@patch(
    "onyx.server.manage.users.get_security_settings",
    return_value=_settings(user_directory_admin_only=False),
)
@patch("onyx.server.manage.users.get_all_users")
def test_list_all_users_basic_info_allows_non_admin_when_flag_off(
    mock_get_all_users: MagicMock,
    _mock_settings: MagicMock,
) -> None:
    """With the flag off (default), non-admin callers continue to get the directory."""
    basic = MagicMock()
    basic.effective_permissions = [Permission.BASIC_ACCESS.value]
    mock_get_all_users.return_value = [
        _fake_user("human@example.com"),
        _fake_user("bot@example.com", account_type=AccountType.BOT),
    ]

    result = list_all_users_basic_info(
        include_api_keys=False,
        user=basic,
        db_session=MagicMock(),
    )

    # BOT accounts are filtered out; human account is returned.
    assert [u.email for u in result] == ["human@example.com"]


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
        patch("onyx.server.manage.users.get_memories_for_user", return_value=[]),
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


@patch("onyx.server.manage.users.get_all_accepted_users", return_value=[])
def test_list_all_accepted_users_includes_external_users(
    mock_get_all_accepted_users: MagicMock,
) -> None:
    db_session = MagicMock()
    result = list_all_accepted_users(_=MagicMock(), db_session=db_session)

    assert result == []
    mock_get_all_accepted_users.assert_called_once_with(
        db_session=db_session,
        include_external=True,
    )


@patch("onyx.server.manage.users.get_total_filtered_users_count", return_value=0)
@patch("onyx.server.manage.users.get_page_of_filtered_users", return_value=[])
def test_list_accepted_users_includes_external_when_filtered(
    mock_get_page: MagicMock,
    mock_get_count: MagicMock,
) -> None:
    db_session = MagicMock()
    list_accepted_users(
        account_types=[AccountType.EXT_PERM_USER],
        roles=[],
        _=MagicMock(),
        db_session=db_session,
    )

    assert mock_get_page.call_args.kwargs["include_external"] is True
    assert mock_get_count.call_args.kwargs["include_external"] is True


def test_accepted_user_where_clause_respects_ext_perm_filter() -> None:
    without_filter = [
        str(clause)
        for clause in _get_accepted_user_where_clause(include_external=False)
    ]
    with_ext_filter = [
        str(clause)
        for clause in _get_accepted_user_where_clause(
            include_external=False,
            account_type_filter=[AccountType.EXT_PERM_USER],
        )
    ]

    assert any("account_type !=" in clause for clause in without_filter)
    assert not any("account_type !=" in clause for clause in with_ext_filter)
