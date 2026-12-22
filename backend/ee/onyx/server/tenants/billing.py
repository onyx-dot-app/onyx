from enum import Enum as PyEnum
from typing import Literal, cast

import requests
import stripe
from sqlalchemy.orm import Session

from ee.onyx.configs.app_configs import STRIPE_SECRET_KEY
from ee.onyx.db.license import hold_seat_lock
from ee.onyx.server.tenants.access import generate_data_plane_token
from ee.onyx.server.tenants.models import (
    BillingInformation,
    StripeCheckoutSessionResult,
    SubscriptionStatusResponse,
)
from onyx.configs.app_configs import CONTROL_PLANE_API_BASE_URL, DEV_MODE
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger

stripe.api_key = STRIPE_SECRET_KEY

logger = setup_logger()

# Control-plane calls run while the caller holds the tenant seat advisory
# lock and/or an open transaction; an unbounded hang here parks the session
# until the DB's idle-in-transaction reaper kills it (10min in prod).
_CONTROL_PLANE_TIMEOUT_S = 30


class SeatBillingDeclineReason(str, PyEnum):
    CARD_DECLINED = "card_declined"
    SUBSCRIPTION_INVALID = "subscription_invalid"


def _raise_control_plane_refusal(response: requests.Response) -> None:
    """Pass a control-plane refusal on with its status and message, so the
    admin reads why the request was refused."""
    if response.ok:
        return
    detail = f"Billing request failed with status {response.status_code}"
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        detail = data.get("detail") or data.get("error") or detail
    logger.warning(
        "Control plane refused %s: %s - %s",
        response.request.path_url,
        response.status_code,
        detail,
    )
    raise OnyxError(
        OnyxErrorCode.BAD_GATEWAY,
        str(detail),
        status_code_override=response.status_code,
    )


def fetch_stripe_checkout_session(
    tenant_id: str,
    billing_period: Literal["monthly", "annual"] = "monthly",
    seats: int | None = None,
) -> StripeCheckoutSessionResult:
    token = generate_data_plane_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    url = f"{CONTROL_PLANE_API_BASE_URL}/create-checkout-session"
    payload = {
        "tenant_id": tenant_id,
        "billing_period": billing_period,
        "seats": seats,
    }
    response = requests.post(
        url, headers=headers, json=payload, timeout=_CONTROL_PLANE_TIMEOUT_S
    )
    _raise_control_plane_refusal(response)
    data = response.json()
    if data.get("error"):
        raise Exception(data["error"])
    # Both control-plane success branches (new checkout, payment-update portal)
    # always include a url; a missing one is a contract violation, not a valid
    # state to forward silently to the client.
    url = data.get("url")
    if not url:
        raise Exception("Control plane returned no checkout URL")
    return StripeCheckoutSessionResult(
        session_id=data.get("sessionId"),
        url=url,
        requires_payment_method_update=bool(data.get("requires_payment_method_update")),
    )


def fetch_tenant_stripe_information(tenant_id: str) -> dict:
    token = generate_data_plane_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    url = f"{CONTROL_PLANE_API_BASE_URL}/tenant-stripe-information"
    params = {"tenant_id": tenant_id}
    response = requests.get(
        url, headers=headers, params=params, timeout=_CONTROL_PLANE_TIMEOUT_S
    )
    response.raise_for_status()
    return response.json()


def fetch_billing_information(
    tenant_id: str,
) -> BillingInformation | SubscriptionStatusResponse:
    token = generate_data_plane_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    url = f"{CONTROL_PLANE_API_BASE_URL}/billing-information"
    params = {"tenant_id": tenant_id}
    response = requests.get(
        url, headers=headers, params=params, timeout=_CONTROL_PLANE_TIMEOUT_S
    )
    response.raise_for_status()

    response_data = response.json()

    if (
        isinstance(response_data, dict)
        and "subscribed" in response_data
        and not response_data["subscribed"]
    ):
        return SubscriptionStatusResponse(**response_data)

    # Otherwise, parse as BillingInformation
    return BillingInformation(**response_data)


def fetch_customer_portal_session(tenant_id: str, return_url: str | None = None) -> str:
    """
    Fetch a Stripe customer portal session URL from the control plane.
    NOTE: This is currently only used for multi-tenant (cloud) deployments.
    Self-hosted proxy endpoints will be added in a future phase.
    """
    token = generate_data_plane_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    url = f"{CONTROL_PLANE_API_BASE_URL}/create-customer-portal-session"
    payload = {"tenant_id": tenant_id}
    if return_url:
        payload["return_url"] = return_url
    response = requests.post(
        url, headers=headers, json=payload, timeout=_CONTROL_PLANE_TIMEOUT_S
    )
    _raise_control_plane_refusal(response)
    return response.json()["url"]


def register_tenant_users(tenant_id: str, number_of_users: int) -> stripe.Subscription:
    """
    Update the number of seats for a tenant's subscription.
    Preserves the existing price (monthly, annual, or grandfathered).
    """
    response = fetch_tenant_stripe_information(tenant_id)
    stripe_subscription_id = cast(str, response.get("stripe_subscription_id"))

    subscription = stripe.Subscription.retrieve(stripe_subscription_id)
    subscription_item = subscription["items"]["data"][0]

    current_price_id = subscription_item.price.id

    items = [
        {
            "id": subscription_item.id,
            "price": current_price_id,
            "quantity": number_of_users,
        }
    ]
    # No idempotency key of our own. The quantity goes up and down, and a key
    # made from it would replay an earlier answer and skip a later write.
    return stripe.Subscription.modify(
        stripe_subscription_id,
        items=items,  # ty: ignore[invalid-argument-type]
        metadata={"tenant_id": str(tenant_id)},
    )


def attempt_seat_billing_increase(
    tenant_id: str,
    target_quantity: int,
) -> tuple[bool, SeatBillingDeclineReason | None]:
    """Set Stripe seat quantity to ``target_quantity``.

    On decline returns ``(False, SeatBillingDeclineReason.X)``. Other
    Stripe errors propagate (fail closed). No-op when current quantity
    is already ``>= target_quantity``.

    NOT a concurrency serializer. Under concurrency the caller holds the
    tenant's seat lock across {count, bill, write}.
    """
    try:
        response = fetch_tenant_stripe_information(tenant_id)
        stripe_subscription_id = cast(str, response.get("stripe_subscription_id"))
        if not stripe_subscription_id:
            return False, SeatBillingDeclineReason.SUBSCRIPTION_INVALID

        subscription = stripe.Subscription.retrieve(stripe_subscription_id)
        subscription_item = subscription["items"]["data"][0]
        current_quantity = int(subscription_item.get("quantity", 0))
        if current_quantity >= target_quantity:
            return True, None

        register_tenant_users(tenant_id, target_quantity)
        return True, None
    except stripe.CardError as e:
        logger.warning(
            "Card declined while billing seat increase for tenant %s: %s",
            tenant_id,
            e.user_message or str(e),
        )
        return False, SeatBillingDeclineReason.CARD_DECLINED
    except stripe.InvalidRequestError as e:
        logger.warning(
            "Stripe rejected seat-billing increase for tenant %s: %s",
            tenant_id,
            str(e),
        )
        return False, SeatBillingDeclineReason.SUBSCRIPTION_INVALID


def bill_new_user_seat(db_session: Session, tenant_id: str) -> None:
    """Bill the seat of the user that ``db_session`` is about to add. This is
    where an invited person starts to count: an invitation alone holds no
    seat. Raises ``OnyxError`` when the seat cannot be billed.

    Holds the tenant's seat lock until ``db_session``'s transaction ends, so
    the next seat write counts the user.
    """
    from ee.onyx.db.user_tenant_mapping import get_tenant_count

    hold_seat_lock(db_session, tenant_id)
    seats = get_tenant_count(tenant_id)
    # The first user of a workspace creates it. It starts as a trial, and the
    # control plane does not know it yet.
    if seats == 0:
        return
    bill_seats(tenant_id, seats + 1)


def bill_reactivated_seat(db_session: Session, tenant_id: str, email: str) -> None:
    """Bill the seat that a deactivated user takes when ``db_session`` makes
    it active. Raises ``OnyxError`` when the seat cannot be billed.

    Holds the tenant's seat lock until ``db_session``'s transaction ends, so
    the next seat write counts the user. Bills nothing when the user is
    active by now, or is not a member of the tenant.
    """
    from ee.onyx.db.user_tenant_mapping import get_tenant_count, member_user_is_active

    hold_seat_lock(db_session, tenant_id)
    if member_user_is_active(db_session, tenant_id, email) is False:
        bill_seats(tenant_id, get_tenant_count(tenant_id) + 1)


def release_member_seat(db_session: Session, tenant_id: str, email: str) -> None:
    """Give back the seat of an active member that ``db_session`` is about to
    deactivate or delete.

    Holds the tenant's seat lock until ``db_session``'s transaction ends, so
    the next seat write does not count the user.
    """
    from ee.onyx.db.user_tenant_mapping import get_tenant_count, member_user_is_active

    hold_seat_lock(db_session, tenant_id)
    if member_user_is_active(db_session, tenant_id, email):
        seats = get_tenant_count(tenant_id)
        release_seats(tenant_id, seats, seats - 1)


def release_freed_seats(db_session: Session, tenant_id: str) -> None:
    """Give back the seats that ``db_session``'s uncommitted writes free. The
    caller took the seat lock with ``hold_seat_lock`` before those writes,
    and commits after this returns."""
    from ee.onyx.db.user_tenant_mapping import (
        count_seats_with_writes,
        get_tenant_count,
    )

    seats_before = get_tenant_count(tenant_id)
    seats_after = count_seats_with_writes(db_session, tenant_id)
    if seats_after < seats_before:
        release_seats(tenant_id, seats_before, seats_after)


def bill_seats(tenant_id: str, target_quantity: int) -> None:
    """Raise the Stripe seat quantity to ``target_quantity``, or raise
    ``OnyxError(SEAT_LIMIT_EXCEEDED)`` on decline. The caller holds the
    tenant's seat lock.

    A trial is charged nothing. Its quantity follows its seats for its first
    invoice, and a failure to move it fails nothing. ``OnyxError`` is also
    raised when billing cannot be read or the tenant has no subscription, so
    that neither reads as a trial and hands out a seat.
    """
    # Imported here: that module imports this one through the billing cache.
    from ee.onyx.server.usage_limits import is_tenant_on_trial_strict

    if not is_tenant_on_trial_strict(tenant_id):
        success, reason = attempt_seat_billing_increase(tenant_id, target_quantity)
        _raise_on_decline(success, reason)
        return

    # No control plane to ask in development, where every tenant reads as a trial.
    if DEV_MODE:
        return
    try:
        attempt_seat_billing_increase(tenant_id, target_quantity)
    except Exception:
        logger.warning(
            "Could not move the seat quantity of trial tenant %s",
            tenant_id,
            exc_info=True,
        )


def get_stripe_seat_quantity(tenant_id: str) -> int | None:
    """The seat quantity of the tenant's Stripe subscription, or None when it
    has no subscription."""
    response = fetch_tenant_stripe_information(tenant_id)
    stripe_subscription_id = cast(str, response.get("stripe_subscription_id"))
    if not stripe_subscription_id:
        return None
    subscription = stripe.Subscription.retrieve(stripe_subscription_id)
    return int(subscription["items"]["data"][0].get("quantity", 0))


def release_seats(tenant_id: str, seats_before: int, seats_after: int) -> None:
    """Lower the Stripe seat quantity to ``seats_after`` when the tenant gave
    up seats and held ``seats_before`` until then. The caller holds the
    tenant's seat lock. A failure is logged and not raised, so that Stripe
    cannot hold up the removal of a user.

    A quantity above ``seats_before`` stays as it is: the spare seats were set
    on purpose, through the billing page.
    """
    # No control plane to ask in development.
    if DEV_MODE:
        return
    try:
        current_quantity = get_stripe_seat_quantity(tenant_id)
        if current_quantity is None:
            return
        # Stripe refuses a quantity of zero, and a workspace always has an admin.
        target_quantity = max(seats_after, 1)
        if current_quantity > seats_before or current_quantity <= target_quantity:
            return
        register_tenant_users(tenant_id, target_quantity)
    except Exception:
        logger.exception(
            "Could not lower the seat quantity of tenant %s to %d",
            tenant_id,
            seats_after,
        )


def _raise_on_decline(success: bool, reason: SeatBillingDeclineReason | None) -> None:
    if success:
        return

    if reason == SeatBillingDeclineReason.CARD_DECLINED:
        message = (
            "Could not add a new seat: your payment method was declined. "
            "Please update your billing details and try again."
        )
    elif reason == SeatBillingDeclineReason.SUBSCRIPTION_INVALID:
        message = (
            "Could not add a new seat: this tenant does not have an active "
            "subscription. Please contact your Onyx administrator."
        )
    else:
        message = "Could not add a new seat (billing declined)."

    raise OnyxError(OnyxErrorCode.SEAT_LIMIT_EXCEEDED, message)
