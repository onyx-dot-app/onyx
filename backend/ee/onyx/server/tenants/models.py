from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ee.onyx.server.license.models import CustomerTier
from onyx.db.usage import UsageType
from onyx.server.settings.models import ApplicationStatus
from onyx.utils.logger import setup_logger

logger = setup_logger()


class CheckoutSessionCreationRequest(BaseModel):
    quantity: int


class CreateTenantRequest(BaseModel):
    tenant_id: str
    initial_admin_email: str


class ProductGatingRequest(BaseModel):
    tenant_id: str
    application_status: ApplicationStatus


class TenantDecommissionRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    tenant_id: str
    dry_run: bool


class TenantDecommissionResponse(BaseModel):
    status: Literal["would_decommission", "refused", "accepted"]
    reason: str | None = None


class ProductGatingFullSyncRequest(BaseModel):
    gated_tenant_ids: list[str]


class TenantUsageLimitState(BaseModel):
    """What the control plane says about one playground tenant's limits."""

    trial_start: datetime | None = None
    # When the trial ends. A sales extension moves it.
    trial_end: datetime | None = None
    # When the read-only week after the trial ends and the data is deleted.
    delete_at: datetime | None = None
    limits: dict[UsageType, int] = {}

    @field_validator("limits", mode="before")
    @classmethod
    def _drop_unknown_usage_types(cls, raw: object) -> object:
        """The control plane may know usage types this version does not. Drop
        those, so the known overrides still apply."""
        if not isinstance(raw, dict):
            return raw
        known = {usage_type.value for usage_type in UsageType}
        kept: dict[str, object] = {}
        unknown: list[str] = []
        for key, value in raw.items():
            name = key.value if isinstance(key, UsageType) else str(key)
            if name in known:
                kept[name] = value
            else:
                unknown.append(name)
        if unknown:
            logger.warning(
                "Ignoring unknown usage limit overrides: %s", sorted(unknown)
            )
        return kept


class UsageLimitOverridesPushRequest(TenantUsageLimitState):
    tenant_id: str


class UsageLimitOverridesPushResponse(BaseModel):
    updated: bool
    error: str | None


class TierUpdateRequest(BaseModel):
    tenant_id: str
    customer_tier: CustomerTier
    trial_end: datetime | None = None


class TierUpdateResponse(BaseModel):
    updated: bool
    error: str | None


class SubscriptionStatusResponse(BaseModel):
    subscribed: bool
    customer_tier: CustomerTier | None = None


class BillingInformation(BaseModel):
    stripe_subscription_id: str
    status: str
    current_period_start: datetime
    current_period_end: datetime
    number_of_seats: int
    cancel_at_period_end: bool
    canceled_at: datetime | None
    trial_start: datetime | None
    trial_end: datetime | None
    seats: int
    payment_method_enabled: bool
    customer_tier: CustomerTier | None = None


class CreateCheckoutSessionRequest(BaseModel):
    billing_period: Literal["monthly", "annual"] = "monthly"
    seats: int | None = None
    email: str | None = None


class CheckoutSessionCreationResponse(BaseModel):
    id: str


class ImpersonateRequest(BaseModel):
    email: str


class TenantCreationPayload(BaseModel):
    tenant_id: str
    email: str
    referral_source: str | None = None


class TenantDeletionPayload(BaseModel):
    tenant_id: str
    email: str


class TenantDataDeleteRequest(BaseModel):
    tenant_id: str


class TenantDataCounts(BaseModel):
    """What one tenant still has in each store."""

    opensearch_chunks: int
    s3_objects: int
    redis_keys: int
    # Shards whose database still has the tenant's schema.
    schema_shards: list[str]
    catalog_rows: int

    def nothing_left(self) -> bool:
        return (
            self.opensearch_chunks == 0
            and self.s3_objects == 0
            and self.redis_keys == 0
            and not self.schema_shards
            and self.catalog_rows == 0
        )


class TenantDataDeleteReport(BaseModel):
    tenant_id: str
    # "deleted": nothing is left in any store.
    # "in_progress": something is left; ask again later.
    # "refused": something is left but must not be deleted now (see `reason`).
    status: Literal["deleted", "in_progress", "refused"]
    reason: str | None = None
    counts: TenantDataCounts


class AnonymousUserPath(BaseModel):
    anonymous_user_path: str | None


class ProductGatingResponse(BaseModel):
    updated: bool
    error: str | None


class StripeCheckoutSessionResult(BaseModel):
    # url is always set on success; sessionId is null for the past_due/unpaid
    # payment-method-update portal response.
    session_id: str | None = None
    url: str | None = None
    requires_payment_method_update: bool = False


class SubscriptionSessionResponse(BaseModel):
    sessionId: str | None = None
    url: str | None = None
    requires_payment_method_update: bool = False


class CreateSubscriptionSessionRequest(BaseModel):
    """Request to create a subscription checkout session."""

    billing_period: Literal["monthly", "annual"] = "monthly"


class SignUpDomainState(str, Enum):
    """The control plane's answer to a playground sign-up (`POST /sign-up-domain`)."""

    NEW = "new"
    EMAIL_USED = "email_used"
    ACTIVE_TENANT = "active_tenant"
    LIMIT_REACHED = "limit_reached"


class CompanyInfoResponse(BaseModel):
    """The control plane's answer to `POST /company-info`."""

    found: bool
    company_name: str | None = None
    industry: str | None = None
    employee_count: int | None = None
    size: str | None = None


class TenantByDomainResponse(BaseModel):
    tenant_id: str
    number_of_users: int
    creator_email: str


class TenantByDomainRequest(BaseModel):
    email: str


class RequestInviteRequest(BaseModel):
    tenant_id: str


class RequestInviteResponse(BaseModel):
    success: bool
    message: str


class PendingUserSnapshot(BaseModel):
    email: str


class ApproveUserRequest(BaseModel):
    email: str


class StripePublishableKeyResponse(BaseModel):
    publishable_key: str


class PlaygroundEmail(BaseModel):
    """One of the playground's sign-up emails."""

    model_config = ConfigDict(frozen=True)

    subject: str
    heading: str
    body: str
    button: str
