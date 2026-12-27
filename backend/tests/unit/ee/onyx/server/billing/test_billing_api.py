"""Tests for the unified billing API endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ee.onyx.server.billing.models import (
    BillingInformationResponse,
    CreateCheckoutSessionResponse,
    CreateCustomerPortalSessionResponse,
    SeatUpdateResponse,
    SubscriptionStatusResponse,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError


class TestCreateCheckoutSession:
    """Tests for create_checkout_session endpoint."""

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.create_checkout_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_creates_checkout_session_cloud(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
    ) -> None:
        """Should create checkout session for cloud deployment."""
        from ee.onyx.server.billing.api import create_checkout_session
        from ee.onyx.server.billing.models import CreateCheckoutSessionRequest

        mock_get_license.return_value = None
        mock_get_tenant.return_value = "tenant_123"
        mock_service.return_value = CreateCheckoutSessionResponse(
            stripe_checkout_url="https://checkout.stripe.com/session"
        )

        request = CreateCheckoutSessionRequest(billing_period="monthly")
        result = await create_checkout_session(
            request=request, _=MagicMock(), db_session=MagicMock()
        )

        assert result.stripe_checkout_url == "https://checkout.stripe.com/session"
        mock_service.assert_called_once()

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.create_checkout_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    @patch("ee.onyx.server.billing.api.verify_license_signature")
    async def test_creates_checkout_session_self_hosted(
        self,
        mock_verify: MagicMock,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
    ) -> None:
        """Should create checkout session for self-hosted with license."""
        from ee.onyx.server.billing.api import create_checkout_session
        from ee.onyx.server.billing.models import CreateCheckoutSessionRequest

        mock_verify.return_value.tenant_id = "tenant_123"
        mock_get_license.return_value = "license_data_blob"
        mock_get_tenant.return_value = None
        mock_service.return_value = CreateCheckoutSessionResponse(
            stripe_checkout_url="https://checkout.stripe.com/session"
        )

        request = CreateCheckoutSessionRequest(
            billing_period="annual", email="test@example.com"
        )
        result = await create_checkout_session(
            request=request, _=MagicMock(), db_session=MagicMock()
        )

        assert result.stripe_checkout_url == "https://checkout.stripe.com/session"
        call_kwargs = mock_service.call_args[1]
        assert call_kwargs["billing_period"] == "annual"
        assert call_kwargs["email"] == "test@example.com"
        assert call_kwargs["license_data"] == "license_data_blob"

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.create_checkout_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    @pytest.mark.parametrize(
        "license_data,verified_tenant",
        [(None, None), ("", None), ("unsigned", ValueError("bad")), ("signed", " ")],
        ids=["no_license", "empty_blob", "bad_signature", "blank_tenant"],
    )
    async def test_refuses_self_hosted_with_no_license_that_names_a_tenant(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
        license_data: str | None,
        verified_tenant: str | Exception | None,
    ) -> None:
        from ee.onyx.server.billing.api import create_checkout_session
        from ee.onyx.server.billing.models import SELF_SERVE_CLOSED_DETAIL

        mock_get_license.return_value = license_data
        mock_get_tenant.return_value = None
        verify = MagicMock()
        if isinstance(verified_tenant, Exception):
            verify.side_effect = verified_tenant
        else:
            verify.return_value.tenant_id = verified_tenant

        with (
            patch("ee.onyx.server.billing.api.verify_license_signature", verify),
            pytest.raises(OnyxError) as exc_info,
        ):
            await create_checkout_session(
                request=None, _=MagicMock(), db_session=MagicMock()
            )

        assert exc_info.value.status_code == 403
        assert exc_info.value.detail == SELF_SERVE_CLOSED_DETAIL
        mock_service.assert_not_called()

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.create_checkout_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_raises_on_service_error(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
    ) -> None:
        """Should propagate OnyxError when service fails."""
        from ee.onyx.server.billing.api import create_checkout_session

        mock_get_license.return_value = None
        mock_get_tenant.return_value = "tenant_123"
        mock_service.side_effect = OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "Stripe error",
            status_code_override=502,
        )

        with pytest.raises(OnyxError) as exc_info:
            await create_checkout_session(
                request=None, _=MagicMock(), db_session=MagicMock()
            )

        assert exc_info.value.status_code == 502
        assert exc_info.value.error_code is OnyxErrorCode.BAD_GATEWAY
        assert exc_info.value.detail == "Stripe error"


class TestCreateCustomerPortalSession:
    """Tests for create_customer_portal_session endpoint."""

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", False)
    @patch("ee.onyx.server.billing.api.create_portal_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_requires_license_for_self_hosted(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,  # noqa: ARG002
    ) -> None:
        """Should reject self-hosted without license."""
        from ee.onyx.server.billing.api import create_customer_portal_session

        mock_get_license.return_value = None
        mock_get_tenant.return_value = None

        with pytest.raises(OnyxError) as exc_info:
            await create_customer_portal_session(
                request=None, _=MagicMock(), db_session=MagicMock()
            )

        assert exc_info.value.status_code == 400
        assert exc_info.value.error_code is OnyxErrorCode.VALIDATION_ERROR
        assert exc_info.value.detail == "No license found"

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.create_portal_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_creates_portal_session(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
    ) -> None:
        """Should create portal session with valid license."""
        from ee.onyx.server.billing.api import create_customer_portal_session

        mock_get_license.return_value = "license_blob"
        mock_get_tenant.return_value = None
        mock_service.return_value = CreateCustomerPortalSessionResponse(
            stripe_customer_portal_url="https://billing.stripe.com/portal"
        )

        result = await create_customer_portal_session(
            request=None, _=MagicMock(), db_session=MagicMock()
        )

        assert result.stripe_customer_portal_url == "https://billing.stripe.com/portal"


class TestGetBillingInformation:
    """Tests for get_billing_information endpoint."""

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", False)
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_returns_not_subscribed_without_license(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
    ) -> None:
        """Should return subscribed=False for self-hosted without license."""
        from ee.onyx.server.billing.api import get_billing_information

        mock_get_license.return_value = None
        mock_get_tenant.return_value = None

        result = await get_billing_information(_=MagicMock(), db_session=MagicMock())

        assert isinstance(result, SubscriptionStatusResponse)
        assert result.subscribed is False

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.get_billing_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_returns_billing_info(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
    ) -> None:
        """Should return billing information with valid license."""
        from ee.onyx.server.billing.api import get_billing_information

        mock_get_license.return_value = "license_blob"
        mock_get_tenant.return_value = None
        mock_service.return_value = BillingInformationResponse(
            tenant_id="tenant_123",
            status="active",
            seats=10,
        )

        result = await get_billing_information(_=MagicMock(), db_session=MagicMock())

        assert isinstance(result, BillingInformationResponse)
        assert result.tenant_id == "tenant_123"
        assert result.status == "active"
        assert result.seats == 10


class TestUpdateSeats:
    """Tests for update_seats endpoint."""

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", False)
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_requires_license_for_self_hosted(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
    ) -> None:
        """Should reject self-hosted without license."""
        from ee.onyx.server.billing.api import update_seats
        from ee.onyx.server.billing.models import SeatUpdateRequest

        mock_get_license.return_value = None
        mock_get_tenant.return_value = None

        request = SeatUpdateRequest(new_seat_count=10)

        with pytest.raises(OnyxError) as exc_info:
            await update_seats(request=request, _=MagicMock(), db_session=MagicMock())

        assert exc_info.value.status_code == 400
        assert exc_info.value.error_code is OnyxErrorCode.VALIDATION_ERROR
        assert exc_info.value.detail == "No license found"

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.get_used_seats")
    @patch("ee.onyx.server.billing.api.update_seat_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_updates_seats_successfully(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
        mock_get_used_seats: MagicMock,
    ) -> None:
        """Should update seats with valid license."""
        from ee.onyx.server.billing.api import update_seats
        from ee.onyx.server.billing.models import SeatUpdateRequest

        mock_get_license.return_value = "license_blob"
        mock_get_tenant.return_value = None
        mock_get_used_seats.return_value = 5
        mock_service.return_value = SeatUpdateResponse(
            success=True,
            current_seats=15,
            used_seats=5,
            message="Seats updated to 15",
        )

        request = SeatUpdateRequest(new_seat_count=15)
        result = await update_seats(
            request=request, _=MagicMock(), db_session=MagicMock()
        )

        assert result.success is True
        assert result.current_seats == 15
        assert result.used_seats == 5
        mock_service.assert_called_once_with(
            new_seat_count=15,
            license_data="license_blob",
            tenant_id=None,
        )

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.clear_claim_cooldown")
    @patch("ee.onyx.server.billing.api.get_used_seats")
    @patch("ee.onyx.server.billing.api.update_seat_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_releases_the_claim_cooldown(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
        mock_get_used_seats: MagicMock,
        mock_clear_cooldown: MagicMock,
    ) -> None:
        """The reissued license arrives via a follow-up claim, so a cooldown
        left by a sync moments earlier would strand the instance on the old
        seat count after Stripe had already been charged for the new one."""
        from ee.onyx.server.billing.api import update_seats
        from ee.onyx.server.billing.models import SeatUpdateRequest

        mock_get_license.return_value = "license_blob"
        mock_get_tenant.return_value = None
        mock_get_used_seats.return_value = 5
        mock_service.return_value = SeatUpdateResponse(
            success=True, current_seats=15, used_seats=5, message="Seats updated to 15"
        )

        await update_seats(
            request=SeatUpdateRequest(new_seat_count=15),
            _=MagicMock(),
            db_session=MagicMock(),
        )

        mock_clear_cooldown.assert_called_once()

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.get_used_seats")
    @patch("ee.onyx.server.billing.api.update_seat_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_handles_billing_service_error(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
        mock_get_used_seats: MagicMock,
    ) -> None:
        """Should propagate OnyxError from service layer."""
        from ee.onyx.server.billing.api import update_seats
        from ee.onyx.server.billing.models import SeatUpdateRequest

        mock_get_license.return_value = "license_blob"
        mock_get_tenant.return_value = None
        mock_get_used_seats.return_value = 0
        mock_service.side_effect = OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "Cannot reduce below 10 seats",
            status_code_override=400,
        )

        request = SeatUpdateRequest(new_seat_count=5)

        with pytest.raises(OnyxError) as exc_info:
            await update_seats(request=request, _=MagicMock(), db_session=MagicMock())

        assert exc_info.value.status_code == 400
        assert exc_info.value.error_code is OnyxErrorCode.BAD_GATEWAY
        assert exc_info.value.detail == "Cannot reduce below 10 seats"


class TestCircuitBreaker:
    """Tests for the billing circuit breaker functionality."""

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", False)
    @patch("ee.onyx.server.billing.api._is_billing_circuit_open")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_returns_503_when_circuit_open(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_circuit_open: MagicMock,
    ) -> None:
        """Should return 503 when circuit breaker is open."""
        from ee.onyx.server.billing.api import get_billing_information

        mock_get_license.return_value = "license_blob"
        mock_get_tenant.return_value = None
        mock_circuit_open.return_value = True

        with pytest.raises(OnyxError) as exc_info:
            await get_billing_information(_=MagicMock(), db_session=MagicMock())

        assert exc_info.value.status_code == 503
        assert exc_info.value.error_code is OnyxErrorCode.SERVICE_UNAVAILABLE
        assert "Connect to Stripe" in exc_info.value.detail

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", False)
    @patch("ee.onyx.server.billing.api._open_billing_circuit")
    @patch("ee.onyx.server.billing.api._is_billing_circuit_open")
    @patch("ee.onyx.server.billing.api.get_billing_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_opens_circuit_on_502_error(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
        mock_circuit_open_check: MagicMock,
        mock_open_circuit: MagicMock,
    ) -> None:
        """Should open circuit breaker on 502 error."""
        from ee.onyx.server.billing.api import get_billing_information

        mock_get_license.return_value = "license_blob"
        mock_get_tenant.return_value = None
        mock_circuit_open_check.return_value = False
        mock_service.side_effect = OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "Connection failed",
            status_code_override=502,
        )

        with pytest.raises(OnyxError) as exc_info:
            await get_billing_information(_=MagicMock(), db_session=MagicMock())

        assert exc_info.value.status_code == 502
        mock_open_circuit.assert_called_once()

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", False)
    @patch("ee.onyx.server.billing.api._open_billing_circuit")
    @patch("ee.onyx.server.billing.api._is_billing_circuit_open")
    @patch("ee.onyx.server.billing.api.get_billing_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_opens_circuit_on_503_error(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
        mock_circuit_open_check: MagicMock,
        mock_open_circuit: MagicMock,
    ) -> None:
        """Should open circuit breaker on 503 error."""
        from ee.onyx.server.billing.api import get_billing_information

        mock_get_license.return_value = "license_blob"
        mock_get_tenant.return_value = None
        mock_circuit_open_check.return_value = False
        mock_service.side_effect = OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "Service unavailable",
            status_code_override=503,
        )

        with pytest.raises(OnyxError) as exc_info:
            await get_billing_information(_=MagicMock(), db_session=MagicMock())

        assert exc_info.value.status_code == 503
        mock_open_circuit.assert_called_once()

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", False)
    @patch("ee.onyx.server.billing.api._open_billing_circuit")
    @patch("ee.onyx.server.billing.api._is_billing_circuit_open")
    @patch("ee.onyx.server.billing.api.get_billing_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_opens_circuit_on_504_error(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
        mock_circuit_open_check: MagicMock,
        mock_open_circuit: MagicMock,
    ) -> None:
        """Should open circuit breaker on 504 error."""
        from ee.onyx.server.billing.api import get_billing_information

        mock_get_license.return_value = "license_blob"
        mock_get_tenant.return_value = None
        mock_circuit_open_check.return_value = False
        mock_service.side_effect = OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "Gateway timeout",
            status_code_override=504,
        )

        with pytest.raises(OnyxError) as exc_info:
            await get_billing_information(_=MagicMock(), db_session=MagicMock())

        assert exc_info.value.status_code == 504
        mock_open_circuit.assert_called_once()

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", False)
    @patch("ee.onyx.server.billing.api._open_billing_circuit")
    @patch("ee.onyx.server.billing.api._is_billing_circuit_open")
    @patch("ee.onyx.server.billing.api.get_billing_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_does_not_open_circuit_on_400_error(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
        mock_circuit_open_check: MagicMock,
        mock_open_circuit: MagicMock,
    ) -> None:
        """Should NOT open circuit breaker on 400 error (client error)."""
        from ee.onyx.server.billing.api import get_billing_information

        mock_get_license.return_value = "license_blob"
        mock_get_tenant.return_value = None
        mock_circuit_open_check.return_value = False
        mock_service.side_effect = OnyxError(
            OnyxErrorCode.BAD_GATEWAY,
            "Bad request",
            status_code_override=400,
        )

        with pytest.raises(OnyxError) as exc_info:
            await get_billing_information(_=MagicMock(), db_session=MagicMock())

        assert exc_info.value.status_code == 400
        mock_open_circuit.assert_not_called()


class TestResetConnection:
    """Tests for reset_stripe_connection endpoint."""

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", False)
    @patch("ee.onyx.server.billing.api._close_billing_circuit")
    async def test_closes_circuit_for_self_hosted(
        self,
        mock_close_circuit: MagicMock,
    ) -> None:
        """Should close circuit breaker for self-hosted deployment."""
        from ee.onyx.server.billing.api import reset_stripe_connection

        result = await reset_stripe_connection(_=MagicMock())

        assert result.success is True
        assert "re-enabled" in result.message.lower()
        mock_close_circuit.assert_called_once()

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", True)
    @patch("ee.onyx.server.billing.api._close_billing_circuit")
    async def test_noop_for_cloud(
        self,
        mock_close_circuit: MagicMock,
    ) -> None:
        """Should be no-op for cloud deployment."""
        from ee.onyx.server.billing.api import reset_stripe_connection

        result = await reset_stripe_connection(_=MagicMock())

        assert result.success is True
        assert "not applicable" in result.message.lower()
        mock_close_circuit.assert_not_called()


class TestCheckoutSessionWithSeats:
    """Tests for checkout session with seats parameter."""

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.get_used_seats")
    @patch("ee.onyx.server.billing.api.create_checkout_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_passes_seats_parameter(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
        mock_get_used_seats: MagicMock,
    ) -> None:
        """Should pass seats parameter to service."""
        from ee.onyx.server.billing.api import create_checkout_session
        from ee.onyx.server.billing.models import CreateCheckoutSessionRequest

        mock_get_license.return_value = None
        mock_get_tenant.return_value = "tenant_123"
        mock_get_used_seats.return_value = 5
        mock_service.return_value = CreateCheckoutSessionResponse(
            stripe_checkout_url="https://checkout.stripe.com/session"
        )

        request = CreateCheckoutSessionRequest(billing_period="monthly", seats=25)
        await create_checkout_session(
            request=request, _=MagicMock(), db_session=MagicMock()
        )

        call_kwargs = mock_service.call_args[1]
        assert call_kwargs["seats"] == 25

    @pytest.mark.asyncio
    @patch("ee.onyx.server.billing.api.create_checkout_service")
    @patch("ee.onyx.server.billing.api._get_tenant_id")
    @patch("ee.onyx.server.billing.api._get_license_data")
    async def test_seats_none_when_not_provided(
        self,
        mock_get_license: MagicMock,
        mock_get_tenant: MagicMock,
        mock_service: AsyncMock,
    ) -> None:
        """Should pass None for seats when not provided."""
        from ee.onyx.server.billing.api import create_checkout_session
        from ee.onyx.server.billing.models import CreateCheckoutSessionRequest

        mock_get_license.return_value = None
        mock_get_tenant.return_value = "tenant_123"
        mock_service.return_value = CreateCheckoutSessionResponse(
            stripe_checkout_url="https://checkout.stripe.com/session"
        )

        request = CreateCheckoutSessionRequest(billing_period="annual")
        await create_checkout_session(
            request=request, _=MagicMock(), db_session=MagicMock()
        )

        call_kwargs = mock_service.call_args[1]
        assert call_kwargs["seats"] is None


class TestGetLicenseData:
    @patch("ee.onyx.server.billing.api.MULTI_TENANT", False)
    @patch("ee.onyx.server.billing.api.get_license")
    def test_releases_the_connection_before_the_handler_uses_the_cache(
        self, mock_get_license: MagicMock
    ) -> None:
        """With the PostgreSQL cache, a held session would make each cache call
        wait for a second pooled connection."""
        from ee.onyx.server.billing.api import _get_license_data

        mock_get_license.return_value.license_data = "license-blob"
        db_session = MagicMock()

        assert _get_license_data(db_session) == "license-blob"
        db_session.close.assert_called_once()
