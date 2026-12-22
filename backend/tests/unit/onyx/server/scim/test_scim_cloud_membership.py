"""The order in which a SCIM user write joins the workspace, bills the seat and
commits on cloud. The catalog transaction itself is tested against Postgres in
``test_scim_tenant_membership.py``."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import IntegrityError

from ee.onyx.server.scim.api import create_user, delete_user, patch_user, replace_user
from ee.onyx.server.scim.models import (
    ScimEmail,
    ScimPatchOperation,
    ScimPatchOperationType,
    ScimPatchRequest,
)
from ee.onyx.server.scim.providers.base import ScimProvider
from ee.onyx.server.scim.tenant_membership import TenantMembership
from onyx.db.enums import AccountType
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from tests.unit.onyx.server.scim.conftest import (
    assert_scim_error,
    make_db_user,
    make_scim_user,
    make_user_mapping,
    parse_scim_user,
)

_API = "ee.onyx.server.scim.api"


class _Cloud:
    def __init__(self, calls: MagicMock, assign_default_groups: MagicMock) -> None:
        self.calls = calls
        self.membership: MagicMock = calls.membership
        self.assign_default_groups = assign_default_groups

    def order(self) -> list[str]:
        return [name for name, _args, _kwargs in self.calls.mock_calls]


@pytest.fixture
def cloud(mock_dal: MagicMock) -> Generator[_Cloud, None, None]:
    """A cloud request. ``calls`` records the membership and the tenant commit
    in the order they ran."""
    calls = MagicMock()
    calls.membership = MagicMock(spec=TenantMembership)
    calls.attach_mock(mock_dal.commit, "tenant_commit")
    calls.attach_mock(mock_dal.lock_user, "lock_user")

    @contextmanager
    def membership_for_request() -> Generator[MagicMock, None, None]:
        yield calls.membership

    with (
        patch(f"{_API}.tenant_membership", membership_for_request),
        patch(f"{_API}.MULTI_TENANT", True),
        patch(f"{_API}.assign_user_to_default_groups__no_commit") as assign_groups,
        patch(f"{_API}.remove_user_from_invited_users") as retire_invite,
    ):
        calls.attach_mock(retire_invite, "retire_invite")
        yield _Cloud(calls, assign_groups)


def _set_active(active: bool) -> ScimPatchRequest:
    return ScimPatchRequest(
        Operations=[
            ScimPatchOperation(
                op=ScimPatchOperationType.REPLACE, path="active", value=active
            )
        ]
    )


def test_create_joins_and_bills_before_the_tenant_commit(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    provider: ScimProvider,
) -> None:
    result = create_user(
        user_resource=make_scim_user(userName="new@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result, status=201)
    cloud.membership.join.assert_called_once_with("new@example.com")
    assert cloud.order() == [
        "membership.join",
        "membership.bill_added_seats",
        "membership.release_freed_seats",
        "tenant_commit",
        "membership.commit",
    ]


def test_create_with_a_declined_seat_commits_nothing(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.membership.bill_added_seats.side_effect = OnyxError(
        OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "payment method was declined"
    )

    result = create_user(
        user_resource=make_scim_user(userName="new@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 403)
    mock_dal.rollback.assert_called()
    mock_dal.commit.assert_not_called()
    cloud.membership.commit.assert_not_called()


def test_create_with_unreadable_billing_is_retryable(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.membership.bill_added_seats.side_effect = OnyxError(
        OnyxErrorCode.SERVICE_UNAVAILABLE, "Could not read the workspace's billing."
    )

    result = create_user(
        user_resource=make_scim_user(userName="new@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 503)
    mock_dal.commit.assert_not_called()
    cloud.membership.commit.assert_not_called()


def test_create_with_stripe_unreachable_is_a_scim_error_and_commits_nothing(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    cloud.membership.bill_added_seats.side_effect = ConnectionError("stripe down")

    result = create_user(
        user_resource=make_scim_user(userName="new@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 500)
    mock_dal.rollback.assert_called()
    mock_dal.commit.assert_not_called()
    cloud.membership.commit.assert_not_called()


def test_create_of_an_inactive_user_takes_no_seat(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    provider: ScimProvider,
) -> None:
    result = create_user(
        user_resource=make_scim_user(userName="new@example.com", active=False),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result, status=201)
    assert cloud.order() == [
        "membership.release_freed_seats",
        "tenant_commit",
        "membership.commit",
    ]


def test_create_failing_after_the_seat_leaves_the_catalog_uncommitted(
    cloud: _Cloud,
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
    cloud.membership.commit.assert_not_called()


def test_create_with_a_failed_tenant_commit_leaves_the_catalog_uncommitted(
    cloud: _Cloud,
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

    cloud.membership.commit.assert_not_called()


def test_adoption_joins_and_bills_an_active_user(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    mock_dal.get_user_by_email.return_value = make_db_user(
        email="member@example.com", is_active=True
    )

    result = create_user(
        user_resource=make_scim_user(userName="member@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result, status=201)
    cloud.membership.join.assert_called_once_with("member@example.com")
    assert cloud.order() == [
        "membership.join",
        "membership.bill_added_seats",
        "membership.release_freed_seats",
        "tenant_commit",
        "membership.commit",
    ]


def test_adoption_rejected_for_its_external_id_bills_no_seat(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    """The mapping's unique index rejects the request before the seat."""
    mock_dal.get_user_by_email.return_value = make_db_user(
        email="shadow@example.com", account_type=AccountType.EXT_PERM_USER
    )
    mock_dal.create_user_mapping.side_effect = IntegrityError(
        "INSERT", {}, Exception("duplicate external_id")
    )

    result = create_user(
        user_resource=make_scim_user(userName="shadow@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 409)
    assert cloud.order() == []


def test_put_reactivation_joins_and_bills(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="back@example.com", is_active=False)
    mock_dal.get_user.return_value = user

    def activate(target: MagicMock, **updates: object) -> None:
        target.is_active = updates["is_active"]

    mock_dal.update_user.side_effect = activate

    result = replace_user(
        user_id=str(user.id),
        user_resource=make_scim_user(userName="back@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result)
    cloud.membership.join.assert_called_once_with("back@example.com")
    assert cloud.order() == [
        "membership.join",
        "membership.bill_added_seats",
        "membership.release_freed_seats",
        "tenant_commit",
        "membership.commit",
    ]


def test_put_of_an_active_user_counts_seats_without_a_join(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="member@example.com", is_active=True)
    mock_dal.get_user.return_value = user

    result = replace_user(
        user_id=str(user.id),
        user_resource=make_scim_user(userName="member@example.com"),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result)
    assert cloud.order() == [
        "membership.bill_added_seats",
        "membership.release_freed_seats",
        "tenant_commit",
        "membership.commit",
    ]
    assert cloud.membership.bill_added_seats.call_args.kwargs == {
        "user_activated": False
    }


def test_patch_deactivation_gives_the_seat_back_before_the_commit(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="leaving@example.com", is_active=True)
    mock_dal.get_user.return_value = user

    def deactivate(target: MagicMock, **updates: object) -> None:
        target.is_active = updates["is_active"]

    mock_dal.update_user.side_effect = deactivate

    result = patch_user(
        user_id=str(user.id),
        patch_request=_set_active(False),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result)
    assert cloud.order() == [
        "membership.release_freed_seats",
        "tenant_commit",
        "membership.commit",
    ]


def test_patch_reactivation_with_a_declined_seat_stays_inactive(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="back@example.com", is_active=False)
    mock_dal.get_user.return_value = user

    def activate(target: MagicMock, **updates: object) -> None:
        target.is_active = updates["is_active"]

    mock_dal.update_user.side_effect = activate
    cloud.membership.bill_added_seats.side_effect = OnyxError(
        OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "payment method was declined"
    )

    result = patch_user(
        user_id=str(user.id),
        patch_request=_set_active(True),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 403)
    mock_dal.rollback.assert_called()
    mock_dal.commit.assert_not_called()
    cloud.membership.commit.assert_not_called()


def _rename_to(new_email: str) -> Callable[..., str]:
    """What ``ScimDAL.update_user`` does to the user on a rename."""

    def rename(target: MagicMock, **_updates: object) -> str:
        replaced_email = target.email
        target.email = new_email
        return replaced_email

    return rename


def test_put_rename_moves_the_membership_before_the_seat_and_the_commit(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="old@example.com", is_active=True)
    account = MagicMock(oauth_name="oidc", account_id="subject-1")
    user.oauth_accounts = [account]
    mock_dal.get_user.return_value = user
    mock_dal.update_user.side_effect = _rename_to("new@example.com")

    result = replace_user(
        user_id=str(user.id),
        user_resource=make_scim_user(
            userName="old@example.com",
            emails=[ScimEmail(value="new@example.com", primary=True)],
        ),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result)
    cloud.membership.move.assert_called_once_with(
        "old@example.com", "new@example.com", [("oidc", "subject-1")]
    )
    cloud.calls.retire_invite.assert_called_once_with("old@example.com")
    assert cloud.order() == [
        "membership.move",
        "membership.bill_added_seats",
        # A row that the move left pending frees the user's seat.
        "membership.release_freed_seats",
        "tenant_commit",
        # Under the seat lock, so it cannot remove an invitation that an
        # admin sends to the former address afterwards.
        "retire_invite",
        "membership.commit",
    ]


def test_rename_onto_a_row_with_another_identity_is_a_conflict(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="old@example.com", is_active=True)
    user.oauth_accounts = []
    mock_dal.get_user.return_value = user
    mock_dal.update_user.side_effect = _rename_to("new@example.com")
    cloud.membership.move.side_effect = OnyxError(
        OnyxErrorCode.CONFLICT, "The address is linked to another identity."
    )

    result = replace_user(
        user_id=str(user.id),
        user_resource=make_scim_user(
            userName="old@example.com",
            emails=[ScimEmail(value="new@example.com", primary=True)],
        ),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    assert_scim_error(result, 409)
    mock_dal.rollback.assert_called()
    mock_dal.commit.assert_not_called()
    cloud.membership.commit.assert_not_called()
    # The rename did not happen, so the former address keeps its invitation.
    cloud.calls.retire_invite.assert_not_called()


def test_a_request_without_a_rename_moves_no_membership(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    user = make_db_user(email="member@example.com", is_active=True)
    mock_dal.get_user.return_value = user

    result = patch_user(
        user_id=str(user.id),
        patch_request=_set_active(True),
        _token=mock_token,
        provider=provider,
        db_session=mock_db_session,
    )

    parse_scim_user(result)
    cloud.membership.move.assert_not_called()


def test_delete_reads_the_address_under_the_user_lock_and_commits_the_tenant_first(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
) -> None:
    user = make_db_user(email="stale@example.com", is_active=True)
    mock_dal.get_user.return_value = user
    mock_dal.get_user_mapping_by_user_id.return_value = make_user_mapping(
        user_id=user.id
    )

    def reload_under_lock(target: MagicMock) -> None:
        target.email = "renamed@example.com"

    mock_dal.lock_user.side_effect = reload_under_lock

    result = delete_user(
        user_id=str(user.id), _token=mock_token, db_session=mock_db_session
    )

    assert result.status_code == 204
    cloud.membership.leave.assert_called_once_with("renamed@example.com", [])
    assert cloud.order() == [
        "lock_user",
        "membership.leave",
        "membership.release_freed_seats",
        "tenant_commit",
        "membership.commit",
    ]


def test_delete_with_a_failed_tenant_commit_keeps_the_membership(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
) -> None:
    user = make_db_user(email="member@example.com", is_active=True)
    mock_dal.get_user.return_value = user
    mock_dal.get_user_mapping_by_user_id.return_value = make_user_mapping(
        user_id=user.id
    )
    mock_dal.commit.side_effect = RuntimeError("connection lost")

    with pytest.raises(RuntimeError):
        delete_user(user_id=str(user.id), _token=mock_token, db_session=mock_db_session)

    cloud.membership.commit.assert_not_called()


def test_a_second_delete_is_not_found_and_removes_nothing(
    cloud: _Cloud,
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
) -> None:
    user = make_db_user(email="gone@example.com", is_active=False)
    mock_dal.get_user.return_value = user
    mock_dal.get_user_mapping_by_user_id.return_value = None

    result = delete_user(
        user_id=str(user.id), _token=mock_token, db_session=mock_db_session
    )

    assert_scim_error(result, 404)
    cloud.membership.leave.assert_not_called()
    mock_dal.commit.assert_not_called()


def test_self_hosted_opens_no_catalog_transaction(
    mock_db_session: MagicMock,
    mock_token: MagicMock,
    mock_dal: MagicMock,
    provider: ScimProvider,
) -> None:
    with (
        patch(f"{_API}.check_seat_availability") as check_seats,
        patch(f"{_API}.assign_user_to_default_groups__no_commit"),
        patch(
            "ee.onyx.server.scim.tenant_membership.get_catalog_session"
        ) as catalog_session,
    ):
        check_seats.return_value.available = True
        result = create_user(
            user_resource=make_scim_user(userName="new@example.com"),
            _token=mock_token,
            provider=provider,
            db_session=mock_db_session,
        )

    parse_scim_user(result, status=201)
    catalog_session.assert_not_called()
    mock_dal.commit.assert_called_once()
