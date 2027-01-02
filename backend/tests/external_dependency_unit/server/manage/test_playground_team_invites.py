"""The playground's team rules on invites: people on the inviter's domain only,
no personal addresses, and a cap on people with pending invites counted."""

import contextvars
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from ee.onyx.server.tenants import user_invitations_api
from ee.onyx.server.tenants.models import ApproveUserRequest, RequestInviteRequest
from onyx.auth.invited_users import (
    add_pending_user,
    get_invited_users,
    get_pending_users,
)
from onyx.configs.constants import KV_PENDING_USERS_KEY, KV_USER_STORE_KEY
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.key_value_store.factory import get_kv_store
from onyx.server import usage_limits
from onyx.server.manage import users as manage_users
from onyx.server.manage.models import UserByEmail
from onyx.server.manage.users import bulk_invite_users, remove_invited_user
from shared_configs.contextvars import get_current_tenant_id
from tests.external_dependency_unit.conftest import MakeTestUser


@pytest.fixture(autouse=True)
def _restore_invites() -> Iterator[None]:
    invited, pending = get_invited_users(), get_pending_users()
    yield
    get_kv_store().store(KV_USER_STORE_KEY, invited)
    get_kv_store().store(KV_PENDING_USERS_KEY, pending)


@pytest.fixture
def admin(make_test_user: MakeTestUser) -> User:
    # Its address is on example.com: the team's domain.
    return make_test_user("team-admin", is_admin=True)


@pytest.fixture
def team_cap() -> Iterator[MagicMock]:
    """The playground on, with the tenant's cap on people set by the test."""
    with (
        patch.object(usage_limits, "IS_PLAYGROUND", True),
        patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        patch.object(usage_limits, "tenant_limit_override_fn") as cap,
        patch.object(usage_limits, "mt_cloud_telemetry"),
        patch.object(usage_limits, "get_cache_backend", return_value=MagicMock()),
    ):
        yield cap


def _people(db_session: Session) -> int:
    return len(usage_limits._team_people(db_session, get_current_tenant_id()))


def _member(email: str) -> MagicMock:
    """The signed-in person accepting an invite, without OAuth accounts."""
    return MagicMock(email=email, oauth_accounts=[])


def _address(domain: str = "example.com") -> str:
    return f"teammate-{uuid4().hex[:8]}@{domain}"


def test_pending_invites_count_toward_the_cap(
    db_session: Session, admin: User, team_cap: MagicMock
) -> None:
    team_cap.return_value = _people(db_session) + 2
    first, second, third = _address(), _address(), _address()

    bulk_invite_users([first, second], admin, db_session)
    with pytest.raises(OnyxError) as refused:
        bulk_invite_users([third], admin, db_session)

    assert refused.value.error_code == OnyxErrorCode.RATE_LIMITED
    assert refused.value.extra is not None
    assert refused.value.extra["limit_type"] == "users"
    invited = set(get_invited_users())
    assert {first, second} <= invited
    assert third not in invited


def test_cancelling_an_invite_frees_a_place(
    db_session: Session, admin: User, team_cap: MagicMock
) -> None:
    team_cap.return_value = _people(db_session) + 1
    first, second = _address(), _address()
    bulk_invite_users([first], admin, db_session)

    # Cancelled through the endpoint, under the team lock.
    with patch.object(
        manage_users, "team_admission", wraps=usage_limits.team_admission
    ) as admission:
        remove_invited_user(UserByEmail(user_email=first), admin)
    admission.assert_called_once_with(get_current_tenant_id())
    bulk_invite_users([second], admin, db_session)

    assert second in get_invited_users()


@pytest.mark.parametrize(
    ("domain", "phrase"),
    [("other-company.com", "is not on example.com"), ("gmail.com", "personal")],
    ids=["other_domain", "personal_address"],
)
def test_an_address_off_the_team_domain_is_refused(
    db_session: Session,
    admin: User,
    team_cap: MagicMock,
    domain: str,
    phrase: str,
) -> None:
    team_cap.return_value = _people(db_session) + 10
    teammate, outsider = _address(), _address(domain)

    with pytest.raises(OnyxError) as refused:
        bulk_invite_users([teammate, outsider], admin, db_session)

    assert refused.value.error_code == OnyxErrorCode.PLAYGROUND_RESTRICTED
    assert phrase in refused.value.detail
    # The server states the fact; the web adds the way to sales.
    assert "sales" not in refused.value.detail.lower()
    # The whole batch is refused.
    assert teammate not in get_invited_users()


def test_off_the_playground_no_team_rule_applies(
    db_session: Session, admin: User
) -> None:
    outsider = _address("other-company.com")

    bulk_invite_users([outsider], admin, db_session)

    assert outsider in get_invited_users()


def test_approving_a_join_request_at_the_cap_is_refused(
    db_session: Session, admin: User, team_cap: MagicMock
) -> None:
    team_cap.return_value = _people(db_session)
    requester = _address()
    add_pending_user(requester)

    with (
        patch.object(user_invitations_api, "approve_user_invite") as approve,
        pytest.raises(OnyxError) as refused,
    ):
        user_invitations_api.approve_user(ApproveUserRequest(email=requester), admin)

    assert refused.value.error_code == OnyxErrorCode.RATE_LIMITED
    approve.assert_not_called()


def test_an_address_counts_once(
    db_session: Session, admin: User, team_cap: MagicMock
) -> None:
    """The same address twice in one request takes one place."""
    team_cap.return_value = _people(db_session) + 1
    teammate = _address()

    bulk_invite_users([teammate, teammate.upper()], admin, db_session)

    assert teammate in get_invited_users()


def test_approving_someone_already_invited_takes_no_new_place(
    db_session: Session, admin: User, team_cap: MagicMock
) -> None:
    team_cap.return_value = _people(db_session) + 1
    requester = _address()
    bulk_invite_users([requester], admin, db_session)
    add_pending_user(requester)

    with patch.object(user_invitations_api, "approve_user_invite") as approve:
        user_invitations_api.approve_user(ApproveUserRequest(email=requester), admin)

    approve.assert_called_once()


def test_an_accepted_invite_keeps_its_place_before_sign_in(
    db_session: Session, admin: User, team_cap: MagicMock
) -> None:
    """On multi-tenant an accepted invite leaves the invite list before its
    user signs in to the tenant. Its tenant mapping still counts."""
    accepted = _address()
    team_cap.return_value = _people(db_session) + 1

    with (
        patch.object(usage_limits, "MULTI_TENANT", True),
        patch.object(
            usage_limits,
            "fetch_ee_implementation_or_noop",
            return_value=lambda _tenant_id: {accepted},
        ),
        pytest.raises(OnyxError) as refused,
    ):
        bulk_invite_users([_address()], admin, db_session)

    assert refused.value.error_code == OnyxErrorCode.RATE_LIMITED


def test_two_admins_racing_for_the_last_place_get_one(
    db_session: Session, admin: User
) -> None:
    """Each admission counts the team under the tenant lock. The barrier holds
    the first count until the second arrives or a second passes: without the
    lock both count before either saves, and both would be admitted."""
    barrier = threading.Barrier(2, timeout=1)
    counted: set[int] = set()
    real_invited = usage_limits.get_invited_users

    def invited_after_both_count() -> list[str]:
        # Each worker reads first, then waits for the other: without the lock
        # both count the team before either saves.
        invited = real_invited()
        if threading.get_ident() not in counted:
            counted.add(threading.get_ident())
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                pass
        return invited

    def invite(email: str) -> str:
        with get_session_with_current_tenant() as session:
            try:
                bulk_invite_users([email], admin, session)
            except OnyxError:
                return "refused"
            return "added"

    # Counted before the patched reader is in place, so no thread here
    # reaches the barrier.
    people = len(usage_limits._team_people(db_session, get_current_tenant_id()))
    with (
        patch.object(usage_limits, "IS_PLAYGROUND", True),
        patch.object(usage_limits, "USAGE_LIMITS_ENABLED", True),
        patch.object(usage_limits, "tenant_limit_override_fn") as cap,
        patch.object(usage_limits, "_record_refusal"),
        patch.object(usage_limits, "get_invited_users", invited_after_both_count),
    ):
        cap.return_value = people + 1
        with ThreadPoolExecutor(max_workers=2) as pool:
            # Each worker runs in the caller's context, with its tenant.
            futures = [
                pool.submit(contextvars.copy_context().run, invite, _address())
                for _ in range(2)
            ]
            outcomes = sorted(future.result() for future in futures)

    assert outcomes == ["added", "refused"]


def test_accepting_a_membership_the_team_no_longer_counts_needs_a_place(
    db_session: Session, admin: User, team_cap: MagicMock
) -> None:
    """A retired membership is not a pending invite: accepting it again at the
    cap is refused. A pending invite is counted already and goes through."""
    team_cap.return_value = _people(db_session)
    retired = _address()
    request = RequestInviteRequest(tenant_id=get_current_tenant_id())

    with (
        patch.object(user_invitations_api, "IS_PLAYGROUND", True),
        patch.object(user_invitations_api, "has_tenant_mapping", return_value=True),
        patch.object(user_invitations_api, "accept_user_invite") as accept,
        pytest.raises(OnyxError) as refused,
    ):
        user_invitations_api.accept_invite(request, _member(retired))
    assert refused.value.error_code == OnyxErrorCode.RATE_LIMITED
    accept.assert_not_called()

    team_cap.return_value = _people(db_session) + 1
    invited = _address()
    bulk_invite_users([invited], admin, db_session)
    with (
        patch.object(user_invitations_api, "IS_PLAYGROUND", True),
        patch.object(user_invitations_api, "has_tenant_mapping", return_value=True),
        patch.object(user_invitations_api, "accept_user_invite") as accept,
    ):
        user_invitations_api.accept_invite(request, _member(invited))
    accept.assert_called_once()


def test_accepting_without_an_invitation_reads_no_team(team_cap: MagicMock) -> None:
    """A request for a team the caller was not invited to never counts that
    team, so it cannot learn whether the team is full."""
    team_cap.return_value = 0
    request = RequestInviteRequest(tenant_id=get_current_tenant_id())

    with (
        patch.object(user_invitations_api, "IS_PLAYGROUND", True),
        patch.object(user_invitations_api, "has_tenant_mapping", return_value=False),
        patch.object(user_invitations_api, "check_team_invites") as check,
        patch.object(user_invitations_api, "accept_user_invite") as accept,
        pytest.raises(OnyxError) as refused,
    ):
        user_invitations_api.accept_invite(request, _member(_address()))

    assert refused.value.error_code == OnyxErrorCode.NOT_FOUND
    check.assert_not_called()
    accept.assert_not_called()
