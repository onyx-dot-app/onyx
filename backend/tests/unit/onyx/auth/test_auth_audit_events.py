"""Unit tests for audit-event emission from the auth seams in UserManager.

Verifies the right AuditAction / outcome / actor is emitted on login success,
login failure, forgot-password, and email-verify, without coupling to the
heavier register/logout flows (their emit calls follow the same one-line
pattern). Emission itself is covered in tests/unit/onyx/utils/test_audit.py.
"""

import logging
import threading
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.security import OAuth2PasswordRequestForm

from onyx.auth.session_tokens import SessionTokenValue
from onyx.auth.users import UserManager, _get_request_redis_strategy
from onyx.error_handling.exceptions import OnyxError
from tests.utils.audit import audit_events

# Audit emission needs EE and the Enterprise tier.
pytestmark = pytest.mark.usefixtures("enterprise_audit")


@pytest.mark.asyncio
@patch("onyx.auth.users.mt_cloud_identify_user")
async def test_on_after_login_emits_login_success(
    _mock_identify: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = MagicMock(id="u-1", email="user@example.com")
    manager = UserManager(MagicMock())

    with (
        patch("onyx.auth.users.resolve_tenant_for_user", return_value="tenant_dev"),
        caplog.at_level(logging.INFO, logger="onyx.audit"),
    ):
        await manager.on_after_login(user, request=None, response=None)

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["tenant_id"] == "tenant_dev"
    assert events[0]["action"] == "auth.login"
    assert events[0]["outcome"] == "success"
    assert events[0]["actor"]["email"] == "user@example.com"


@pytest.mark.asyncio
@patch("onyx.auth.users.fetch_ee_implementation_or_noop")
async def test_authenticate_unknown_user_emits_login_failure(
    mock_fetch: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_fetch.return_value = lambda _email: None
    manager = UserManager(MagicMock())
    creds = OAuth2PasswordRequestForm(username="user@example.com", password="wrong")

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        result = await manager.authenticate(creds)

    assert result is None
    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "auth.login_failure"
    assert events[0]["outcome"] == "failure"
    assert events[0]["actor"]["email"] == "user@example.com"


@pytest.mark.asyncio
@patch("onyx.auth.users.send_forgot_password_email")
@patch("onyx.auth.users.fetch_ee_implementation_or_noop")
@patch("onyx.auth.users.EMAIL_CONFIGURED", True)
async def test_on_after_forgot_password_emits_event(
    mock_fetch: MagicMock,
    _mock_send: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_fetch.return_value = MagicMock(return_value="tenant_1")
    user = MagicMock(id="u-1", email="user@example.com")
    manager = UserManager(MagicMock())

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        await manager.on_after_forgot_password(user, token="tok", request=None)

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["tenant_id"] == "tenant_1"
    assert events[0]["action"] == "auth.password_forgot"
    assert events[0]["outcome"] == "success"


@pytest.mark.asyncio
@patch("onyx.auth.users.send_user_verification_email")
@patch("onyx.auth.users.get_user_count", new_callable=AsyncMock)
@patch("onyx.auth.users.get_security_settings")
@patch("onyx.auth.users.verify_email_domain")
@patch("onyx.auth.users.EMAIL_CONFIGURED", True)
async def test_on_after_request_verify_emits_event(
    _mock_verify_domain: MagicMock,
    mock_settings: MagicMock,
    mock_count: AsyncMock,
    _mock_send: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_settings.return_value = MagicMock(valid_email_domains=[])
    mock_count.return_value = 1
    user = MagicMock(id="u-1", email="user@example.com")
    manager = UserManager(MagicMock())

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        await manager.on_after_request_verify(user, token="tok", request=None)

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "auth.email_verify"
    assert events[0]["outcome"] == "success"


@pytest.mark.asyncio
async def test_on_after_reset_password_emits_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = MagicMock(id="u-1", email="user@example.com")
    manager = UserManager(MagicMock())

    with (
        patch.object(manager, "revoke_sessions", new=AsyncMock()) as revoke,
        caplog.at_level(logging.INFO, logger="onyx.audit"),
    ):
        await manager.on_after_reset_password(user, request=None)

    revoke.assert_awaited_once_with(user)
    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "auth.password_reset"
    assert events[0]["outcome"] == "success"
    assert events[0]["actor"]["email"] == "user@example.com"


@pytest.mark.asyncio
@pytest.mark.parametrize("resolved", ["tenant_dev", None])
@pytest.mark.parametrize("browser", [None, "tenant_i-1234"])
async def test_failed_cloud_login_uses_only_the_account_workspace(
    resolved: str | None,
    browser: str | None,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ee.onyx.utils import audit
    from onyx.auth import users
    from shared_configs import contextvars

    for module in (audit, users, contextvars):
        monkeypatch.setattr(module, "MULTI_TENANT", True)
    manager = UserManager(MagicMock())
    manager.password_helper = MagicMock()
    manager.password_helper.verify_and_update.return_value = (False, None)
    credentials = OAuth2PasswordRequestForm(
        username="user@example.com", password="wrong"
    )
    token = contextvars.CURRENT_TENANT_ID_CONTEXTVAR.set(browser)
    try:
        with (
            patch.object(
                users,
                "fetch_ee_implementation_or_noop",
                return_value=MagicMock(return_value=resolved),
            ),
            patch.object(
                users, "get_async_session_context_manager", return_value=MagicMock()
            ),
            patch.object(
                users.SQLAlchemyUserDatabase, "get_by_email", return_value=MagicMock()
            ),
            caplog.at_level(logging.INFO, logger="onyx.audit"),
        ):
            assert await manager.authenticate(credentials) is None
        assert contextvars.CURRENT_TENANT_ID_CONTEXTVAR.get() == browser
    finally:
        contextvars.CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
    events = audit_events(caplog)
    if resolved is None:
        assert events == []
    else:
        [event] = events
        assert event["action"] == "auth.login_failure"
        assert event["tenant_id"] == resolved


@pytest.mark.asyncio
@pytest.mark.parametrize("active_at_issuance", [True, False])
async def test_workspace_move_during_login(
    caplog: pytest.LogCaptureFixture, active_at_issuance: bool
) -> None:
    user = MagicMock(id="u-1", email="user@example.com")
    db = MagicMock()
    db.get_by_email = AsyncMock(return_value=user)
    manager = UserManager(db)
    strategy = _get_request_redis_strategy(manager)
    redis = AsyncMock()
    redis.smembers.return_value = set()
    credentials = OAuth2PasswordRequestForm(username=user.email, password="correct")
    with (
        patch("onyx.auth.users.MULTI_TENANT", True),
        patch("onyx.auth.users._tenant_for_email", return_value="tenant_original"),
        patch("onyx.auth.users.get_async_redis_connection", return_value=redis),
        patch.object(manager, "_tenant_session_with_bound_user_db"),
        patch.object(
            manager.password_helper, "verify_and_update", return_value=(True, None)
        ),
        patch("onyx.auth.users.mt_cloud_identify_user"),
        patch("onyx.auth.users.grant_first_admin_if_missing"),
        patch(
            "onyx.auth.users.resolve_tenant_for_user", return_value="tenant_moved"
        ) as resolve,
        caplog.at_level(logging.INFO, logger="onyx.audit"),
    ):
        assert await manager.authenticate(credentials) is user
        membership = MagicMock(return_value=active_at_issuance)
        with patch(
            "onyx.auth.users.fetch_ee_implementation_or_noop", return_value=membership
        ):
            if not active_at_issuance:
                with pytest.raises(OnyxError) as exc:
                    await strategy.write_token(user)
                assert exc.value.status_code == 401
                redis.set.assert_not_awaited()
                resolve.assert_not_awaited()
                return
            await strategy.write_token(user)
            membership.assert_called_once_with("tenant_original", user.email, None)
        await manager.on_after_login(user)

    session = SessionTokenValue.model_validate_json(redis.set.await_args.args[1])
    assert session.tenant_id == "tenant_original"

    assert audit_events(caplog)[0]["tenant_id"] == "tenant_original"
    resolve.assert_not_awaited()


@pytest.mark.asyncio
@patch("onyx.auth.users.get_security_settings", MagicMock())
@patch("onyx.auth.users.verify_email_domain", MagicMock())
@patch("onyx.auth.users.get_user_count", AsyncMock(return_value=1))
@patch("onyx.auth.users.EMAIL_CONFIGURED", True)
@pytest.mark.parametrize(
    ("hook", "sender"),
    [
        (UserManager.on_after_forgot_password, "send_forgot_password_email"),
        (UserManager.on_after_request_verify, "send_user_verification_email"),
    ],
)
async def test_account_emails_are_sent_on_their_own_threads(
    hook: Callable[..., Awaitable[None]], sender: str
) -> None:
    """A mail server can take 30 seconds to answer. On the event loop, all requests
    would wait. On asyncio's default threads, the password checks would."""
    threads: list[threading.Thread] = []
    user = MagicMock(id="u-1", email="user@example.com")
    manager = UserManager(MagicMock())

    with (
        patch("onyx.auth.users._tenant_for_email", return_value="public"),
        patch(
            f"onyx.auth.users.{sender}",
            side_effect=lambda *_a, **_k: threads.append(threading.current_thread()),
        ),
    ):
        await hook(manager, user, token="tok", request=None)

    assert len(threads) == 1
    assert threads[0].name.startswith("auth-email")
