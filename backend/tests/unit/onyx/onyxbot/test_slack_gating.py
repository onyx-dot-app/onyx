"""Tests for Slack bot gating and seat limit enforcement."""

from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx.db.enums import AccountType
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.settings.models import ApplicationStatus

_HANDLE_MSG = "onyx.onyxbot.slack.handlers.handle_message"
_LISTENER = "onyx.onyxbot.slack.listener"


def _make_socket_request(
    req_type: str = "events_api",
    event: dict | None = None,
) -> MagicMock:
    """Create a mock SocketModeRequest."""
    req = MagicMock()
    req.type = req_type
    if req_type == "events_api":
        req.payload = {
            "event": event or {"type": "message", "channel": "C123", "ts": "1234.5678"}
        }
    elif req_type == "slash_commands":
        req.payload = {"channel_id": "C123"}
    else:
        req.payload = {}
    return req


def _make_license_metadata(
    status: ApplicationStatus = ApplicationStatus.ACTIVE,
) -> MagicMock:
    """Create a mock LicenseMetadata."""
    metadata = MagicMock()
    metadata.status = status
    return metadata


def _ee_side_effect(
    is_gated: bool = False,
    metadata: Any = None,
    read_only: bool = False,
) -> Callable[[str, str, Any], Callable[..., Any]]:
    """Build fetch_ee_implementation_or_noop side_effect for gating tests: the
    implementation each looked-up function name resolves to."""
    impls: dict[str, Callable[..., Any]] = {
        "is_tenant_gated": lambda *_a, **_kw: is_gated,
        "get_cached_license_metadata": lambda *_a, **_kw: metadata,
        "is_tenant_read_only": lambda *_a, **_kw: read_only,
    }
    return lambda _module, name, _default: impls[name]


def _make_message_info(email: str = "user@test.com") -> MagicMock:
    """Create a mock SlackMessageInfo for handle_message tests."""
    info = MagicMock()
    info.is_thread_follow_up = False
    info.channel_to_respond = "C123"
    info.thread_messages = [MagicMock(message="test?")]
    info.sender_id = "U123"
    info.bypass_filters = False
    info.is_slash_command = False
    info.is_bot_dm = False
    info.email = email
    info.msg_to_respond = "1234.5678"
    return info


def _make_channel_config() -> MagicMock:
    """Create a mock SlackChannelConfig."""
    config = MagicMock()
    config.persona = None
    config.channel_config = {}
    return config


def _call_handle_message(
    email: str = "user@test.com",
    client: MagicMock | None = None,
    slack_channel_config: MagicMock | None = None,
) -> bool:
    from onyx.onyxbot.slack.handlers.handle_message import handle_message

    return handle_message(
        message_info=_make_message_info(email),
        slack_channel_config=slack_channel_config or _make_channel_config(),
        client=client or MagicMock(),
        feedback_reminder_id=None,
    )


@pytest.fixture
def db_session() -> Generator[MagicMock, None, None]:
    with patch(f"{_HANDLE_MSG}.get_session_with_current_tenant") as mock:
        session = MagicMock()
        mock.return_value.__enter__ = MagicMock(return_value=session)
        mock.return_value.__exit__ = MagicMock(return_value=False)
        yield session


class TestCheckTenantGated:
    """Tests for _check_tenant_gated function."""

    @pytest.fixture(autouse=True)
    def _patch_tenant_id(self) -> Any:
        with patch(f"{_LISTENER}.get_current_tenant_id", return_value="public"):
            yield

    @pytest.fixture(autouse=True)
    def _patch_bot_enabled(self) -> Any:
        with patch(f"{_LISTENER}._slack_bot_enabled", return_value=True) as mock:
            yield mock

    def _call(
        self,
        _mock_fetch_ee: MagicMock,
        event: dict | None = None,
    ) -> tuple[bool, MagicMock]:
        """Call _check_tenant_gated with a fresh client + request."""
        from onyx.onyxbot.slack.listener import _check_tenant_gated

        client = MagicMock()
        client.web_client = MagicMock()
        req = _make_socket_request(event=event)
        result = _check_tenant_gated(client, req)
        return result, client

    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_active_license_not_gated(self, mock_fetch_ee: MagicMock) -> None:
        metadata = _make_license_metadata()
        mock_fetch_ee.side_effect = _ee_side_effect(metadata=metadata)

        result, _ = self._call(mock_fetch_ee)
        assert result is False

    @patch(f"{_LISTENER}.respond_in_thread_or_channel")
    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_multi_tenant_gated_blocks_and_responds(
        self, mock_fetch_ee: MagicMock, mock_respond: MagicMock
    ) -> None:
        mock_fetch_ee.side_effect = _ee_side_effect(is_gated=True)

        result, _ = self._call(mock_fetch_ee)

        assert result is True
        mock_respond.assert_called_once()
        assert "subscription has expired" in mock_respond.call_args[1]["text"]

    @patch(f"{_LISTENER}.respond_in_thread_or_channel")
    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_read_only_playground_blocks_with_its_own_notice(
        self, mock_fetch_ee: MagicMock, mock_respond: MagicMock
    ) -> None:
        mock_fetch_ee.side_effect = _ee_side_effect(read_only=True)

        with patch(f"{_LISTENER}.IS_PLAYGROUND", True):
            result, _ = self._call(
                mock_fetch_ee, event={"type": "app_mention", "channel": "C1", "ts": "1"}
            )

        assert result is True
        mock_respond.assert_called_once()
        assert "playground trial has ended" in mock_respond.call_args[1]["text"]

    @pytest.mark.parametrize(
        "event,notified",
        [
            ({"type": "app_mention", "channel": "C123", "ts": "1"}, True),
            (
                {"type": "message", "channel": "D123", "channel_type": "im", "ts": "1"},
                True,
            ),
            (
                {
                    "type": "message",
                    "channel": "C123",
                    "channel_type": "channel",
                    "ts": "1",
                },
                False,
            ),
        ],
        ids=["mention", "direct message", "channel chatter"],
    )
    @patch(f"{_LISTENER}.respond_in_thread_or_channel")
    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_read_only_notice_only_for_messages_to_the_bot(
        self,
        mock_fetch_ee: MagicMock,
        mock_respond: MagicMock,
        event: dict,
        notified: bool,
    ) -> None:
        mock_fetch_ee.side_effect = _ee_side_effect(read_only=True)

        with patch(f"{_LISTENER}.IS_PLAYGROUND", True):
            result, _ = self._call(mock_fetch_ee, event=event)

        assert result is True
        assert mock_respond.called is notified

    @patch(f"{_LISTENER}.respond_in_thread_or_channel")
    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_a_disabled_bot_stays_silent_in_the_read_only_week(
        self,
        mock_fetch_ee: MagicMock,
        mock_respond: MagicMock,
        _patch_bot_enabled: MagicMock,
    ) -> None:
        mock_fetch_ee.side_effect = _ee_side_effect(read_only=True)
        _patch_bot_enabled.return_value = False

        with patch(f"{_LISTENER}.IS_PLAYGROUND", True):
            result, _ = self._call(
                mock_fetch_ee, event={"type": "app_mention", "channel": "C1", "ts": "1"}
            )

        assert result is True
        mock_respond.assert_not_called()

    @patch(f"{_LISTENER}.respond_in_thread_or_channel")
    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_read_only_notice_answers_a_slash_command(
        self, mock_fetch_ee: MagicMock, mock_respond: MagicMock
    ) -> None:
        from onyx.onyxbot.slack.listener import _check_tenant_gated

        mock_fetch_ee.side_effect = _ee_side_effect(read_only=True)
        client = MagicMock()
        request = _make_socket_request(req_type="slash_commands")
        request.payload["user_id"] = "U42"
        with patch(f"{_LISTENER}.IS_PLAYGROUND", True):
            blocked = _check_tenant_gated(client, request)

        assert blocked is True
        # Only the user who ran the command sees the reply.
        assert mock_respond.call_args.kwargs["receiver_ids"] == ["U42"]

    @patch(f"{_LISTENER}.respond_in_thread_or_channel")
    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_gated_access_status_blocks(
        self, mock_fetch_ee: MagicMock, mock_respond: MagicMock
    ) -> None:
        metadata = _make_license_metadata(status=ApplicationStatus.GATED_ACCESS)
        mock_fetch_ee.side_effect = _ee_side_effect(metadata=metadata)

        result, _ = self._call(mock_fetch_ee)

        assert result is True
        mock_respond.assert_called_once()

    @pytest.mark.parametrize(
        "event",
        [
            {"type": "message", "channel": "C123", "bot_id": "B456", "ts": "1"},
            {
                "type": "message",
                "channel": "C123",
                "bot_profile": {"id": "B456"},
                "ts": "1",
            },
            {"type": "message", "channel": "C123", "subtype": "bot_message", "ts": "1"},
        ],
        ids=["bot_id", "bot_profile", "subtype_bot_message"],
    )
    @patch(f"{_LISTENER}.respond_in_thread_or_channel")
    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_bot_message_no_response_sent(
        self, mock_fetch_ee: MagicMock, mock_respond: MagicMock, event: dict
    ) -> None:
        """Bot messages are blocked but no response is sent (prevents loop)."""
        mock_fetch_ee.side_effect = _ee_side_effect(is_gated=True)

        result, _ = self._call(mock_fetch_ee, event=event)

        assert result is True
        mock_respond.assert_not_called()

    @patch(f"{_LISTENER}.respond_in_thread_or_channel")
    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_app_mention_no_response_sent(
        self, mock_fetch_ee: MagicMock, mock_respond: MagicMock
    ) -> None:
        """app_mention events are blocked silently (dedup with message event)."""
        mock_fetch_ee.side_effect = _ee_side_effect(is_gated=True)

        result, _ = self._call(
            mock_fetch_ee,
            event={"type": "app_mention", "channel": "C123", "ts": "1"},
        )

        assert result is True
        mock_respond.assert_not_called()

    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_no_license_metadata_not_gated(self, mock_fetch_ee: MagicMock) -> None:
        """No license metadata (CE mode) means not gated."""
        mock_fetch_ee.side_effect = _ee_side_effect(metadata=None)

        result, _ = self._call(mock_fetch_ee)
        assert result is False

    @patch(f"{_LISTENER}.respond_in_thread_or_channel")
    @patch(f"{_LISTENER}.fetch_ee_implementation_or_noop")
    def test_response_uses_thread_ts(
        self, mock_fetch_ee: MagicMock, mock_respond: MagicMock
    ) -> None:
        mock_fetch_ee.side_effect = _ee_side_effect(is_gated=True)

        self._call(
            mock_fetch_ee,
            event={
                "type": "message",
                "channel": "C123",
                "thread_ts": "1111.0000",
                "ts": "2222.0000",
            },
        )

        assert mock_respond.call_args[1]["thread_ts"] == "1111.0000"


class TestExtractChannelFromRequest:
    """Tests for _extract_channel_from_request function."""

    @pytest.mark.parametrize(
        "req_type, payload, expected",
        [
            ("events_api", {"event": {"channel": "C123"}}, "C123"),
            ("slash_commands", {"channel_id": "C456"}, "C456"),
            ("interactive", {"container": {"channel_id": "C789"}}, "C789"),
            ("unknown", {}, None),
        ],
    )
    def test_channel_extraction(
        self, req_type: str, payload: dict, expected: str | None
    ) -> None:
        from onyx.onyxbot.slack.listener import _extract_channel_from_request

        req = MagicMock()
        req.type = req_type
        req.payload = payload
        assert _extract_channel_from_request(req) == expected


class TestHandleMessageSeatCheck:
    """Tests for seat limit enforcement in handle_message."""

    @pytest.fixture(autouse=True)
    def _common_patches(self) -> Any:
        """Patch side-effect-only dependencies that every test needs.

        The invite/domain gate is a no-op here; it has its own test class.
        """
        with (
            patch(f"{_HANDLE_MSG}.send_msg_ack_to_user"),
            patch(f"{_HANDLE_MSG}.verify_email_is_invited"),
            patch(f"{_HANDLE_MSG}.verify_email_domain"),
            patch(f"{_HANDLE_MSG}.get_security_settings"),
        ):
            yield

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.respond_in_thread_or_channel")
    @patch(f"{_HANDLE_MSG}.fetch_ee_implementation_or_noop")
    @patch(f"{_HANDLE_MSG}.get_user_by_email", return_value=None)
    def test_new_user_blocked_when_seats_exceeded(
        self,
        _mock_get_user: MagicMock,
        mock_fetch_ee: MagicMock,
        mock_respond: MagicMock,
    ) -> None:
        seat_result = MagicMock(available=False, error_message="Seat limit exceeded")
        mock_fetch_ee.return_value = lambda **_kw: seat_result

        result = _call_handle_message()

        assert result is False
        assert "seat limit" in mock_respond.call_args[1]["text"]
        assert "Onyx administrator" in mock_respond.call_args[1]["text"]

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    @patch(f"{_HANDLE_MSG}.handle_standard_answers", return_value=False)
    @patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists")
    @patch(f"{_HANDLE_MSG}.fetch_ee_implementation_or_noop")
    @patch(f"{_HANDLE_MSG}.get_user_by_email")
    def test_existing_user_bypasses_seat_check(
        self,
        mock_get_user: MagicMock,
        mock_fetch_ee: MagicMock,
        _mock_add_user: MagicMock,
        _mock_standard: MagicMock,
        _mock_regular: MagicMock,
    ) -> None:
        mock_get_user.return_value = MagicMock()  # User exists

        _call_handle_message()

        mock_fetch_ee.assert_not_called()

    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    @patch(f"{_HANDLE_MSG}.handle_standard_answers", return_value=False)
    @patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists")
    @patch(f"{_HANDLE_MSG}.fetch_ee_implementation_or_noop")
    @patch(f"{_HANDLE_MSG}.get_user_by_email", return_value=None)
    def test_new_user_allowed_when_seats_available(
        self,
        _mock_get_user: MagicMock,
        mock_fetch_ee: MagicMock,
        mock_add_user: MagicMock,
        _mock_standard: MagicMock,
        _mock_regular: MagicMock,
        db_session: MagicMock,
    ) -> None:
        mock_fetch_ee.return_value = lambda **_kw: MagicMock(available=True)

        _call_handle_message(email="new@test.com")

        mock_add_user.assert_called_once()
        args, kwargs = mock_add_user.call_args
        assert args == (db_session, "new@test.com")
        assert "enforce_seat_check" in kwargs
        assert callable(kwargs["enforce_seat_check"])

    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    @patch(f"{_HANDLE_MSG}.handle_standard_answers", return_value=False)
    @patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists")
    @patch(f"{_HANDLE_MSG}.fetch_ee_implementation_or_noop")
    @patch(f"{_HANDLE_MSG}.get_user_by_email", return_value=None)
    def test_noop_seat_check_allows_new_user(
        self,
        _mock_get_user: MagicMock,
        mock_fetch_ee: MagicMock,
        mock_add_user: MagicMock,
        _mock_standard: MagicMock,
        _mock_regular: MagicMock,
        db_session: MagicMock,
    ) -> None:
        """CE mode: noop returns None, user is allowed."""
        mock_fetch_ee.return_value = lambda **_kw: None

        _call_handle_message(email="new@test.com")

        mock_add_user.assert_called_once()
        args, kwargs = mock_add_user.call_args
        assert args == (db_session, "new@test.com")
        assert "enforce_seat_check" in kwargs
        assert callable(kwargs["enforce_seat_check"])


# ---------------------------------------------------------------------------
# handle_message invite-only gate
# ---------------------------------------------------------------------------


class TestHandleMessageInviteGate:
    """Invite-only (Restrict Open Sign-Up) and email-domain policies gate
    Slack auto-provisioning."""

    @pytest.fixture(autouse=True)
    def _common_patches(self) -> Any:
        with (
            patch(f"{_HANDLE_MSG}.send_msg_ack_to_user"),
            patch(f"{_HANDLE_MSG}.get_security_settings"),
        ):
            yield

    @pytest.mark.usefixtures("db_session")
    @pytest.mark.parametrize(
        "account_type",
        [None, AccountType.EXT_PERM_USER],
        ids=["new_user", "ext_perm_promotion"],
    )
    @patch(f"{_HANDLE_MSG}.respond_in_thread_or_channel")
    @patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists")
    @patch(
        f"{_HANDLE_MSG}.verify_email_is_invited",
        side_effect=OnyxError(OnyxErrorCode.UNAUTHORIZED, "invite-only"),
    )
    @patch(f"{_HANDLE_MSG}.get_user_by_email")
    def test_uninvited_provisioning_blocked(
        self,
        mock_get_user: MagicMock,
        _mock_verify: MagicMock,
        mock_add_user: MagicMock,
        mock_respond: MagicMock,
        account_type: AccountType | None,
    ) -> None:
        if account_type is None:
            mock_get_user.return_value = None
        else:
            user = MagicMock()
            user.account_type = account_type
            mock_get_user.return_value = user

        result = _call_handle_message()

        assert result is False
        mock_add_user.assert_not_called()
        mock_respond.assert_called_once()
        assert "invite" in mock_respond.call_args[1]["text"].lower()
        assert mock_respond.call_args[1]["receiver_ids"] == ["U123"]

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.respond_in_thread_or_channel")
    @patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists")
    @patch(
        f"{_HANDLE_MSG}.verify_email_domain",
        side_effect=OnyxError(OnyxErrorCode.INVALID_INPUT, "Email domain is not valid"),
    )
    @patch(f"{_HANDLE_MSG}.verify_email_is_invited")
    @patch(f"{_HANDLE_MSG}.get_user_by_email", return_value=None)
    def test_disallowed_domain_provisioning_blocked(
        self,
        _mock_get_user: MagicMock,
        _mock_verify: MagicMock,
        _mock_domain: MagicMock,
        mock_add_user: MagicMock,
        mock_respond: MagicMock,
    ) -> None:
        result = _call_handle_message()

        assert result is False
        mock_add_user.assert_not_called()
        mock_respond.assert_called_once()
        assert "not allowed" in mock_respond.call_args[1]["text"]
        assert mock_respond.call_args[1]["receiver_ids"] == ["U123"]

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    @patch(f"{_HANDLE_MSG}.handle_standard_answers", return_value=False)
    @patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists")
    @patch(f"{_HANDLE_MSG}.fetch_ee_implementation_or_noop")
    @patch(f"{_HANDLE_MSG}.verify_email_domain")
    @patch(f"{_HANDLE_MSG}.verify_email_is_invited")
    @patch(f"{_HANDLE_MSG}.get_user_by_email", return_value=None)
    def test_invited_new_user_provisioned(
        self,
        _mock_get_user: MagicMock,
        mock_verify: MagicMock,
        mock_domain: MagicMock,
        mock_fetch_ee: MagicMock,
        mock_add_user: MagicMock,
        _mock_standard: MagicMock,
        _mock_regular: MagicMock,
    ) -> None:
        mock_fetch_ee.return_value = lambda **_kw: None

        _call_handle_message(email="new@test.com")

        mock_verify.assert_called_once_with("new@test.com")
        mock_domain.assert_called_once()
        mock_add_user.assert_called_once()

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    @patch(f"{_HANDLE_MSG}.handle_standard_answers", return_value=False)
    @patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists")
    @patch(f"{_HANDLE_MSG}.verify_email_is_invited")
    @patch(f"{_HANDLE_MSG}.get_user_by_email")
    def test_existing_member_skips_invite_check(
        self,
        mock_get_user: MagicMock,
        mock_verify: MagicMock,
        _mock_add_user: MagicMock,
        _mock_standard: MagicMock,
        _mock_regular: MagicMock,
    ) -> None:
        user = MagicMock()
        user.is_active = True
        user.account_type = AccountType.BOT
        mock_get_user.return_value = user

        _call_handle_message()

        mock_verify.assert_not_called()


class TestCheckSeatAvailability:
    """Tests for check_seat_availability function."""

    def _check(self, used: int, total: int) -> Any:
        from ee.onyx.db.license import check_seat_availability

        metadata = MagicMock(seats=total)
        with (
            patch("ee.onyx.db.license.get_used_seats", return_value=used),
            patch("ee.onyx.db.license.get_license_metadata", return_value=metadata),
        ):
            return check_seat_availability(MagicMock())

    def test_seats_available(self) -> None:
        result = self._check(used=5, total=10)
        assert result.available is True

    def test_seats_exceeded(self) -> None:
        result = self._check(used=10, total=10)
        assert result.available is False
        assert "Seat limit" in result.error_message

    def test_at_capacity_allows_fill(self) -> None:
        """Filling to exactly 100% is allowed (uses > not >=)."""
        result = self._check(used=9, total=10)
        assert result.available is True

    def test_no_license_allows_unlimited(self) -> None:
        from ee.onyx.db.license import check_seat_availability

        with patch("ee.onyx.db.license.get_license_metadata", return_value=None):
            result = check_seat_availability(MagicMock())
            assert result.available is True


class TestGetUsedSeats:
    """Tests for get_used_seats — anonymous user exclusion."""

    @patch("ee.onyx.db.license.MULTI_TENANT", False)
    @patch("onyx.db.engine.sql_engine.get_session_with_current_tenant")
    def test_excludes_anonymous_user(self, mock_get_session: MagicMock) -> None:
        from ee.onyx.db.license import get_used_seats

        mock_session = MagicMock()
        mock_get_session.return_value.__enter__ = MagicMock(return_value=mock_session)
        mock_get_session.return_value.__exit__ = MagicMock(return_value=False)
        mock_session.execute.return_value.scalar.return_value = 3

        assert get_used_seats() == 3
        mock_session.execute.assert_called_once()


class TestHandleMessageInvocationAllowlist:
    """The `respond_member_group_list` field gates bot invocation: non-allowlisted
    senders are dropped before answer processing or a Slack-user account row is
    created (no license seat consumed).
    """

    @pytest.fixture(autouse=True)
    def _common_patches(self) -> Any:
        with (
            patch(f"{_HANDLE_MSG}.send_msg_ack_to_user"),
            patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False),
            patch(f"{_HANDLE_MSG}.handle_standard_answers", return_value=False),
            patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists"),
            patch(f"{_HANDLE_MSG}.get_user_by_email") as mock_get_user,
            patch(f"{_HANDLE_MSG}.fetch_ee_implementation_or_noop") as mock_fetch_ee,
        ):
            mock_get_user.return_value = MagicMock()
            mock_fetch_ee.return_value = lambda **_kw: MagicMock(available=True)
            yield

    def _make_config(
        self, allowlist: list[str] | None = None, **extra: Any
    ) -> MagicMock:
        config = MagicMock()
        config.persona = None
        channel_config: dict[str, Any] = {**extra}
        if allowlist is not None:
            channel_config["respond_member_group_list"] = allowlist
        config.channel_config = channel_config
        return config

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    def test_empty_allowlist_processes_normally(self, mock_answer: MagicMock) -> None:
        _call_handle_message(slack_channel_config=self._make_config(allowlist=None))
        mock_answer.assert_called_once()

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.fetch_user_ids_from_groups", return_value=([], []))
    @patch(f"{_HANDLE_MSG}.fetch_slack_user_ids_from_emails")
    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    def test_sender_in_allowlist_by_email_processes(
        self,
        mock_answer: MagicMock,
        mock_fetch_emails: MagicMock,
        _mock_fetch_groups: MagicMock,
    ) -> None:
        mock_fetch_emails.return_value = (["U123"], [])

        _call_handle_message(
            slack_channel_config=self._make_config(allowlist=["allowed@test.com"])
        )

        mock_answer.assert_called_once()

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.fetch_user_ids_from_groups")
    @patch(f"{_HANDLE_MSG}.fetch_slack_user_ids_from_emails")
    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    def test_sender_in_allowlist_by_group_processes(
        self,
        mock_answer: MagicMock,
        mock_fetch_emails: MagicMock,
        mock_fetch_groups: MagicMock,
    ) -> None:
        mock_fetch_emails.return_value = ([], ["sales-team"])
        mock_fetch_groups.return_value = (["U123"], [])

        _call_handle_message(
            slack_channel_config=self._make_config(allowlist=["sales-team"])
        )

        mock_answer.assert_called_once()

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists")
    @patch(f"{_HANDLE_MSG}.fetch_user_ids_from_groups", return_value=([], []))
    @patch(f"{_HANDLE_MSG}.fetch_slack_user_ids_from_emails")
    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    def test_sender_not_in_allowlist_is_dropped(
        self,
        mock_answer: MagicMock,
        mock_fetch_emails: MagicMock,
        _mock_fetch_groups: MagicMock,
        mock_add_user: MagicMock,
    ) -> None:
        mock_fetch_emails.return_value = (["U999"], [])

        result = _call_handle_message(
            slack_channel_config=self._make_config(allowlist=["allowed@test.com"])
        )

        assert result is False
        mock_answer.assert_not_called()
        mock_add_user.assert_not_called()

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists")
    @patch(f"{_HANDLE_MSG}.fetch_user_ids_from_groups", return_value=([], []))
    @patch(f"{_HANDLE_MSG}.fetch_slack_user_ids_from_emails")
    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    def test_unresolved_allowlist_entries_deny_invocation(
        self,
        mock_answer: MagicMock,
        mock_fetch_emails: MagicMock,
        _mock_fetch_groups: MagicMock,
        mock_add_user: MagicMock,
    ) -> None:
        # Email never resolves to any Slack user; allowlist non-empty -> deny
        mock_fetch_emails.return_value = ([], ["unknown@test.com"])

        result = _call_handle_message(
            slack_channel_config=self._make_config(allowlist=["unknown@test.com"])
        )

        assert result is False
        mock_answer.assert_not_called()
        mock_add_user.assert_not_called()

    @pytest.mark.usefixtures("db_session")
    @patch(f"{_HANDLE_MSG}.add_slack_user_if_not_exists")
    @patch(f"{_HANDLE_MSG}.fetch_user_ids_from_groups", return_value=([], []))
    @patch(f"{_HANDLE_MSG}.fetch_slack_user_ids_from_emails")
    @patch(f"{_HANDLE_MSG}.handle_regular_answer", return_value=False)
    def test_missing_sender_id_with_allowlist_is_dropped(
        self,
        mock_answer: MagicMock,
        mock_fetch_emails: MagicMock,
        _mock_fetch_groups: MagicMock,
        mock_add_user: MagicMock,
    ) -> None:
        mock_fetch_emails.return_value = (["U123"], [])

        info = _make_message_info()
        info.sender_id = None
        from onyx.onyxbot.slack.handlers.handle_message import handle_message

        result = handle_message(
            message_info=info,
            slack_channel_config=self._make_config(allowlist=["allowed@test.com"]),
            client=MagicMock(),
            feedback_reminder_id=None,
        )

        assert result is False
        mock_answer.assert_not_called()
        mock_add_user.assert_not_called()
