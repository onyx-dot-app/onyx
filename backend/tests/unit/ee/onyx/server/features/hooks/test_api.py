"""Unit tests for ee.onyx.server.features.hooks.api helpers.

Covers:
- _check_ssrf_safety: scheme enforcement and private-IP blocklist, driven by
  the admin SSRF Protection level (allow_private_network opens RFC1918 hosts
  while loopback/metadata stay blocked; https_only holds at every level)
- _validate_endpoint: httpx exception → HookValidateStatus mapping
  ConnectTimeout     → timeout         (any timeout directs user to increase timeout_seconds)
  ConnectError       → cannot_connect  (DNS / TLS failure)
  ReadTimeout et al. → timeout         (TCP connected, server slow)
  Any other exc      → cannot_connect
- _raise_for_validation_failure: HookValidateStatus → OnyxError mapping
"""

from unittest.mock import MagicMock, patch

import httpx
import pytest

from ee.onyx.server.features.hooks import api as hooks_api
from ee.onyx.server.features.hooks.api import (
    _check_ssrf_safety,
    _raise_for_validation_failure,
    _validate_endpoint,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.hooks.models import HookValidateResponse, HookValidateStatus
from onyx.server.security.models import SecuritySettings, SSRFProtectionLevel
from onyx.server.security.store import _build_env_defaults

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_URL = "https://example.com/hook"
_API_KEY = "secret"
_TIMEOUT = 5.0


def _mock_response(status_code: int) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    return response


def _settings_with(level: SSRFProtectionLevel) -> SecuritySettings:
    return _build_env_defaults().model_copy(update={"ssrf_protection_level": level})


def _set_level(monkeypatch: pytest.MonkeyPatch, level: SSRFProtectionLevel) -> None:
    """Pin the effective SSRF level for _check_ssrf_safety, bypassing the
    tenant-aware store (no DB in unit tests)."""
    settings = _settings_with(level)
    monkeypatch.setattr(hooks_api, "get_security_settings", lambda: settings)


@pytest.fixture(autouse=True)
def _default_ssrf_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default every test to the shipped default level unless it overrides."""
    _set_level(monkeypatch, SSRFProtectionLevel.VALIDATE_ALL)


# ---------------------------------------------------------------------------
# _check_ssrf_safety
# ---------------------------------------------------------------------------


class TestCheckSsrfSafety:
    def _call(self, url: str) -> None:
        _check_ssrf_safety(url)

    # --- scheme checks ---

    def test_https_is_allowed(self) -> None:
        with patch("onyx.utils.url.socket.getaddrinfo") as mock_dns:
            mock_dns.return_value = [(None, None, None, None, ("93.184.216.34", 0))]
            self._call("https://example.com/hook")  # must not raise

    @pytest.mark.parametrize(
        "url", ["http://example.com/hook", "ftp://example.com/hook"]
    )
    def test_non_https_scheme_rejected(self, url: str) -> None:
        with pytest.raises(OnyxError) as exc_info:
            self._call(url)
        assert exc_info.value.error_code == OnyxErrorCode.BAD_GATEWAY
        assert "https" in (exc_info.value.detail or "").lower()

    # --- private IP blocklist ---

    @pytest.mark.parametrize(
        "ip",
        [
            pytest.param("127.0.0.1", id="loopback"),
            pytest.param("10.0.0.1", id="RFC1918-A"),
            pytest.param("172.16.0.1", id="RFC1918-B"),
            pytest.param("192.168.1.1", id="RFC1918-C"),
            pytest.param("169.254.169.254", id="link-local-IMDS"),
            pytest.param("100.64.0.1", id="shared-address-space"),
            pytest.param("::1", id="IPv6-loopback"),
            pytest.param("fc00::1", id="IPv6-ULA"),
            pytest.param("fe80::1", id="IPv6-link-local"),
        ],
    )
    def test_private_ip_is_blocked(self, ip: str) -> None:
        with (
            patch("onyx.utils.url.socket.getaddrinfo") as mock_dns,
            pytest.raises(OnyxError) as exc_info,
        ):
            mock_dns.return_value = [(None, None, None, None, (ip, 0))]
            self._call("https://internal.example.com/hook")
        assert exc_info.value.error_code == OnyxErrorCode.BAD_GATEWAY
        assert ip in (exc_info.value.detail or "")

    def test_public_ip_is_allowed(self) -> None:
        with patch("onyx.utils.url.socket.getaddrinfo") as mock_dns:
            mock_dns.return_value = [(None, None, None, None, ("93.184.216.34", 0))]
            self._call("https://example.com/hook")  # must not raise

    def test_dns_resolution_failure_raises(self) -> None:
        import socket

        with (
            patch(
                "onyx.utils.url.socket.getaddrinfo",
                side_effect=socket.gaierror("name not found"),
            ),
            pytest.raises(OnyxError) as exc_info,
        ):
            self._call("https://no-such-host.example.com/hook")
        assert exc_info.value.error_code == OnyxErrorCode.BAD_GATEWAY

    # --- SSRF protection level ---

    def test_allow_private_network_allows_private_ip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _set_level(monkeypatch, SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK)
        self._call("https://10.0.0.5/hook")  # must not raise

    def test_allow_private_network_allows_private_hostname(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _set_level(monkeypatch, SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK)
        with patch("onyx.utils.url.socket.getaddrinfo") as mock_dns:
            mock_dns.return_value = [(None, None, None, None, ("10.0.0.5", 0))]
            self._call("https://hook-svc.internal.cluster.local/hook")  # must not raise

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param("https://127.0.0.1/hook", id="loopback"),
            pytest.param("https://169.254.169.254/hook", id="link-local-IMDS"),
            pytest.param("https://localhost/hook", id="blocked-hostname"),
        ],
    )
    def test_allow_private_network_keeps_loopback_and_metadata_blocked(
        self, url: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _set_level(monkeypatch, SSRFProtectionLevel.ALLOW_PRIVATE_NETWORK)
        with pytest.raises(OnyxError) as exc_info:
            self._call(url)
        assert exc_info.value.error_code == OnyxErrorCode.BAD_GATEWAY

    def test_disabled_allows_loopback_but_not_metadata(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
        self._call("https://127.0.0.1/hook")  # must not raise
        with pytest.raises(OnyxError):
            self._call("https://169.254.169.254/hook")

    def test_https_required_even_when_disabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _set_level(monkeypatch, SSRFProtectionLevel.DISABLED)
        with pytest.raises(OnyxError) as exc_info:
            self._call("http://10.0.0.5/hook")
        assert "https" in (exc_info.value.detail or "").lower()


# ---------------------------------------------------------------------------
# _validate_endpoint
# ---------------------------------------------------------------------------


class TestValidateEndpoint:
    def _call(self, *, api_key: str | None = _API_KEY) -> HookValidateResponse:
        # Bypass SSRF check — tested separately in TestCheckSsrfSafety.
        with patch("ee.onyx.server.features.hooks.api._check_ssrf_safety"):
            return _validate_endpoint(
                endpoint_url=_URL,
                api_key=api_key,
                timeout_seconds=_TIMEOUT,
            )

    @patch("ee.onyx.server.features.hooks.api.SSRFGuardClient")
    def test_2xx_returns_passed(self, mock_client_cls: MagicMock) -> None:
        mock_client_cls.return_value.__enter__.return_value.post.return_value = (
            _mock_response(200)
        )
        assert self._call().status == HookValidateStatus.passed

    @patch("ee.onyx.server.features.hooks.api.SSRFGuardClient")
    def test_5xx_returns_passed(self, mock_client_cls: MagicMock) -> None:
        mock_client_cls.return_value.__enter__.return_value.post.return_value = (
            _mock_response(500)
        )
        assert self._call().status == HookValidateStatus.passed

    @patch("ee.onyx.server.features.hooks.api.SSRFGuardClient")
    @pytest.mark.parametrize("status_code", [401, 403])
    def test_401_403_returns_auth_failed(
        self, mock_client_cls: MagicMock, status_code: int
    ) -> None:
        mock_client_cls.return_value.__enter__.return_value.post.return_value = (
            _mock_response(status_code)
        )
        result = self._call()
        assert result.status == HookValidateStatus.auth_failed
        assert str(status_code) in (result.error_message or "")

    @patch("ee.onyx.server.features.hooks.api.SSRFGuardClient")
    def test_4xx_non_auth_returns_passed(self, mock_client_cls: MagicMock) -> None:
        mock_client_cls.return_value.__enter__.return_value.post.return_value = (
            _mock_response(422)
        )
        assert self._call().status == HookValidateStatus.passed

    @patch("ee.onyx.server.features.hooks.api.SSRFGuardClient")
    def test_connect_timeout_returns_timeout(self, mock_client_cls: MagicMock) -> None:
        mock_client_cls.return_value.__enter__.return_value.post.side_effect = (
            httpx.ConnectTimeout("timed out")
        )
        assert self._call().status == HookValidateStatus.timeout

    @patch("ee.onyx.server.features.hooks.api.SSRFGuardClient")
    @pytest.mark.parametrize(
        "exc",
        [
            httpx.ReadTimeout("read timeout"),
            httpx.WriteTimeout("write timeout"),
            httpx.PoolTimeout("pool timeout"),
        ],
    )
    def test_read_write_pool_timeout_returns_timeout(
        self, mock_client_cls: MagicMock, exc: httpx.TimeoutException
    ) -> None:
        mock_client_cls.return_value.__enter__.return_value.post.side_effect = exc
        assert self._call().status == HookValidateStatus.timeout

    @patch("ee.onyx.server.features.hooks.api.SSRFGuardClient")
    def test_connect_error_returns_cannot_connect(
        self, mock_client_cls: MagicMock
    ) -> None:
        # Covers DNS failures, TLS errors, and other connection-level errors.
        mock_client_cls.return_value.__enter__.return_value.post.side_effect = (
            httpx.ConnectError("name resolution failed")
        )
        assert self._call().status == HookValidateStatus.cannot_connect

    @patch("ee.onyx.server.features.hooks.api.SSRFGuardClient")
    def test_arbitrary_exception_returns_cannot_connect(
        self, mock_client_cls: MagicMock
    ) -> None:
        mock_client_cls.return_value.__enter__.return_value.post.side_effect = (
            ConnectionRefusedError("refused")
        )
        assert self._call().status == HookValidateStatus.cannot_connect

    @patch("ee.onyx.server.features.hooks.api.SSRFGuardClient")
    def test_api_key_sent_as_bearer(self, mock_client_cls: MagicMock) -> None:
        mock_post = mock_client_cls.return_value.__enter__.return_value.post
        mock_post.return_value = _mock_response(200)
        self._call(api_key="mykey")
        _, kwargs = mock_post.call_args
        assert kwargs["headers"]["Authorization"] == "Bearer mykey"

    @patch("ee.onyx.server.features.hooks.api.SSRFGuardClient")
    def test_no_api_key_omits_auth_header(self, mock_client_cls: MagicMock) -> None:
        mock_post = mock_client_cls.return_value.__enter__.return_value.post
        mock_post.return_value = _mock_response(200)
        self._call(api_key=None)
        _, kwargs = mock_post.call_args
        assert "Authorization" not in kwargs["headers"]


# ---------------------------------------------------------------------------
# _raise_for_validation_failure
# ---------------------------------------------------------------------------


class TestRaiseForValidationFailure:
    @pytest.mark.parametrize(
        "status, expected_code",
        [
            (HookValidateStatus.auth_failed, OnyxErrorCode.CREDENTIAL_INVALID),
            (HookValidateStatus.timeout, OnyxErrorCode.GATEWAY_TIMEOUT),
            (HookValidateStatus.cannot_connect, OnyxErrorCode.BAD_GATEWAY),
        ],
    )
    def test_raises_correct_error_code(
        self, status: HookValidateStatus, expected_code: OnyxErrorCode
    ) -> None:
        validation = HookValidateResponse(status=status, error_message="some error")
        with pytest.raises(OnyxError) as exc_info:
            _raise_for_validation_failure(validation)
        assert exc_info.value.error_code == expected_code

    def test_auth_failed_passes_error_message_directly(self) -> None:
        validation = HookValidateResponse(
            status=HookValidateStatus.auth_failed, error_message="bad credentials"
        )
        with pytest.raises(OnyxError) as exc_info:
            _raise_for_validation_failure(validation)
        assert exc_info.value.detail == "bad credentials"

    @pytest.mark.parametrize(
        "status", [HookValidateStatus.timeout, HookValidateStatus.cannot_connect]
    )
    def test_timeout_and_cannot_connect_wrap_error_message(
        self, status: HookValidateStatus
    ) -> None:
        validation = HookValidateResponse(status=status, error_message="raw error")
        with pytest.raises(OnyxError) as exc_info:
            _raise_for_validation_failure(validation)
        assert exc_info.value.detail == "Endpoint validation failed: raw error"


# ---------------------------------------------------------------------------
# HookValidateStatus enum string values (API contract)
# ---------------------------------------------------------------------------


class TestHookValidateStatusValues:
    @pytest.mark.parametrize(
        "status, expected",
        [
            (HookValidateStatus.passed, "passed"),
            (HookValidateStatus.auth_failed, "auth_failed"),
            (HookValidateStatus.timeout, "timeout"),
            (HookValidateStatus.cannot_connect, "cannot_connect"),
        ],
    )
    def test_string_values(self, status: HookValidateStatus, expected: str) -> None:
        assert status == expected
