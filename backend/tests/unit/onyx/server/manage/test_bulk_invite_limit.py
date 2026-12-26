"""Test bulk invite limit for free trial tenants."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock, call, patch

import pytest

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.manage.invite_rate_limit import INVITE_RATE_LIMIT_CACHE_TIMEOUT_S
from onyx.server.manage.models import EmailInviteStatus, UserByEmail
from onyx.server.manage.users import bulk_invite_users, remove_invited_user
from tests.utils.audit import audit_events


def _make_shared_session_mock(next_total: int) -> MagicMock:
    """Build a MagicMock mirroring `get_session_with_shared_schema`.

    The production code does one `INSERT ... ON CONFLICT DO UPDATE ...
    RETURNING total_invites_sent` call against the shared-schema session.
    The mock plays the role of that session: calling the patched factory
    returns a context manager whose `__enter__` yields a session whose
    `.execute(...).scalar_one()` answers with `next_total` — the
    post-increment counter value the DB would have returned.
    """
    session = MagicMock()
    session.execute.return_value.scalar_one.return_value = next_total

    @contextmanager
    def _ctx() -> Iterator[MagicMock]:
        yield session

    mock = MagicMock(side_effect=_ctx)
    mock.session = session
    return mock


@patch(
    "onyx.server.manage.users.get_session_with_shared_schema",
    new_callable=lambda: _make_shared_session_mock(next_total=6),
)
@patch("onyx.server.manage.users.enforce_invite_rate_limit")
@patch("onyx.server.manage.users.get_cache_backend")
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=True)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch("onyx.server.manage.users.get_invited_users", return_value=[])
@patch("onyx.server.manage.users.get_all_user_emails", return_value=[])
@patch("onyx.server.manage.users.enforce_seat_limit_locked")
@patch("onyx.server.manage.users.NUM_FREE_TRIAL_USER_INVITES", 5)
def test_trial_tenant_cannot_exceed_invite_limit(*_mocks: None) -> None:
    """Post-upsert total of 6 exceeds cap=5 — must raise OnyxError."""
    emails = [f"user{i}@example.com" for i in range(6)]

    with pytest.raises(OnyxError) as exc_info:
        bulk_invite_users(emails=emails, current_user=MagicMock())

    assert exc_info.value.error_code == OnyxErrorCode.TRIAL_INVITE_LIMIT_EXCEEDED
    assert "invite limit" in exc_info.value.detail.lower()


@patch(
    "onyx.server.manage.users.get_session_with_shared_schema",
    new_callable=lambda: _make_shared_session_mock(next_total=3),
)
@patch("onyx.server.manage.users.enforce_invite_rate_limit")
@patch("onyx.server.manage.users.get_cache_backend")
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=True)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch("onyx.server.manage.users.get_invited_users", return_value=[])
@patch("onyx.server.manage.users.get_all_user_emails", return_value=[])
@patch("onyx.server.manage.users.write_invited_users", return_value=3)
@patch("onyx.server.manage.users.enforce_seat_limit_locked")
@patch("onyx.server.manage.users.NUM_FREE_TRIAL_USER_INVITES", 5)
@patch(
    "onyx.server.manage.users.fetch_ee_implementation_or_noop",
    return_value=lambda *_args: None,
)
def test_trial_tenant_can_invite_within_limit(*_mocks: None) -> None:
    """Post-upsert total of 3 fits under cap=5 — must succeed."""
    emails = ["user1@example.com", "user2@example.com", "user3@example.com"]

    result = bulk_invite_users(emails=emails, current_user=MagicMock())

    assert result.invited_count == 3
    assert result.email_invite_status == EmailInviteStatus.DISABLED


_TRIAL_PATCHES = [
    patch("onyx.server.manage.users.MULTI_TENANT", True),
    patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False),
    patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=True),
    patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant"),
    patch("onyx.server.manage.users.get_all_user_emails", return_value=[]),
    patch("onyx.server.manage.users.enforce_seat_limit_locked"),
    patch("onyx.server.manage.users.NUM_FREE_TRIAL_USER_INVITES", 400),
]


class _TrialInvite:
    """bulk_invite_users on a trial tenant, with its stores replaced by mocks
    the test can make fail."""

    def __init__(self, next_total: int = 3) -> None:
        self.get_session = _make_shared_session_mock(next_total=next_total)
        self.receipt = MagicMock(name="receipt")
        self.enforce = MagicMock(return_value=self.receipt)
        self.refund = MagicMock()
        self.release = MagicMock()
        self.cache = MagicMock(name="cache")
        self.get_cache = MagicMock(return_value=self.cache)
        # add_users_to_tenant answers with the addresses it gave a new mapping.
        self.add_users = MagicMock(side_effect=lambda emails, _tenant: list(emails))
        self.remove_mapping = MagicMock()
        self.get_invited = MagicMock(return_value=[])
        self.write_invited = MagicMock(return_value=3)
        self.sent = MagicMock(return_value=0)

    def invite(self, emails: list[str]) -> None:
        users = "onyx.server.manage.users"
        patches = [
            *_TRIAL_PATCHES,
            patch(f"{users}.get_session_with_shared_schema", self.get_session),
            patch(f"{users}.enforce_invite_rate_limit", self.enforce),
            patch(f"{users}.refund_invite_rate_limit", self.refund),
            patch(f"{users}.release_trial_invites", self.release),
            patch(f"{users}.trial_invites_sent", self.sent),
            patch(f"{users}.get_cache_backend", self.get_cache),
            patch(
                f"{users}.fetch_ee_implementation_or_noop",
                side_effect=lambda _module, name, _default: {
                    "add_users_to_tenant": self.add_users,
                    "remove_invited_user_from_tenant": self.remove_mapping,
                }[name],
            ),
            patch(f"{users}.get_invited_users", self.get_invited),
            patch(f"{users}.write_invited_users", self.write_invited),
        ]
        for p in patches:
            p.start()
        try:
            bulk_invite_users(emails=emails, current_user=MagicMock())
        finally:
            for p in reversed(patches):
                p.stop()


_THREE = ["user1@example.com", "user2@example.com", "user3@example.com"]


def test_rate_limited_batch_reserves_no_trial_invites() -> None:
    """The daily limit runs first, so a batch it rejects opens no reservation."""
    trial = _TrialInvite()
    trial.enforce.side_effect = OnyxError(
        OnyxErrorCode.RATE_LIMITED, "Invite rate limit exceeded"
    )

    with pytest.raises(OnyxError) as exc_info:
        trial.invite(_THREE)

    assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED
    trial.get_session.session.execute.assert_not_called()
    trial.get_session.session.commit.assert_not_called()


def test_rate_limit_runs_with_a_timeout_and_outside_the_reservation() -> None:
    """A stalled cache must not hold the counter's row lock, and must not hold
    the request for long."""
    trial = _TrialInvite()
    trial.enforce.side_effect = lambda **_: (
        trial.get_session.assert_not_called() or trial.receipt
    )

    trial.invite(_THREE)

    trial.get_cache.assert_called_once_with(
        tenant_id="test_tenant",
        operation_timeout_s=INVITE_RATE_LIMIT_CACHE_TIMEOUT_S,
    )
    trial.get_session.session.commit.assert_called_once()
    trial.refund.assert_not_called()


def test_batch_over_the_lifetime_cap_counts_against_no_rate_limit() -> None:
    trial = _TrialInvite(next_total=401)

    with pytest.raises(OnyxError) as exc_info:
        trial.invite(_THREE)

    assert exc_info.value.error_code == OnyxErrorCode.TRIAL_INVITE_LIMIT_EXCEEDED
    trial.get_session.session.rollback.assert_called_once()
    trial.refund.assert_called_once_with(trial.cache, trial.receipt)
    trial.release.assert_not_called()


def test_failed_reservation_commit_gives_the_daily_allowance_back() -> None:
    trial = _TrialInvite()
    trial.get_session.session.commit.side_effect = RuntimeError("commit failed")

    with pytest.raises(RuntimeError, match="commit failed"):
        trial.invite(_THREE)

    trial.refund.assert_called_once_with(trial.cache, trial.receipt)
    trial.release.assert_not_called()
    trial.write_invited.assert_not_called()


@pytest.mark.parametrize("failing_step", ["add_users", "get_invited", "write_invited"])
@pytest.mark.parametrize(
    "error",
    [OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "declined"), RuntimeError("down")],
)
def test_failure_after_the_reservation_releases_both_budgets(
    failing_step: str, error: Exception
) -> None:
    """A batch that does not reach the invite store keeps no trial invites and
    no daily allowance. The failure reaches the caller."""
    trial = _TrialInvite()
    step = {
        "add_users": trial.add_users,
        "write_invited": trial.write_invited,
    }.get(failing_step)
    if step is not None:
        step.side_effect = error
    else:
        # The first read decides who is new. The second one fails.
        trial.get_invited.side_effect = [[], error]

    with pytest.raises(type(error)):
        trial.invite(_THREE)

    trial.refund.assert_called_once_with(trial.cache, trial.receipt)
    trial.release.assert_called_once()
    assert trial.release.call_args.args[1:] == ("test_tenant", 3)


@pytest.mark.parametrize(
    "emails",
    [
        ["Alice@example.com", "alice@example.com"],
        ["alice@example.com", "Alice@example.com"],
    ],
)
def test_invited_address_in_another_letter_case_is_not_a_new_invite(
    emails: list[str],
) -> None:
    trial = _TrialInvite()
    trial.get_invited.return_value = ["alice@example.com"]

    trial.invite(emails)

    assert trial.enforce.call_args.kwargs["num_invites"] == 0
    trial.get_session.assert_not_called()
    assert trial.write_invited.call_args.args[0] == ["alice@example.com"]


def test_batch_both_limits_reject_gets_the_answer_of_the_cap() -> None:
    """Waiting does not bring the lifetime cap back, so the admin must not be
    told to try again later."""
    trial = _TrialInvite()
    trial.enforce.side_effect = OnyxError(OnyxErrorCode.RATE_LIMITED, "daily")
    trial.sent.return_value = 398

    with pytest.raises(OnyxError) as exc_info:
        trial.invite(_THREE)

    assert exc_info.value.error_code == OnyxErrorCode.TRIAL_INVITE_LIMIT_EXCEEDED
    trial.get_session.session.commit.assert_not_called()


def test_daily_rejection_stands_when_the_counter_cannot_be_read() -> None:
    trial = _TrialInvite()
    trial.enforce.side_effect = OnyxError(OnyxErrorCode.RATE_LIMITED, "daily")
    trial.sent.side_effect = RuntimeError("database down")

    with pytest.raises(OnyxError) as exc_info:
        trial.invite(_THREE)

    assert exc_info.value.error_code == OnyxErrorCode.RATE_LIMITED


def test_failed_store_write_removes_only_the_mappings_this_request_added() -> None:
    trial = _TrialInvite()
    trial.add_users.side_effect = lambda _emails, _tenant: _THREE[1:]
    trial.write_invited.side_effect = RuntimeError("store down")

    with pytest.raises(RuntimeError, match="store down"):
        trial.invite(_THREE)

    assert trial.remove_mapping.call_args_list == [
        call(email, "test_tenant") for email in _THREE[1:]
    ]
    trial.refund.assert_called_once_with(trial.cache, trial.receipt)
    trial.release.assert_called_once()


def test_repeated_address_is_one_invite() -> None:
    trial = _TrialInvite(next_total=1)

    trial.invite(["new@example.com"] * 5 + ["new@EXAMPLE.com", "New@example.com"])

    assert trial.enforce.call_args.kwargs["num_invites"] == 1
    assert trial.get_session.session.execute.call_count == 1
    assert trial.add_users.call_args.args[0] == ["new@example.com"]
    assert trial.write_invited.call_args.args[0] == ["new@example.com"]


@patch("onyx.server.manage.users.get_session_with_shared_schema")
@patch("onyx.server.manage.users.enforce_invite_rate_limit")
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=False)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch("onyx.server.manage.users.get_invited_users", return_value=[])
@patch("onyx.server.manage.users.get_all_user_emails", return_value=[])
@patch("onyx.server.manage.users.write_invited_users", return_value=3)
@patch("onyx.server.manage.users.enforce_seat_limit_locked")
@patch(
    "onyx.server.manage.users.fetch_ee_implementation_or_noop",
    return_value=lambda *_args: None,
)
def test_paid_tenant_bypasses_invite_counter(
    _ee_fetch: MagicMock,
    _seat_limit: MagicMock,
    _write_invited: MagicMock,
    _get_all_user_emails: MagicMock,
    _get_invited_users: MagicMock,
    _get_tenant_id: MagicMock,
    _is_trial: MagicMock,
    _rate_limit: MagicMock,
    mock_get_session: MagicMock,
) -> None:
    """Paid tenants must not read or write the invite counter at all."""
    emails = [f"user{i}@example.com" for i in range(3)]

    result = bulk_invite_users(emails=emails, current_user=MagicMock())

    mock_get_session.assert_not_called()
    assert result.invited_count == 3


_COMMON_PATCHES = [
    patch("onyx.server.manage.users.MULTI_TENANT", False),
    patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant"),
    patch("onyx.server.manage.users.get_invited_users", return_value=[]),
    patch("onyx.server.manage.users.get_all_user_emails", return_value=[]),
    patch("onyx.server.manage.users.write_invited_users", return_value=1),
    patch("onyx.server.manage.users.enforce_seat_limit_locked"),
    patch("onyx.server.manage.users.enforce_invite_rate_limit"),
]


def _with_common_patches(fn: object) -> object:
    for p in reversed(_COMMON_PATCHES):
        fn = p(fn)  # ty: ignore[no-matching-overload]
    return fn


@pytest.mark.usefixtures("enterprise_audit")
@_with_common_patches
@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False)
def test_bulk_invite_emits_user_create(
    _rate_limit: MagicMock,
    _seat_limit: MagicMock,
    _write_invited: MagicMock,
    _get_all_user_emails: MagicMock,
    _get_invited_users: MagicMock,
    _get_tenant_id: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin = MagicMock(id="admin-1", email="admin@example.com")

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        bulk_invite_users(emails=["new@example.com"], current_user=admin)

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "user.create"
    assert events[0]["outcome"] == "success"
    assert events[0]["actor"]["email"] == "admin@example.com"
    assert events[0]["extra"]["invited_emails"] == ["new@example.com"]


@pytest.mark.usefixtures("enterprise_audit")
# Explicit patches (not _with_common_patches): this case needs
# get_invited_users to report the email as already-invited, which the helper
# hardcodes to [] and re-patching from inside the stack doesn't override.
@patch("onyx.server.manage.users.MULTI_TENANT", False)
@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch("onyx.server.manage.users.get_invited_users", return_value=["known@example.com"])
@patch("onyx.server.manage.users.get_all_user_emails", return_value=[])
@patch("onyx.server.manage.users.write_invited_users", return_value=1)
@patch("onyx.server.manage.users.enforce_seat_limit_locked")
@patch("onyx.server.manage.users.enforce_invite_rate_limit")
def test_bulk_invite_reinvite_emits_nothing(
    _rate_limit: MagicMock,
    _seat_limit: MagicMock,
    _write_invited: MagicMock,
    _get_all_user_emails: MagicMock,
    _get_invited_users: MagicMock,
    _get_tenant_id: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        bulk_invite_users(emails=["known@example.com"], current_user=MagicMock())

    assert audit_events(caplog) == []


@_with_common_patches
@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False)
def test_email_invite_status_disabled(*_mocks: None) -> None:
    """When email invites are disabled, status is disabled."""
    result = bulk_invite_users(emails=["user@example.com"], current_user=MagicMock())

    assert result.email_invite_status == EmailInviteStatus.DISABLED


@_with_common_patches
@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", True)
@patch("onyx.server.manage.users.EMAIL_CONFIGURED", False)
def test_email_invite_status_not_configured(*_mocks: None) -> None:
    """When email invites are enabled but no server is configured, status is not_configured."""
    result = bulk_invite_users(emails=["user@example.com"], current_user=MagicMock())

    assert result.email_invite_status == EmailInviteStatus.NOT_CONFIGURED


@_with_common_patches
@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", True)
@patch("onyx.server.manage.users.EMAIL_CONFIGURED", True)
@patch("onyx.server.manage.users.send_user_email_invite")
def test_email_invite_status_sent(mock_send: MagicMock, *_mocks: None) -> None:
    """When email invites are enabled and configured, status is sent."""
    result = bulk_invite_users(
        emails=["user@example.com"], current_user=MagicMock(), db_session=MagicMock()
    )

    mock_send.assert_called_once()
    assert result.email_invite_status == EmailInviteStatus.SENT


@_with_common_patches
@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", True)
@patch("onyx.server.manage.users.EMAIL_CONFIGURED", True)
@patch(
    "onyx.server.manage.users.send_user_email_invite",
    side_effect=Exception("SMTP auth failed"),
)
def test_email_invite_status_send_failed(*_mocks: None) -> None:
    """When email sending throws, status is send_failed and invite is still saved."""
    result = bulk_invite_users(
        emails=["user@example.com"], current_user=MagicMock(), db_session=MagicMock()
    )

    assert result.email_invite_status == EmailInviteStatus.SEND_FAILED
    assert result.invited_count == 1


@_with_common_patches
@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", True)
@patch("onyx.server.manage.users.EMAIL_CONFIGURED", True)
@patch(
    "onyx.server.manage.users.send_user_email_invite",
    side_effect=[Exception("mailbox rejected"), None, None],
)
def test_one_failed_email_does_not_stop_the_others(
    mock_send: MagicMock, *_mocks: None
) -> None:
    emails = ["a@example.com", "b@example.com", "c@example.com", "a@example.com"]

    result = bulk_invite_users(
        emails=emails, current_user=MagicMock(), db_session=MagicMock()
    )

    assert [call.args[0] for call in mock_send.call_args_list] == emails[:3]
    assert result.email_invite_status == EmailInviteStatus.SEND_FAILED


@_with_common_patches
@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", True)
@patch("onyx.server.manage.users.EMAIL_CONFIGURED", True)
@patch(
    "onyx.server.manage.users.send_user_email_invite",
    side_effect=Exception("connection timed out"),
)
def test_a_mail_server_that_is_down_stops_the_emails(
    mock_send: MagicMock, *_mocks: None
) -> None:
    """Each failed send can wait for a timeout, so a dead server must not get
    one attempt per address."""
    emails = [f"user{i}@example.com" for i in range(40)]

    result = bulk_invite_users(
        emails=emails, current_user=MagicMock(), db_session=MagicMock()
    )

    assert mock_send.call_count == 3
    assert result.email_invite_status == EmailInviteStatus.SEND_FAILED


# --- trial-only rate limit gating tests (remove-invited-user) ---


@patch("onyx.server.manage.users.enforce_remove_invited_rate_limit")
@patch("onyx.server.manage.users.remove_user_from_invited_users", return_value=0)
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=False)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch(
    "onyx.server.manage.users.fetch_ee_implementation_or_noop",
    return_value=lambda *_args: None,
)
def test_paid_tenant_bypasses_remove_invited_rate_limit(
    _ee_fetch: MagicMock,
    _get_tenant_id: MagicMock,
    _is_trial: MagicMock,
    _remove_from_invited: MagicMock,
    mock_rate_limit: MagicMock,
) -> None:
    """Paid tenants must not hit the remove-invited rate limiter at all."""
    remove_invited_user(
        user_email=UserByEmail(user_email="user@example.com"),
        current_user=MagicMock(),
    )
    mock_rate_limit.assert_not_called()


@patch("onyx.server.manage.users.enforce_remove_invited_rate_limit")
@patch("onyx.server.manage.users.remove_user_from_invited_users", return_value=0)
@patch("onyx.server.manage.users.get_cache_backend")
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=True)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch(
    "onyx.server.manage.users.fetch_ee_implementation_or_noop",
    return_value=lambda *_args: None,
)
def test_trial_tenant_hits_remove_invited_rate_limit(
    _ee_fetch: MagicMock,
    _get_tenant_id: MagicMock,
    _is_trial: MagicMock,
    _get_redis: MagicMock,
    _remove_from_invited: MagicMock,
    mock_rate_limit: MagicMock,
) -> None:
    """Trial tenants must flow through the remove-invited rate limiter."""
    remove_invited_user(
        user_email=UserByEmail(user_email="user@example.com"),
        current_user=MagicMock(),
    )
    mock_rate_limit.assert_called_once()


# --- seat-lock placement tests (cloud self-deadlock regression) ---


@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False)
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=False)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch("onyx.server.manage.users.get_invited_users", return_value=[])
@patch("onyx.server.manage.users.get_all_user_emails", return_value=[])
@patch("onyx.server.manage.users.write_invited_users", return_value=1)
@patch(
    "onyx.server.manage.users.fetch_ee_implementation_or_noop",
    return_value=lambda *_args: None,
)
@patch("onyx.server.manage.users.enforce_seat_limit_locked")
def test_cloud_invite_skips_request_session_seat_lock(
    mock_enforce: MagicMock, *_mocks: MagicMock
) -> None:
    """Cloud must not take the seat advisory lock on the request session —
    enforcement lives in add_users_to_tenant. A second acquisition here
    self-deadlocks the request (two connections, one tenant lock key)."""
    bulk_invite_users(emails=["new@example.com"], current_user=MagicMock())

    mock_enforce.assert_not_called()


@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False)
@patch("onyx.server.manage.users.MULTI_TENANT", False)
@patch("onyx.server.manage.users.get_invited_users", return_value=[])
@patch("onyx.server.manage.users.get_all_user_emails", return_value=[])
@patch("onyx.server.manage.users.write_invited_users", return_value=1)
@patch("onyx.server.manage.users.enforce_seat_limit_locked")
def test_self_hosted_invite_still_enforces_seat_limit(
    mock_enforce: MagicMock, *_mocks: MagicMock
) -> None:
    """Self-hosted license seats are still enforced on the request session."""
    bulk_invite_users(emails=["new@example.com"], current_user=MagicMock())

    mock_enforce.assert_called_once()


@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=False)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch("onyx.server.manage.users.get_invited_users", return_value=[])
@patch("onyx.server.manage.users.get_all_user_emails", return_value=[])
@patch("onyx.server.manage.users.enforce_seat_limit_locked")
def test_cloud_seat_decline_propagates_from_add_users(*_mocks: MagicMock) -> None:
    """A seat/billing decline raised inside add_users_to_tenant must reach
    the caller as OnyxError — the generic except must not swallow it."""

    def _declining_add_users(*_args: object) -> None:
        raise OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, "card declined")

    with patch(
        "onyx.server.manage.users.fetch_ee_implementation_or_noop",
        return_value=_declining_add_users,
    ):
        with pytest.raises(OnyxError) as exc_info:
            bulk_invite_users(emails=["new@example.com"], current_user=MagicMock())

    assert exc_info.value.error_code == OnyxErrorCode.SEAT_LIMIT_EXCEEDED


# --- one owner for the Stripe seat quantity (cloud) ---


def _record_ee_calls(calls: list[tuple[str, tuple[object, ...]]]) -> MagicMock:
    def fetch(_module: str, name: str, _default: object) -> object:
        return lambda *args: calls.append((name, args))

    return MagicMock(side_effect=fetch)


@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False)
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=False)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch("onyx.server.manage.users.get_invited_users", return_value=[])
@patch("onyx.server.manage.users.get_all_user_emails", return_value=[])
@patch("onyx.server.manage.users.write_invited_users", return_value=1)
def test_cloud_invite_makes_no_billing_call(*_mocks: MagicMock) -> None:
    """An invitation holds no seat. The seat is billed when the invited
    person signs up or accepts."""
    calls: list[tuple[str, tuple[object, ...]]] = []
    with patch(
        "onyx.server.manage.users.fetch_ee_implementation_or_noop",
        _record_ee_calls(calls),
    ):
        bulk_invite_users(emails=["new@example.com"], current_user=MagicMock())

    assert calls == [
        ("add_users_to_tenant", (["new@example.com"], "test_tenant")),
    ]


@patch("onyx.server.manage.users.remove_user_from_invited_users", return_value=0)
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=False)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
def test_cloud_remove_invited_removes_the_row(
    *_mocks: MagicMock,
) -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []
    with patch(
        "onyx.server.manage.users.fetch_ee_implementation_or_noop",
        _record_ee_calls(calls),
    ):
        remove_invited_user(
            user_email=UserByEmail(user_email="gone@example.com"),
            current_user=MagicMock(),
        )

    assert calls == [
        ("remove_invited_user_from_tenant", ("gone@example.com", "test_tenant"))
    ]


@patch("onyx.server.manage.users.remove_user_from_invited_users")
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=False)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
def test_cloud_remove_invited_keeps_the_invitation_when_the_row_stays(
    _get_tenant_id: MagicMock,
    _is_trial: MagicMock,
    mock_remove_from_invited: MagicMock,
) -> None:
    def refuse(*_args: object) -> None:
        raise RuntimeError("catalog is down")

    with (
        patch(
            "onyx.server.manage.users.fetch_ee_implementation_or_noop",
            return_value=refuse,
        ),
        pytest.raises(RuntimeError),
    ):
        remove_invited_user(
            user_email=UserByEmail(user_email="gone@example.com"),
            current_user=MagicMock(),
        )

    mock_remove_from_invited.assert_not_called()


@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False)
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=False)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch("onyx.server.manage.users.get_invited_users", return_value=[])
@patch("onyx.server.manage.users.get_all_user_emails", return_value=[])
@patch("onyx.server.manage.users.write_invited_users")
def test_cloud_invite_fails_when_the_membership_write_fails(
    mock_write_invited: MagicMock, *_mocks: MagicMock
) -> None:
    """A Stripe or database error rolls the membership back. Writing the
    invitation anyway would invite someone who has no row and no seat."""

    def fail(*_args: object) -> None:
        raise RuntimeError("catalog is down")

    with (
        patch(
            "onyx.server.manage.users.fetch_ee_implementation_or_noop",
            return_value=fail,
        ),
        pytest.raises(RuntimeError),
    ):
        bulk_invite_users(emails=["new@example.com"], current_user=MagicMock())

    mock_write_invited.assert_not_called()


@patch("onyx.server.manage.users.ENABLE_EMAIL_INVITES", False)
@patch("onyx.server.manage.users.MULTI_TENANT", True)
@patch("onyx.server.manage.users.is_tenant_on_trial_fn", return_value=False)
@patch("onyx.server.manage.users.get_current_tenant_id", return_value="test_tenant")
@patch("onyx.server.manage.users.get_invited_users", return_value=[])
@patch("onyx.server.manage.users.get_all_user_emails", return_value=[])
@patch(
    "onyx.server.manage.users.write_invited_users",
    side_effect=RuntimeError("store is down"),
)
def test_cloud_invite_takes_back_only_the_rows_it_added(*_mocks: MagicMock) -> None:
    """The invitation store fails after the membership commit. The request
    removes the rows that it added, and not the ones that were there."""
    calls: list[tuple[str, tuple[object, ...]]] = []

    def fetch(_module: str, name: str, _default: object) -> object:
        def call(*args: object) -> list[str] | None:
            calls.append((name, args))
            return ["new@example.com"] if name == "add_users_to_tenant" else None

        return call

    with (
        patch(
            "onyx.server.manage.users.fetch_ee_implementation_or_noop",
            side_effect=fetch,
        ),
        pytest.raises(RuntimeError),
    ):
        bulk_invite_users(
            emails=["new@example.com", "member@example.com"],
            current_user=MagicMock(),
        )

    assert calls[-1] == (
        "remove_invited_user_from_tenant",
        ("new@example.com", "test_tenant"),
    )
    assert [name for name, _ in calls].count("remove_invited_user_from_tenant") == 1
