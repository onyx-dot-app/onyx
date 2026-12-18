"""Pydantic models for the billing API."""

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict

SELF_SERVE_CLOSED_DETAIL = (
    "Onyx plans are no longer sold by card. Contact sales at "
    "https://www.onyx.app/contact-sales to get a license."
)


class StripePortalFlowType(str, Enum):
    """Stripe billing portal `flow_data.type` values supported by the API.

    Mirrors `shared.enums.StripePortalFlowType` on the control plane.
    """

    PAYMENT_METHOD_UPDATE = "payment_method_update"


class CreateCheckoutSessionRequest(BaseModel):
    """Request to create a Stripe checkout session."""

    billing_period: Literal["monthly", "annual"] = "monthly"
    seats: int | None = None
    email: str | None = None


class CreateCheckoutSessionResponse(BaseModel):
    """Response containing the Stripe checkout session URL."""

    stripe_checkout_url: str


class CreateCustomerPortalSessionRequest(BaseModel):
    """Request to create a Stripe customer portal session."""

    return_url: str | None = None
    flow_type: StripePortalFlowType | None = None


class CreateCustomerPortalSessionResponse(BaseModel):
    """Response containing the Stripe customer portal URL."""

    stripe_customer_portal_url: str


class BillingInformationResponse(BaseModel):
    """Billing information for the current subscription."""

    tenant_id: str
    status: str | None = None
    plan_type: str | None = None
    seats: int | None = None
    billing_period: str | None = None
    current_period_start: datetime | None = None
    current_period_end: datetime | None = None
    cancel_at_period_end: bool = False
    canceled_at: datetime | None = None
    trial_start: datetime | None = None
    trial_end: datetime | None = None
    payment_method_enabled: bool = False


class SubscriptionStatusResponse(BaseModel):
    """Response when no subscription exists."""

    subscribed: bool = False


class SeatUpdateRequest(BaseModel):
    """Request to update seat count."""

    new_seat_count: int


class SeatUpdateResponse(BaseModel):
    """Response from seat update operation."""

    success: bool
    current_seats: int
    used_seats: int
    message: str | None = None
    license: str | None = None  # Regenerated license (self-hosted stores this)


class StripePublishableKeyResponse(BaseModel):
    """Response containing the Stripe publishable key."""

    publishable_key: str


class EndTrialResponse(BaseModel):
    """Response from ending a trial early."""

    success: bool
    stripe_subscription_id: str
    status: str


class TenantBillingPlan(BaseModel):
    """A cloud tenant's plan from its cached control-plane billing: the one
    source of the usage-limit plan and the sandbox fair-use tier."""

    model_config = ConfigDict(frozen=True)

    is_trial: bool
    # The subscription's seats; None without a subscription or billing.
    seats: int | None = None
