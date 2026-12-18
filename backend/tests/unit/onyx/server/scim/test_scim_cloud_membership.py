"""SCIM provisioning writes the cloud workspace membership and takes its seat."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import IntegrityError

from ee.onyx.server.scim.api import create_user, patch_user, replace_user
from ee.onyx.server.scim.models import (
    ScimPatchOperation,
    ScimPatchOperationType,
    ScimPatchRequest,
)
from ee.onyx.server.scim.providers.base import ScimProvider
from onyx.db.enums import AccountType
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from tests.unit.onyx.server.scim.conftest import (
    assert_scim_error,
    make_db_user,
    make_scim_user,
    parse_scim_user,
)

_API = "ee.onyx.server.scim.api"
_TENANT_ID = "tenant_abc"


class _Seams:
    def __init__(
        self,
        has_tenant_mapping: MagicMock,
        add_users_to_tenant: MagicMock,
        enforce_cloud_seat_limit: MagicMock,
        acquire_seat_lock: MagicMock,
        remove_users_from_tenant: MagicMock,
        assign_default_groups: MagicMock,
    ) -> None:
        self.has_tenant_mapping = has_tenant_mapping
        self.add_users_to_tenant = add_users_to_tenant
        self.enforce_cloud_seat_limit = enforce_cloud_seat_limit
        self.acquire_seat_lock = acquire_seat_lock
        self.remove_users_from_tenant = remove_users_from_tenant
        self.assign_default_groups = assign_default_groups

    def set_row(self, active: bool) -> None:
        """The address has a membership row, active or not."""
        self.has_tenant_mapping.side_effect = (
            lambda _email, _tenant, active_only=False: active or not active_only
        )


@pytest.fixture
def membership() -> Generator[_Seams, None, None]:
    """The membership seams, with the deployment left as self-hosted."""
    with (
        patch(f"{_API}.get_current_tenant_id", return_value=_TENANT_ID),
        patch(f"{_API}.has_tenant_mapping", return_value=False) as has_mapping,
        patch(f"{_API}.add_users_to_tenant") as add_users,
        patch(f"{_API}.enforce_cloud_seat_limit") as enforce,
        patch(f"{_API}.acquire_seat_lock") as seat_lock,
        patch(f"{_API}.remove_users_from_tenant") as remove_users,
        patch(f"{_API}.check_seat_availability") as check_seats,
        patch(f"{_API}.assign_user_to_default_groups__no_commit") as assign_groups,
    ):
        check_seats.return_value.available = True
        add_users.side_effect = lambda emails, _tenant_id: list(emails)
        yield _Seams(
            has_mapping, add_users, enforce, seat_lock, remove_users, assign_groups
        )


@pytest.fixture
def cloud(membership: _Seams) -> Generator[_Seams, None, None]:
    with patch(f"{_API}.MULTI_TENANT", True):
        yield membership


def _set_active(active: bool) -> ScimPatchRequest:
    return ScimPatchRequest(
        Operations=[
            ScimPatchOperation(
                op=ScimPatchOperationType.REPLACE, path="active", value=active
            )
        ]
    )


def test_cloud_create_adds_membership_before_commit(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    def add_before_commit(emails: list[str], _tenant_id: str) -> list[str]:
        mock_dal.commit.assert_not_called()
        return emails

    cloud.add_users_to_tenant.side_effect = add_before_commit

    result = create_user(
        user_resource=make_scim_user(userName="new@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result, status=201)
    cloud.add_users_to_tenant.assert_called_once_with(["new@example.com"], _TENANT_ID)
    mock_dal.commit.assert_called_once()
    # The seat lock on the request session would block add_users_to_tenant.
    cloud.acquire_seat_lock.assert_not_called()
    cloud.enforce_cloud_seat_limit.assert_not_called()
    cloud.remove_users_from_tenant.assert_not_called()


def test_cloud_create_failing_after_the_join_removes_the_new_row(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.assign_default_groups.side_effect = RuntimeError("no default group")

    result = create_user(
        user_resource=make_scim_user(userName="new@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 500)
    mock_dal.commit.assert_not_called()
    cloud.remove_users_from_tenant.assert_called_once_with(
        ["new@example.com"], _TENANT_ID
    )


def test_cloud_create_failed_commit_removes_the_new_row(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    mock_dal.commit.side_effect = RuntimeError("connection lost")

    with pytest.raises(RuntimeError):
        create_user(
            user_resource=make_scim_user(userName="new@example.com"),
            _token=mock_token,
            provider=provider,
            db_session=mock_db_session,
        )

    cloud.remove_users_from_tenant.assert_called_once_with(
        ["new@example.com"], _TENANT_ID
    )


def test_cloud_adoption_failing_after_the_join_removes_the_new_row(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    mock_dal.get_user_by_email.return_value = make_db_user(
        email="shadow@example.com", account_type=AccountType.EXT_PERM_USER
    )
    mock_dal.commit.side_effect = IntegrityError("insert", {}, Exception("dup"))

    result = create_user(
        user_resource=make_scim_user(userName="shadow@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 409)
    cloud.remove_users_from_tenant.assert_called_once_with(
        ["shadow@example.com"], _TENANT_ID
    )


def test_cloud_failure_keeps_a_row_another_request_inserted(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    """An admin invite can commit between the lookup and the add."""
    cloud.add_users_to_tenant.side_effect = None
    cloud.add_users_to_tenant.return_value = []
    mock_dal.get_user_by_email.return_value = make_db_user(email="here@example.com")
    mock_dal.commit.side_effect = IntegrityError("insert", {}, Exception("dup"))

    result = create_user(
        user_resource=make_scim_user(userName="here@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 409)
    cloud.add_users_to_tenant.assert_called_once_with(["here@example.com"], _TENANT_ID)
    cloud.remove_users_from_tenant.assert_not_called()


def test_cloud_create_failing_after_its_commit_keeps_the_row(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
) -> None:
    provider = MagicMock(spec=ScimProvider)
    provider.build_user_resource.side_effect = RuntimeError("response failed")

    with pytest.raises(RuntimeError):
        create_user(
            user_resource=make_scim_user(userName="new@example.com"),
            _token=mock_token,
            provider=provider,
            db_session=mock_db_session,
        )

    mock_dal.commit.assert_called_once()
    cloud.remove_users_from_tenant.assert_not_called()


def test_cloud_put_failing_after_its_commit_keeps_the_row(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="back@example.com", is_active=False)
    mock_dal.get_user.return_value = user
    mock_dal.get_user_groups.side_effect = RuntimeError("read failed")

    with pytest.raises(RuntimeError):
        replace_user(
            user_id=str(user.id),
            user_resource=make_scim_user(userName="back@example.com"),
            _token=mock_token,
            provider=provider,
            db_session=mock_db_session,
        )

    mock_dal.commit.assert_called_once()
    cloud.add_users_to_tenant.assert_called_once()
    cloud.remove_users_from_tenant.assert_not_called()


def test_cloud_patch_rename_with_reactivation_joins_under_the_new_address(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="old@example.com", is_active=False)
    mock_dal.get_user.return_value = user

    result = patch_user(
        user_id=str(user.id),
        patch_request=ScimPatchRequest(
            Operations=[
                ScimPatchOperation(
                    op=ScimPatchOperationType.REPLACE,
                    value={
                        "active": True,
                        "emails": [{"value": "new@example.com", "primary": True}],
                    },
                )
            ]
        ),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result)
    cloud.add_users_to_tenant.assert_called_once_with(["new@example.com"], _TENANT_ID)


def test_cloud_create_declined_seat_creates_no_user(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.add_users_to_tenant.side_effect = OnyxError(
        OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "payment method was declined"
    )

    result = create_user(
        user_resource=make_scim_user(userName="new@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 403)
    mock_dal.rollback.assert_called_once()
    mock_dal.commit.assert_not_called()


def test_cloud_create_billing_outage_creates_no_user(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.add_users_to_tenant.side_effect = RuntimeError("stripe unreachable")

    result = create_user(
        user_resource=make_scim_user(userName="new@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 500)
    mock_dal.rollback.assert_called_once()
    mock_dal.commit.assert_not_called()


def test_cloud_create_inactive_user_takes_no_seat(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    result = create_user(
        user_resource=make_scim_user(userName="new@example.com", active=False),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result, status=201)
    cloud.add_users_to_tenant.assert_not_called()
    mock_dal.commit.assert_called_once()


def test_cloud_adoption_of_non_member_adds_membership(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    shadow = make_db_user(
        email="shadow@example.com", account_type=AccountType.EXT_PERM_USER
    )
    mock_dal.get_user_by_email.return_value = shadow

    result = create_user(
        user_resource=make_scim_user(userName="shadow@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result, status=201)
    cloud.add_users_to_tenant.assert_called_once_with(
        ["shadow@example.com"], _TENANT_ID
    )
    cloud.enforce_cloud_seat_limit.assert_not_called()


def test_cloud_adoption_reactivating_a_member_bills_the_seat(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.set_row(active=True)
    mock_dal.get_user_by_email.return_value = make_db_user(
        email="back@example.com", is_active=False
    )

    result = create_user(
        user_resource=make_scim_user(userName="back@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result, status=201)
    cloud.add_users_to_tenant.assert_not_called()
    cloud.enforce_cloud_seat_limit.assert_called_once_with(
        tenant_id=_TENANT_ID, db_session=mock_dal.session
    )


def test_cloud_reactivation_with_an_inactive_row_bills_no_seat(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.set_row(active=False)
    mock_dal.get_user_by_email.return_value = make_db_user(
        email="invited@example.com", is_active=False
    )

    result = create_user(
        user_resource=make_scim_user(userName="invited@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result, status=201)
    cloud.enforce_cloud_seat_limit.assert_not_called()
    cloud.add_users_to_tenant.assert_called_once_with(
        ["invited@example.com"], _TENANT_ID
    )


def test_cloud_adoption_of_active_member_takes_no_seat(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.set_row(active=True)
    mock_dal.get_user_by_email.return_value = make_db_user(email="here@example.com")

    result = create_user(
        user_resource=make_scim_user(userName="here@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result, status=201)
    cloud.enforce_cloud_seat_limit.assert_not_called()
    cloud.remove_users_from_tenant.assert_not_called()


def test_cloud_put_reactivation_of_non_member_adds_membership(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="back@example.com", is_active=False)
    mock_dal.get_user.return_value = user

    result = replace_user(
        user_id=str(user.id),
        user_resource=make_scim_user(userName="back@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result)
    cloud.add_users_to_tenant.assert_called_once_with(["back@example.com"], _TENANT_ID)
    cloud.acquire_seat_lock.assert_not_called()


def test_cloud_put_failing_after_the_join_removes_the_new_row(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="back@example.com", is_active=False)
    mock_dal.get_user.return_value = user
    cloud.assign_default_groups.side_effect = RuntimeError("no default group")

    result = replace_user(
        user_id=str(user.id),
        user_resource=make_scim_user(userName="back@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 500)
    cloud.remove_users_from_tenant.assert_called_once_with(
        ["back@example.com"], _TENANT_ID
    )


def test_cloud_patch_reactivation_of_member_bills_the_seat(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.set_row(active=True)
    user = make_db_user(email="back@example.com", is_active=False)
    mock_dal.get_user.return_value = user

    result = patch_user(
        user_id=str(user.id),
        patch_request=_set_active(True),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result)
    cloud.add_users_to_tenant.assert_not_called()
    cloud.enforce_cloud_seat_limit.assert_called_once_with(
        tenant_id=_TENANT_ID, db_session=mock_dal.session
    )


def test_cloud_patch_reactivation_declined_seat_stays_inactive(
    cloud: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.add_users_to_tenant.side_effect = OnyxError(
        OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "payment method was declined"
    )
    user = make_db_user(email="back@example.com", is_active=False)
    mock_dal.get_user.return_value = user

    result = patch_user(
        user_id=str(user.id),
        patch_request=_set_active(True),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 403)
    mock_dal.update_user.assert_not_called()
    mock_dal.commit.assert_not_called()
    cloud.remove_users_from_tenant.assert_not_called()


def test_self_hosted_create_writes_no_membership(
    membership: _Seams,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    result = create_user(
        user_resource=make_scim_user(userName="new@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result, status=201)
    membership.has_tenant_mapping.assert_not_called()
    membership.add_users_to_tenant.assert_not_called()
    membership.acquire_seat_lock.assert_called_once()
    mock_dal.commit.assert_called_once()
