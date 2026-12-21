"""Unit tests for cloud (multi-tenant) auto-bill seat enforcement.

Covers ``attempt_seat_billing_increase`` (Stripe error mapping +
the repeated write), ``bill_seats`` (trial handling + decline surfacing
as ``OnyxError(SEAT_LIMIT_EXCEEDED)``), the seat of a new, a reactivated
and a removed user.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import stripe

from ee.onyx.server.tenants.billing import (
    SeatBillingDeclineReason,
    attempt_seat_billing_increase,
    bill_new_user_seat,
    bill_reactivated_seat,
    bill_seats,
    release_member_seat,
    release_seats,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError

_BILLING = "ee.onyx.server.tenants.billing"
_USAGE_LIMITS = "ee.onyx.server.usage_limits"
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


class TestAttemptSeatBillingIncrease:
    @patch(f"{_BILLING}.register_tenant_users")
    @patch(f"{_BILLING}.stripe.Subscription.retrieve")
    @patch(f"{_BILLING}.fetch_tenant_stripe_information")
    def test_success_calls_register_with_target(
        self,
        mock_fetch: MagicMock,
        mock_retrieve: MagicMock,
        mock_register: MagicMock,
    ) -> None:
        mock_fetch.return_value = {"stripe_subscription_id": "sub_123"}
        mock_retrieve.return_value = _stripe_subscription(quantity=3)

        success, reason = attempt_seat_billing_increase("tenant_a", target_quantity=5)

        assert (success, reason) == (True, None)
        mock_register.assert_called_once_with("tenant_a", 5)

    @patch(f"{_BILLING}.stripe.Subscription.modify")
    @patch(f"{_BILLING}.stripe.Subscription.retrieve")
    @patch(f"{_BILLING}.fetch_tenant_stripe_information")
    def test_the_same_quantity_twice_is_written_twice(
        self,
        mock_fetch: MagicMock,
        mock_retrieve: MagicMock,
        mock_modify: MagicMock,
    ) -> None:
        """A seat is taken, given back and taken again. A key made from the
        quantity would have Stripe replay the first answer and skip the
        second write."""
        mock_fetch.return_value = {"stripe_subscription_id": "sub_123"}
        item = MagicMock(id="si_123", price=MagicMock(id="price_123"))
        item.get.return_value = 9
        mock_retrieve.return_value = {"items": {"data": [item]}}

        attempt_seat_billing_increase("tenant_a", target_quantity=10)
        attempt_seat_billing_increase("tenant_a", target_quantity=10)

        assert mock_modify.call_count == 2
        for call in mock_modify.call_args_list:
            assert "idempotency_key" not in call.kwargs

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


class TestBillSeats:
    @patch(f"{_USAGE_LIMITS}.IS_PLAYGROUND", False)
    @patch(f"{_USAGE_LIMITS}.DEV_MODE", False)
    @patch(f"{_BILLING}.attempt_seat_billing_increase")
    @patch(f"{_USAGE_LIMITS}.cached_fetch_billing_information")
    def test_a_billing_failure_does_not_read_as_a_trial(
        self, read: MagicMock, mock_attempt: MagicMock
    ) -> None:
        read.side_effect = ConnectionError("control plane down")

        with pytest.raises(OnyxError) as exc:
            bill_seats("t1", 5)

        assert exc.value.error_code == OnyxErrorCode.SERVICE_UNAVAILABLE
        mock_attempt.assert_not_called()

    @pytest.mark.parametrize(
        "reason,expected_in_message",
        [
            (SeatBillingDeclineReason.CARD_DECLINED, "payment method was declined"),
            (SeatBillingDeclineReason.SUBSCRIPTION_INVALID, "active subscription"),
        ],
    )
    @patch(f"{_BILLING}.attempt_seat_billing_increase")
    @patch(f"{_USAGE_LIMITS}.is_tenant_on_trial_strict", return_value=False)
    def test_a_paying_tenant_fails_closed_on_decline(
        self,
        _mock_trial: MagicMock,
        mock_attempt: MagicMock,
        reason: SeatBillingDeclineReason,
        expected_in_message: str,
    ) -> None:
        mock_attempt.return_value = (False, reason)

        with pytest.raises(OnyxError) as exc:
            bill_seats("t1", 5)

        mock_attempt.assert_called_once_with("t1", 5)
        assert exc.value.error_code == OnyxErrorCode.SEAT_LIMIT_EXCEEDED
        assert expected_in_message in exc.value.detail

    @patch(f"{_BILLING}.DEV_MODE", False)
    @patch(f"{_BILLING}.attempt_seat_billing_increase")
    @patch(f"{_USAGE_LIMITS}.is_tenant_on_trial_strict", return_value=True)
    def test_a_trial_follows_its_seats_and_never_fails(
        self, _mock_trial: MagicMock, mock_attempt: MagicMock
    ) -> None:
        mock_attempt.side_effect = stripe.APIConnectionError("stripe is down")

        bill_seats("t1", 7)

        mock_attempt.assert_called_once_with("t1", 7)

    @patch(f"{_BILLING}.DEV_MODE", True)
    @patch(f"{_BILLING}.attempt_seat_billing_increase")
    @patch(f"{_USAGE_LIMITS}.is_tenant_on_trial_strict", return_value=True)
    def test_development_has_no_control_plane_to_ask(
        self, _mock_trial: MagicMock, mock_attempt: MagicMock
    ) -> None:
        bill_seats("t1", 7)

        mock_attempt.assert_not_called()


class TestBillNewUserSeat:
    """An invitation holds no seat. The user that it leads to does."""

    @patch(f"{_BILLING}.bill_seats")
    @patch(f"{_MAPPING}.get_tenant_count", return_value=4)
    @patch(f"{_BILLING}.hold_seat_lock")
    def test_the_user_is_billed_on_top_of_the_active_users(
        self, mock_hold_lock: MagicMock, _mock_count: MagicMock, mock_bill: MagicMock
    ) -> None:
        db_session = MagicMock()

        bill_new_user_seat(db_session, "t1")

        mock_hold_lock.assert_called_once_with(db_session, "t1")
        mock_bill.assert_called_once_with("t1", 5)

    @patch(f"{_BILLING}.bill_seats")
    @patch(f"{_MAPPING}.get_tenant_count", return_value=0)
    @patch(f"{_BILLING}.hold_seat_lock")
    def test_the_first_user_of_a_new_workspace_is_billed_nothing(
        self, _mock_hold_lock: MagicMock, _mock_count: MagicMock, mock_bill: MagicMock
    ) -> None:
        bill_new_user_seat(MagicMock(), "t1")

        mock_bill.assert_not_called()


class TestBillReactivatedSeat:
    """The seat of a deactivated user that a tenant session makes active."""

    @patch(f"{_BILLING}.bill_seats")
    @patch(f"{_MAPPING}.get_tenant_count", return_value=4)
    @patch(f"{_BILLING}.hold_seat_lock")
    def test_the_seat_is_counted_under_the_lock(
        self, mock_hold_lock: MagicMock, _mock_count: MagicMock, mock_bill: MagicMock
    ) -> None:
        db_session = MagicMock()
        order = MagicMock()
        order.attach_mock(mock_hold_lock, "hold_seat_lock")
        with patch(
            f"{_MAPPING}.member_user_is_active", return_value=False
        ) as is_active:
            order.attach_mock(is_active, "member_user_is_active")
            bill_reactivated_seat(db_session, "t1", "back@example.com")

        assert [call[0] for call in order.mock_calls] == [
            "hold_seat_lock",
            "member_user_is_active",
        ]
        is_active.assert_called_once_with(db_session, "t1", "back@example.com")
        mock_bill.assert_called_once_with("t1", 5)

    @pytest.mark.parametrize("is_active", [True, None])
    @patch(f"{_BILLING}.bill_seats")
    @patch(f"{_BILLING}.hold_seat_lock")
    def test_an_active_user_or_a_non_member_is_not_billed(
        self, _mock_hold_lock: MagicMock, mock_bill: MagicMock, is_active: bool | None
    ) -> None:
        """Two admins reactivate one user. The second waits for the lock."""
        with patch(f"{_MAPPING}.member_user_is_active", return_value=is_active):
            bill_reactivated_seat(MagicMock(), "t1", "back@example.com")

        mock_bill.assert_not_called()


class TestReleaseMemberSeat:
    @patch(f"{_BILLING}.release_seats")
    @patch(f"{_MAPPING}.get_tenant_count", return_value=4)
    @patch(f"{_MAPPING}.member_user_is_active", return_value=True)
    @patch(f"{_BILLING}.hold_seat_lock")
    def test_an_active_member_gives_its_seat_back(
        self,
        mock_hold_lock: MagicMock,
        _mock_is_active: MagicMock,
        _mock_count: MagicMock,
        mock_release: MagicMock,
    ) -> None:
        db_session = MagicMock()

        release_member_seat(db_session, "t1", "gone@example.com")

        mock_hold_lock.assert_called_once_with(db_session, "t1")
        mock_release.assert_called_once_with("t1", 4, 3)

    @pytest.mark.parametrize("is_active", [False, None])
    @patch(f"{_BILLING}.release_seats")
    @patch(f"{_BILLING}.hold_seat_lock")
    def test_a_deactivated_user_or_a_non_member_held_no_seat(
        self,
        _mock_hold_lock: MagicMock,
        mock_release: MagicMock,
        is_active: bool | None,
    ) -> None:
        with patch(f"{_MAPPING}.member_user_is_active", return_value=is_active):
            release_member_seat(MagicMock(), "t1", "gone@example.com")

        mock_release.assert_not_called()


class TestReleaseSeats:
    """A removed member gives its seat back, and no other."""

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
    def test_a_stripe_failure_does_not_hold_up_the_removal(
        self,
        mock_fetch: MagicMock,
        mock_retrieve: MagicMock,
        mock_register: MagicMock,
    ) -> None:
        mock_fetch.return_value = {"stripe_subscription_id": "sub_123"}
        mock_retrieve.return_value = _stripe_subscription(12)
        mock_register.side_effect = stripe.APIConnectionError("stripe is down")

        release_seats("t1", 12, 11)

        mock_register.assert_called_once_with("t1", 11)
