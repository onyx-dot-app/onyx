"""Tests for proxy endpoints for self-hosted data planes."""

import inspect
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from ee.onyx.server.license.models import LicensePayload, PlanType
from ee.onyx.server.tenants.proxy import (
    _extract_license_from_header,
    forward_to_control_plane,
    get_license_payload,
    get_license_payload_allow_expired,
    get_optional_license_payload,
    proxy_license_fetch,
    verify_license_auth,
)
from onyx.error_handling.exceptions import OnyxError


def make_license_payload(
    tenant_id: str = "tenant_123",
    expired: bool = False,
) -> LicensePayload:
    """Helper to create a test LicensePayload."""
    now = datetime.now(timezone.utc)
    if expired:
        expires_at = now - timedelta(days=1)
    else:
        expires_at = now + timedelta(days=30)

    return LicensePayload(
        version="1.0",
        tenant_id=tenant_id,
        organization_name="Test Org",
        issued_at=now - timedelta(days=1),
        expires_at=expires_at,
        seats=10,
        plan_type=PlanType.MONTHLY,
    )


class TestExtractLicenseFromHeader:
    """Tests for _extract_license_from_header helper function."""

    def test_valid_bearer_token(self) -> None:
        """Test extraction of valid Bearer token."""
        result = _extract_license_from_header("Bearer license_data_here", required=True)
        assert result == "license_data_here"

    def test_bearer_with_spaces_in_token(self) -> None:
        """Test that token with spaces is handled correctly (splits on first space only)."""
        result = _extract_license_from_header("Bearer token with spaces", required=True)
        assert result == "token with spaces"

    def test_missing_header_required(self) -> None:
        """Test that missing header raises 401 when required."""
        with pytest.raises(OnyxError) as exc_info:
            _extract_license_from_header(None, required=True)
        assert exc_info.value.status_code == 401

    def test_missing_header_optional(self) -> None:
        """Test that missing header returns None when not required."""
        result = _extract_license_from_header(None, required=False)
        assert result is None

    def test_non_bearer_required(self) -> None:
        """Test that non-Bearer auth raises 401 when required."""
        with pytest.raises(OnyxError) as exc_info:
            _extract_license_from_header("Basic sometoken", required=True)
        assert exc_info.value.status_code == 401

    def test_non_bearer_optional(self) -> None:
        """Test that non-Bearer auth returns None when not required."""
        result = _extract_license_from_header("Basic sometoken", required=False)
        assert result is None

    def test_empty_string_required(self) -> None:
        """Test that empty string raises 401 when required."""
        with pytest.raises(OnyxError) as exc_info:
            _extract_license_from_header("", required=True)
        assert exc_info.value.status_code == 401


class TestVerifyLicenseAuth:
    """Tests for verify_license_auth function."""

    def test_valid_license(self) -> None:
        """Test that a valid license passes verification."""
        payload = make_license_payload()

        with patch(
            "ee.onyx.server.tenants.proxy.verify_license_signature"
        ) as mock_verify:
            mock_verify.return_value = payload

            result = verify_license_auth("valid_license_data", allow_expired=False)

            assert result == payload
            mock_verify.assert_called_once_with("valid_license_data")

    def test_invalid_signature(self) -> None:
        """Test that invalid signature raises 401."""
        with patch(
            "ee.onyx.server.tenants.proxy.verify_license_signature"
        ) as mock_verify:
            mock_verify.side_effect = ValueError("Invalid signature")

            with pytest.raises(OnyxError) as exc_info:
                verify_license_auth("bad_license", allow_expired=False)

            assert exc_info.value.status_code == 401
            assert "Invalid license" in str(exc_info.value.detail)

    def test_expired_license_rejected(self) -> None:
        """Test that expired license raises 401 when not allowed."""
        payload = make_license_payload(expired=True)

        with (
            patch(
                "ee.onyx.server.tenants.proxy.verify_license_signature"
            ) as mock_verify,
            patch("ee.onyx.server.tenants.proxy.is_license_valid") as mock_valid,
        ):
            mock_verify.return_value = payload
            mock_valid.return_value = False

            with pytest.raises(OnyxError) as exc_info:
                verify_license_auth("expired_license", allow_expired=False)

            assert exc_info.value.status_code == 401
            assert "expired" in str(exc_info.value.detail).lower()

    def test_expired_license_allowed(self) -> None:
        """Test that expired license is allowed when allow_expired=True."""
        payload = make_license_payload(expired=True)

        with (
            patch(
                "ee.onyx.server.tenants.proxy.verify_license_signature"
            ) as mock_verify,
            patch("ee.onyx.server.tenants.proxy.is_license_valid") as mock_valid,
        ):
            mock_verify.return_value = payload
            mock_valid.return_value = False

            result = verify_license_auth("expired_license", allow_expired=True)

            assert result == payload


class TestGetLicensePayload:
    """Tests for get_license_payload dependency."""

    @pytest.mark.asyncio
    async def test_valid_license(self) -> None:
        """Test that valid license returns payload."""
        payload = make_license_payload()

        with (
            patch(
                "ee.onyx.server.tenants.proxy.verify_license_signature"
            ) as mock_verify,
            patch("ee.onyx.server.tenants.proxy.is_license_valid") as mock_valid,
        ):
            mock_verify.return_value = payload
            mock_valid.return_value = True

            result = await get_license_payload("Bearer valid_license_data")

            assert result == payload

    @pytest.mark.asyncio
    async def test_missing_auth_header(self) -> None:
        """Test that missing Authorization header raises 401."""
        with pytest.raises(OnyxError) as exc_info:
            await get_license_payload(None)

        assert exc_info.value.status_code == 401
        assert "Missing or invalid authorization header" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_invalid_auth_format(self) -> None:
        """Test that non-Bearer auth raises 401."""
        with pytest.raises(OnyxError) as exc_info:
            await get_license_payload("Basic sometoken")

        assert exc_info.value.status_code == 401


class TestGetLicensePayloadAllowExpired:
    """Tests for get_license_payload_allow_expired dependency."""

    @pytest.mark.asyncio
    async def test_expired_license_allowed(self) -> None:
        """Test that expired license is accepted."""
        payload = make_license_payload(expired=True)

        with patch(
            "ee.onyx.server.tenants.proxy.verify_license_signature"
        ) as mock_verify:
            mock_verify.return_value = payload

            result = await get_license_payload_allow_expired("Bearer expired_license")

            assert result == payload

    @pytest.mark.asyncio
    async def test_missing_auth_header(self) -> None:
        """Test that missing Authorization header raises 401."""
        with pytest.raises(OnyxError) as exc_info:
            await get_license_payload_allow_expired(None)

        assert exc_info.value.status_code == 401


class TestGetOptionalLicensePayload:
    """Tests for get_optional_license_payload dependency."""

    @pytest.mark.asyncio
    async def test_no_auth_returns_none(self) -> None:
        """Test that missing auth returns None (for new customers)."""
        result = await get_optional_license_payload(None)
        assert result is None

    @pytest.mark.asyncio
    async def test_non_bearer_returns_none(self) -> None:
        """Test that non-Bearer auth returns None."""
        result = await get_optional_license_payload("Basic sometoken")
        assert result is None

    @pytest.mark.asyncio
    async def test_valid_license_returns_payload(self) -> None:
        """Test that valid license returns payload."""
        payload = make_license_payload()

        with patch(
            "ee.onyx.server.tenants.proxy.verify_license_signature"
        ) as mock_verify:
            mock_verify.return_value = payload

            result = await get_optional_license_payload("Bearer valid_license")

            assert result == payload


class TestForwardToControlPlane:
    """Tests for forward_to_control_plane function."""

    @pytest.mark.asyncio
    async def test_successful_get_request(self) -> None:
        """Test successful GET request forwarding."""
        mock_response = MagicMock()
        mock_response.json.return_value = {"data": "test"}
        mock_response.raise_for_status = MagicMock()

        with (
            patch(
                "ee.onyx.server.tenants.proxy.generate_data_plane_token"
            ) as mock_token,
            patch("ee.onyx.server.tenants.proxy.httpx.AsyncClient") as mock_client,
            patch(
                "ee.onyx.server.tenants.proxy.CONTROL_PLANE_API_BASE_URL",
                "https://control.example.com",
            ),
        ):
            mock_token.return_value = "cp_token"
            mock_client.return_value.__aenter__.return_value.get = AsyncMock(
                return_value=mock_response
            )

            result = await forward_to_control_plane(
                "GET", "/test-endpoint", params={"key": "value"}
            )

            assert result == {"data": "test"}

    @pytest.mark.asyncio
    async def test_successful_post_request(self) -> None:
        """Test successful POST request forwarding."""
        mock_response = MagicMock()
        mock_response.json.return_value = {"url": "https://checkout.stripe.com"}
        mock_response.raise_for_status = MagicMock()

        with (
            patch(
                "ee.onyx.server.tenants.proxy.generate_data_plane_token"
            ) as mock_token,
            patch("ee.onyx.server.tenants.proxy.httpx.AsyncClient") as mock_client,
            patch(
                "ee.onyx.server.tenants.proxy.CONTROL_PLANE_API_BASE_URL",
                "https://control.example.com",
            ),
        ):
            mock_token.return_value = "cp_token"
            mock_client.return_value.__aenter__.return_value.post = AsyncMock(
                return_value=mock_response
            )

            result = await forward_to_control_plane(
                "POST", "/create-checkout-session", body={"tenant_id": "t1"}
            )

            assert result == {"url": "https://checkout.stripe.com"}

    @pytest.mark.asyncio
    async def test_http_error_with_detail(self) -> None:
        """Test HTTP error handling with detail from response."""
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_response.json.return_value = {"detail": "Tenant not found"}
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Not Found",
            request=MagicMock(),
            response=mock_response,
        )

        with (
            patch(
                "ee.onyx.server.tenants.proxy.generate_data_plane_token"
            ) as mock_token,
            patch("ee.onyx.server.tenants.proxy.httpx.AsyncClient") as mock_client,
            patch(
                "ee.onyx.server.tenants.proxy.CONTROL_PLANE_API_BASE_URL",
                "https://control.example.com",
            ),
        ):
            mock_token.return_value = "cp_token"
            mock_client.return_value.__aenter__.return_value.get = AsyncMock(
                return_value=mock_response
            )

            with pytest.raises(OnyxError) as exc_info:
                await forward_to_control_plane("GET", "/billing-information")

            assert exc_info.value.status_code == 404
            assert "Tenant not found" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_connection_error(self) -> None:
        """Test connection error handling."""
        with (
            patch(
                "ee.onyx.server.tenants.proxy.generate_data_plane_token"
            ) as mock_token,
            patch("ee.onyx.server.tenants.proxy.httpx.AsyncClient") as mock_client,
            patch(
                "ee.onyx.server.tenants.proxy.CONTROL_PLANE_API_BASE_URL",
                "https://control.example.com",
            ),
        ):
            mock_token.return_value = "cp_token"
            mock_client.return_value.__aenter__.return_value.get = AsyncMock(
                side_effect=httpx.RequestError("Connection refused")
            )

            with pytest.raises(OnyxError) as exc_info:
                await forward_to_control_plane("GET", "/test")

            assert exc_info.value.status_code == 502
            assert "Failed to connect to control plane" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_follows_redirects(self) -> None:
        """Test that AsyncClient is created with follow_redirects=True.

        The control plane may sit behind a reverse proxy that returns
        308 (HTTP→HTTPS). httpx does not follow redirects by default,
        so we must explicitly opt in.
        """
        mock_response = MagicMock()
        mock_response.json.return_value = {"ok": True}
        mock_response.raise_for_status = MagicMock()

        with (
            patch(
                "ee.onyx.server.tenants.proxy.generate_data_plane_token"
            ) as mock_token,
            patch("ee.onyx.server.tenants.proxy.httpx.AsyncClient") as mock_client,
            patch(
                "ee.onyx.server.tenants.proxy.CONTROL_PLANE_API_BASE_URL",
                "http://control.example.com",
            ),
        ):
            mock_token.return_value = "cp_token"
            mock_client.return_value.__aenter__.return_value.get = AsyncMock(
                return_value=mock_response
            )

            await forward_to_control_plane("GET", "/test")

            mock_client.assert_called_once_with(timeout=30.0, follow_redirects=True)

    @pytest.mark.asyncio
    async def test_unsupported_method(self) -> None:
        """Test that unsupported HTTP methods raise ValueError."""
        with (
            patch(
                "ee.onyx.server.tenants.proxy.generate_data_plane_token"
            ) as mock_token,
            patch("ee.onyx.server.tenants.proxy.httpx.AsyncClient"),
            patch(
                "ee.onyx.server.tenants.proxy.CONTROL_PLANE_API_BASE_URL",
                "https://control.example.com",
            ),
        ):
            mock_token.return_value = "cp_token"

            with pytest.raises(ValueError, match="Unsupported HTTP method"):
                await forward_to_control_plane("DELETE", "/test")


class TestProxyCheckoutSessionWithSeats:
    """Tests for proxy checkout session with seats parameter."""

    @pytest.mark.asyncio
    async def test_includes_seats_in_body_when_provided(self) -> None:
        """Should include seats in request body when provided."""
        from ee.onyx.server.tenants.proxy import (
            CreateCheckoutSessionRequest,
            proxy_create_checkout_session,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {"url": "https://checkout.stripe.com/session"}
        mock_response.raise_for_status = MagicMock()

        license_payload = make_license_payload()

        with (
            patch(
                "ee.onyx.server.tenants.proxy.generate_data_plane_token"
            ) as mock_token,
            patch("ee.onyx.server.tenants.proxy.httpx.AsyncClient") as mock_client,
            patch(
                "ee.onyx.server.tenants.proxy.CONTROL_PLANE_API_BASE_URL",
                "https://control.example.com",
            ),
        ):
            mock_token.return_value = "cp_token"
            mock_post = AsyncMock(return_value=mock_response)
            mock_client.return_value.__aenter__.return_value.post = mock_post

            request = CreateCheckoutSessionRequest(
                billing_period="monthly",
                seats=25,
                email="test@example.com",
            )
            await proxy_create_checkout_session(
                request_body=request,
                license_payload=license_payload,
            )

            call_kwargs = mock_post.call_args[1]
            body = call_kwargs["json"]
            assert body["seats"] == 25
            assert body["billing_period"] == "monthly"
            assert body["email"] == "test@example.com"
            assert body["tenant_id"] == "tenant_123"

    @pytest.mark.asyncio
    async def test_excludes_seats_when_not_provided(self) -> None:
        """Should not include seats in request body when not provided."""
        from ee.onyx.server.tenants.proxy import (
            CreateCheckoutSessionRequest,
            proxy_create_checkout_session,
        )

        mock_response = MagicMock()
        mock_response.json.return_value = {"url": "https://checkout.stripe.com/session"}
        mock_response.raise_for_status = MagicMock()

        license_payload = make_license_payload()

        with (
            patch(
                "ee.onyx.server.tenants.proxy.generate_data_plane_token"
            ) as mock_token,
            patch("ee.onyx.server.tenants.proxy.httpx.AsyncClient") as mock_client,
            patch(
                "ee.onyx.server.tenants.proxy.CONTROL_PLANE_API_BASE_URL",
                "https://control.example.com",
            ),
        ):
            mock_token.return_value = "cp_token"
            mock_post = AsyncMock(return_value=mock_response)
            mock_client.return_value.__aenter__.return_value.post = mock_post

            request = CreateCheckoutSessionRequest(billing_period="annual")
            await proxy_create_checkout_session(
                request_body=request,
                license_payload=license_payload,
            )

            call_kwargs = mock_post.call_args[1]
            body = call_kwargs["json"]
            assert "seats" not in body
            assert body["billing_period"] == "annual"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "license_payload",
        [None, make_license_payload(tenant_id=""), make_license_payload(tenant_id=" ")],
    )
    async def test_refuses_a_request_that_names_no_tenant(
        self, license_payload: LicensePayload | None
    ) -> None:
        from ee.onyx.server.billing.models import SELF_SERVE_CLOSED_DETAIL
        from ee.onyx.server.tenants.proxy import (
            CreateCheckoutSessionRequest,
            proxy_create_checkout_session,
        )

        with (
            patch(
                "ee.onyx.server.tenants.proxy.forward_to_control_plane"
            ) as mock_forward,
            pytest.raises(OnyxError) as exc_info,
        ):
            await proxy_create_checkout_session(
                request_body=CreateCheckoutSessionRequest(seats=10),
                license_payload=license_payload,
            )

        assert exc_info.value.status_code == 403
        assert exc_info.value.detail == SELF_SERVE_CLOSED_DETAIL
        mock_forward.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_expired_license_still_reaches_the_control_plane(self) -> None:
        """Renewal is for a lapsed license. The control plane decides on it."""
        from ee.onyx.server.tenants.proxy import (
            CreateCheckoutSessionRequest,
            proxy_create_checkout_session,
        )

        expired = make_license_payload(expired=True)
        with patch(
            "ee.onyx.server.tenants.proxy.forward_to_control_plane",
            new=AsyncMock(return_value={"url": "https://checkout.stripe.com/s"}),
        ) as mock_forward:
            result = await proxy_create_checkout_session(
                request_body=CreateCheckoutSessionRequest(), license_payload=expired
            )

        assert result.url == "https://checkout.stripe.com/s"
        assert mock_forward.call_args.kwargs["body"]["tenant_id"] == "tenant_123"


class TestProxyClaimLicense:
    @pytest.mark.asyncio
    async def test_a_claim_drops_the_billing_snapshot(self) -> None:
        from ee.onyx.server.tenants.proxy import (
            BILLING_INFO_CACHE_KEY,
            ClaimLicenseRequest,
            proxy_claim_license,
        )

        with (
            patch(
                "ee.onyx.server.tenants.proxy.forward_to_control_plane",
                new=AsyncMock(
                    return_value={"tenant_id": "tenant_123", "license": "signed"}
                ),
            ),
            patch("ee.onyx.server.tenants.proxy.get_cache_backend") as mock_cache,
        ):
            await proxy_claim_license(ClaimLicenseRequest(session_id="cs_1"))

        mock_cache.assert_called_once_with(tenant_id="tenant_123")
        mock_cache.return_value.delete.assert_called_once_with(BILLING_INFO_CACHE_KEY)

    @pytest.mark.asyncio
    async def test_a_stalled_cache_does_not_hold_the_claimed_license(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import threading

        from ee.onyx.server.tenants import proxy

        release = threading.Event()
        monkeypatch.setattr(proxy, "_SNAPSHOT_DROP_TIMEOUT_SEC", 0.05)
        monkeypatch.setattr(
            proxy, "_drop_billing_snapshot", lambda _tenant_id: release.wait(5)
        )
        monkeypatch.setattr(
            proxy,
            "forward_to_control_plane",
            AsyncMock(return_value={"tenant_id": "tenant_123", "license": "signed"}),
        )

        try:
            result = await proxy.proxy_claim_license(
                proxy.ClaimLicenseRequest(session_id="cs_1")
            )
        finally:
            release.set()

        assert result.license == "signed"

    @pytest.mark.asyncio
    async def test_an_incomplete_claim_never_logs_the_license(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        from ee.onyx.server.tenants.proxy import (
            ClaimLicenseRequest,
            proxy_claim_license,
        )

        with (
            patch(
                "ee.onyx.server.tenants.proxy.forward_to_control_plane",
                new=AsyncMock(return_value={"license": "signed-license-blob"}),
            ),
            patch("ee.onyx.server.tenants.proxy.get_cache_backend") as mock_cache,
            caplog.at_level("ERROR"),
            pytest.raises(OnyxError),
        ):
            await proxy_claim_license(ClaimLicenseRequest(session_id="cs_1"))

        assert "signed-license-blob" not in caplog.text
        mock_cache.return_value.delete.assert_not_called()


class TestProxyLicenseFetch:
    """Tests for proxy_license_fetch."""

    def test_route_authenticates_with_expired_licenses_allowed(self) -> None:
        # Direct handler calls bypass Depends, so guard the wiring itself:
        # renewal delivery breaks if this route requires an unexpired license.
        dep = (
            inspect.signature(proxy_license_fetch).parameters["license_payload"].default
        )
        assert dep.dependency is get_license_payload_allow_expired

    @pytest.mark.asyncio
    async def test_rejects_mismatched_tenant_id(self) -> None:
        payload = make_license_payload(tenant_id="tenant_a")

        with pytest.raises(OnyxError) as exc_info:
            await proxy_license_fetch(
                tenant_id="tenant_b",
                license_payload=payload,
            )

        assert exc_info.value.status_code == 403
        assert "different tenant" in str(exc_info.value.detail).lower()

    @pytest.mark.asyncio
    async def test_accepts_expired_license_for_same_tenant(self) -> None:
        payload = make_license_payload(tenant_id="tenant_123", expired=True)

        with patch(
            "ee.onyx.server.tenants.proxy.forward_to_control_plane",
            new=AsyncMock(return_value={"license": "signed-license"}),
        ) as mock_forward:
            result = await proxy_license_fetch(
                tenant_id="tenant_123",
                license_payload=payload,
            )

        assert result.license == "signed-license"
        assert result.tenant_id == "tenant_123"
        mock_forward.assert_awaited_once_with("GET", "/license/tenant_123")
