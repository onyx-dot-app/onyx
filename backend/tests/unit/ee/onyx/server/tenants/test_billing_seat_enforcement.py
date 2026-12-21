"""Unit tests for cloud (multi-tenant) auto-bill seat enforcement.

Covers ``attempt_seat_billing_increase`` (Stripe error mapping +
idempotency), ``enforce_cloud_seat_limit`` (trial bypass + decline
surfacing as ``OnyxError(SEAT_LIMIT_EXCEEDED)``), the invite billing and
the seats that a removed invitation gives back.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import stripe

from ee.onyx.server.tenants.billing import (
    SeatBillingDeclineReason,
    _seat_billing_idempotency_key,
    attempt_seat_billing_increase,
    bill_invited_seats,
    enforce_cloud_seat_limit,
    release_seats,
    sync_trial_seat_quantity,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

_BILLING = "ee.onyx.server.tenants.billing"
_MAPPING = "ee.onyx.db.user_tenant_mapping"


def _stripe_subscription(quantity: int) -> dict:
    return {
        "items": {
            "data": [
                {
                    "id": "si_123",
                    "price": MagicMock(id="price_123"),
                    "quantity": quantity,
                }
            ]
        }
    }


class TestIdempotencyKey:
    def test_stable_for_same_inputs(self) -> None:
        assert _seat_billing_idempotency_key("t1", 5) == _seat_billing_idempotency_key(
            "t1", 5
        )

    def test_differs_per_tenant(self) -> None:
        assert _seat_billing_idempotency_key("t1", 5) != _seat_billing_idempotency_key(
            "t2", 5
        )

    def test_differs_per_quantity(self) -> None:
        assert _seat_billing_idempotency_key("t1", 5) != _seat_billing_idempotency_key(
            "t1", 6
        )


class TestAttemptSeatBillingIncrease:
    @patch(f"{_BILLING}.register_tenant_users")
    @patch(f"{_BILLING}.stripe.Subscription.retrieve")
    @patch(f"{_BILLING}.fetch_tenant_stripe_information")
    def test_success_calls_register_with_target_and_idempotency_key(
        self,
        mock_fetch: MagicMock,
        mock_retrieve: MagicMock,
        mock_register: MagicMock,
    ) -> None:
        mock_fetch.return_value = {"stripe_subscription_id": "sub_123"}
        mock_retrieve.return_value = _stripe_subscription(quantity=3)

        success, reason = attempt_seat_billing_increase("tenant_a", target_quantity=5)

        assert (success, reason) == (True, None)
        mock_register.assert_called_once()
        kwargs = mock_register.call_args.kwargs
        args = mock_register.call_args.args
        assert args[0] == "tenant_a"
        assert args[1] == 5
        assert kwargs["idempotency_key"] == _seat_billing_idempotency_key("tenant_a", 5)

    @patch(f"{_BILLING}.register_tenant_users")
    @patch(f"{_BILLING}.stripe.Subscription.retrieve")
    @patch(f"{_BILLING}.fetch_tenant_stripe_information")
    def test_idempotent_when_already_at_or_above_target(
        self,
        mock_fetch: MagicMock,
        mock_retrieve: MagicMock,
        mock_register: MagicMock,
    ) -> None:
        mock_fetch.return_value = {"stripe_subscription_id": "sub_123"}
        mock_retrieve.return_value = _stripe_subscription(quantity=10)

        success, reason = attempt_seat_billing_increase("tenant_a", target_quantity=5)

        assert (success, reason) == (True, None)
        mock_register.assert_not_called()

    @patch(f"{_BILLING}.register_tenant_users")
    @patch(f"{_BILLING}.stripe.Subscription.retrieve")
    @patch(f"{_BILLING}.fetch_tenant_stripe_information")
    def test_card_declined_returns_card_declined(
        self,
        mock_fetch: MagicMock,
        mock_retrieve: MagicMock,
        mock_register: MagicMock,
    ) -> None:
        mock_fetch.return_value = {"stripe_subscription_id": "sub_123"}
        mock_retrieve.return_value = _stripe_subscription(quantity=3)
        mock_register.side_effect = stripe.CardError(
            "card declined", param="card", code="card_declined"
        )

        success, reason = attempt_seat_billing_increase("tenant_a", target_quantity=5)

        assert (success, reason) == (False, SeatBillingDeclineReason.CARD_DECLINED)

    @patch(f"{_BILLING}.register_tenant_users")
    @patch(f"{_BILLING}.stripe.Subscription.retrieve")
    @patch(f"{_BILLING}.fetch_tenant_stripe_information")
    def test_invalid_request_returns_subscription_invalid(
        self,
        mock_fetch: MagicMock,
        mock_retrieve: MagicMock,
        mock_register: MagicMock,
    ) -> None:
        mock_fetch.return_value = {"stripe_subscription_id": "sub_123"}
        mock_retrieve.return_value = _stripe_subscription(quantity=3)
        mock_register.side_effect = stripe.InvalidRequestError(
            "no such subscription", param="id"
        )

        success, reason = attempt_seat_billing_increase("tenant_a", target_quantity=5)

        assert (success, reason) == (
            False,
            SeatBillingDeclineReason.SUBSCRIPTION_INVALID,
        )

    @patch(f"{_BILLING}.fetch_tenant_stripe_information")
    def test_missing_subscription_returns_subscription_invalid(
        self,
        mock_fetch: MagicMock,
    ) -> None:
        mock_fetch.return_value = {"stripe_subscription_id": ""}

        success, reason = attempt_seat_billing_increase("tenant_a", target_quantity=5)

        assert (success, reason) == (
            False,
            SeatBillingDeclineReason.SUBSCRIPTION_INVALID,
        )


class TestEnforceCloudSeatLimit:
    """The enforcer for a user write in the tenant's own database."""

    @patch(f"{_BILLING}.hold_seat_lock")
    @patch(f"{_BILLING}.attempt_seat_billing_increase")
    @patch(f"{_BILLING}.is_tenant_on_trial_fn", return_value=True)
    def test_trial_tenant_short_circuits(
        self,
        _mock_trial: MagicMock,
        mock_attempt: MagicMock,
        mock_hold_lock: MagicMock,
    ) -> None:
        enforce_cloud_seat_limit(MagicMock(), "t1")

        mock_attempt.assert_not_called()
        mock_hold_lock.assert_not_called()

    @patch(f"{_BILLING}.hold_seat_lock")
    @patch(f"{_MAPPING}.get_seat_count", return_value=4)
    @patch(f"{_BILLING}.attempt_seat_billing_increase", return_value=(True, None))
    @patch(f"{_BILLING}.is_tenant_on_trial_fn", return_value=False)
    def test_a_new_user_row_takes_no_seat(
        self,
        _mock_trial: MagicMock,
        mock_attempt: MagicMock,
        _mock_count: MagicMock,
        mock_hold_lock: MagicMock,
    ) -> None:
        """An invited address holds its seat already, so the sign-up only
        makes sure that Stripe has what the tenant holds."""
        db_session = MagicMock()

        enforce_cloud_seat_limit(db_session, "t1")

        mock_attempt.assert_called_once_with("t1", 4)
        mock_hold_lock.assert_called_once_with(db_session, "t1")

    @pytest.mark.parametrize("has_active_mapping,target", [(True, 5), (False, 4)])
    @patch(f"{_BILLING}.hold_seat_lock")
    @patch(f"{_MAPPING}.get_seat_count", return_value=4)
    @patch(f"{_BILLING}.attempt_seat_billing_increase", return_value=(True, None))
    @patch(f"{_BILLING}.is_tenant_on_trial_fn", return_value=False)
    def test_a_reactivated_member_takes_a_seat(
        self,
        _mock_trial: MagicMock,
        mock_attempt: MagicMock,
        _mock_count: MagicMock,
        _mock_hold_lock: MagicMock,
        has_active_mapping: bool,
        target: int,
    ) -> None:
        with patch(
            f"{_MAPPING}.is_active_member", return_value=has_active_mapping
        ) as is_active_member:
            enforce_cloud_seat_limit(MagicMock(), "t1", "back@example.com")

        is_active_member.assert_called_once_with("t1", "back@example.com")
        mock_attempt.assert_called_once_with("t1", target)

    @pytest.mark.parametrize(
        "reason,expected_in_message",
        [
            (SeatBillingDeclineReason.CARD_DECLINED, "payment method was declined"),
            (SeatBillingDeclineReason.SUBSCRIPTION_INVALID, "active subscription"),
        ],
    )
    @patch(f"{_BILLING}.hold_seat_lock")
    @patch(f"{_MAPPING}.get_seat_count", return_value=4)
    @patch(f"{_BILLING}.attempt_seat_billing_increase")
    @patch(f"{_BILLING}.is_tenant_on_trial_fn", return_value=False)
    def test_decline_raises_seat_limit_exceeded(
        self,
        _mock_trial: MagicMock,
        mock_attempt: MagicMock,
        _mock_count: MagicMock,
        _mock_hold_lock: MagicMock,
        reason: str,
        expected_in_message: str,
    ) -> None:
        mock_attempt.return_value = (False, reason)

        with pytest.raises(OnyxError) as exc:
            enforce_cloud_seat_limit(MagicMock(), "t1")

        assert exc.value.error_code == OnyxErrorCode.SEAT_LIMIT_EXCEEDED
        assert expected_in_message in exc.value.detail


class TestBillInvitedSeats:
    @patch(f"{_MAPPING}.count_seats_in_transaction", return_value=7)
    @patch(f"{_BILLING}.attempt_seat_billing_increase")
    @patch(f"{_BILLING}.is_tenant_on_trial_fn", return_value=False)
    def test_a_paying_tenant_fails_closed_on_decline(
        self, _mock_trial: MagicMock, mock_attempt: MagicMock, mock_count: MagicMock
    ) -> None:
        mock_attempt.return_value = (False, SeatBillingDeclineReason.CARD_DECLINED)
        catalog_session = MagicMock()

        with pytest.raises(OnyxError) as exc:
            bill_invited_seats(catalog_session, "t1")

        mock_count.assert_called_once_with(catalog_session, "t1")
        mock_attempt.assert_called_once_with("t1", 7)
        assert exc.value.error_code == OnyxErrorCode.SEAT_LIMIT_EXCEEDED

    @patch(f"{_MAPPING}.count_seats_in_transaction")
    @patch(f"{_BILLING}.attempt_seat_billing_increase")
    @patch(f"{_BILLING}.is_tenant_on_trial_fn", return_value=True)
    def test_a_trial_counts_and_bills_nothing(
        self, _mock_trial: MagicMock, mock_attempt: MagicMock, mock_count: MagicMock
    ) -> None:
        """A tenant being provisioned reads as a trial, and has no schema to
        count in and no control-plane row to bill yet."""
        bill_invited_seats(MagicMock(), "t1")

        mock_count.assert_not_called()
        mock_attempt.assert_not_called()


class TestSyncTrialSeatQuantity:
    @patch(f"{_BILLING}.DEV_MODE", False)
    @patch(f"{_BILLING}.get_catalog_session")
    @patch(f"{_BILLING}.acquire_seat_lock")
    @patch(f"{_MAPPING}.get_seat_count", return_value=7)
    @patch(f"{_BILLING}.attempt_seat_billing_increase")
    @patch(f"{_BILLING}.is_tenant_on_trial_fn", return_value=True)
    def test_a_trial_follows_its_seats_and_never_fails(
        self,
        _mock_trial: MagicMock,
        mock_attempt: MagicMock,
        _mock_count: MagicMock,
        mock_acquire_lock: MagicMock,
        mock_catalog: MagicMock,
    ) -> None:
        mock_attempt.side_effect = stripe.APIConnectionError("stripe is down")

        sync_trial_seat_quantity("t1")

        mock_acquire_lock.assert_called_once_with(
            mock_catalog.return_value.__enter__.return_value, "t1"
        )
        mock_attempt.assert_called_once_with("t1", 7)

    @pytest.mark.parametrize("dev_mode,is_trial", [(True, True), (False, False)])
    @patch(f"{_BILLING}.get_catalog_session")
    @patch(f"{_BILLING}.attempt_seat_billing_increase")
    def test_development_and_paying_tenants_are_left_alone(
        self,
        mock_attempt: MagicMock,
        mock_catalog: MagicMock,
        dev_mode: bool,
        is_trial: bool,
    ) -> None:
        with (
            patch(f"{_BILLING}.DEV_MODE", dev_mode),
            patch(f"{_BILLING}.is_tenant_on_trial_fn", return_value=is_trial),
        ):
            sync_trial_seat_quantity("t1")

        mock_catalog.assert_not_called()
        mock_attempt.assert_not_called()


class TestReleaseSeats:
    """Removing an invitation gives its seat back, and no other."""

    @pytest.mark.parametrize(
        "current_quantity,seats_before,seats_after,written",
        [
            # Billed seat by seat: the quantity follows the seats down.
            (12, 12, 11, 11),
            # Spare seats were bought on the billing page, and stay.
            (20, 12, 11, None),
            # Already at or under what is left: nothing to give back.
            (11, 12, 11, None),
            (9, 12, 11, None),
            # Under-billed before: go down to what is left, never up.
            (12, 14, 11, 11),
            # Stripe refuses a quantity of zero.
            (1, 1, 0, None),
            (2, 2, 0, 1),
        ],
    )
    @patch(f"{_BILLING}.DEV_MODE", False)
    @patch(f"{_BILLING}.register_tenant_users")
    @patch(f"{_BILLING}.stripe.Subscription.retrieve")
    @patch(f"{_BILLING}.fetch_tenant_stripe_information")
    def test_the_quantity_written(
        self,
        mock_fetch: MagicMock,
        mock_retrieve: MagicMock,
        mock_register: MagicMock,
        current_quantity: int,
        seats_before: int,
        seats_after: int,
        written: int | None,
    ) -> None:
        mock_fetch.return_value = {"stripe_subscription_id": "sub_123"}
        mock_retrieve.return_value = _stripe_subscription(current_quantity)

        release_seats("t1", seats_before, seats_after)

        if written is None:
            mock_register.assert_not_called()
        else:
            mock_register.assert_called_once_with("t1", written)

    @patch(f"{_BILLING}.DEV_MODE", False)
    @patch(f"{_BILLING}.register_tenant_users")
    @patch(f"{_BILLING}.stripe.Subscription.retrieve")
    @patch(f"{_BILLING}.fetch_tenant_stripe_information")
    def test_a_stripe_failure_reaches_the_caller(
        self,
        mock_fetch: MagicMock,
        mock_retrieve: MagicMock,
        mock_register: MagicMock,
    ) -> None:
        """The caller has not committed yet, and keeps the invitation."""
        mock_fetch.return_value = {"stripe_subscription_id": "sub_123"}
        mock_retrieve.return_value = _stripe_subscription(12)
        mock_register.side_effect = stripe.APIConnectionError("stripe is down")

        with pytest.raises(stripe.APIConnectionError):
            release_seats("t1", 12, 11)
