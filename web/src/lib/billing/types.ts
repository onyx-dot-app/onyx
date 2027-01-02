/**
 * Billing and License interfaces.
 *
 * These types match the backend Pydantic models:
 * - LicenseStatusResponse (backend/ee/onyx/server/license/models.py)
 * - BillingInformationResponse (backend/ee/onyx/server/billing/models.py)
 */

import type { ApplicationStatus } from "@onyx-ai/shared/api";

// ----------------------------------------------------------------------------
// License Types (Self-hosted only)
// ----------------------------------------------------------------------------

export type PlanType = "monthly" | "annual";

export type LicenseSource = "auto_fetch" | "manual_upload";

export type ExpiryWarningStage = "none" | "t_30d" | "t_14d" | "t_1d" | "grace";

/**
 * Billing status from Stripe subscription.
 */
export enum BillingStatus {
  TRIALING = "trialing",
  ACTIVE = "active",
  CANCELLED = "cancelled",
  EXPIRED = "expired",
  PAST_DUE = "past_due",
  UNPAID = "unpaid",
}

/**
 * License status response from /api/license endpoint.
 * Only relevant for self-hosted deployments.
 */
export interface LicenseStatus {
  has_license: boolean;
  seats: number;
  used_seats: number;
  plan_type: PlanType | null;
  issued_at: string | null;
  expires_at: string | null;
  grace_period_end: string | null;
  status: ApplicationStatus | null;
  expiry_warning_stage: ExpiryWarningStage;
  source: LicenseSource | null;
  trial_end: string | null;
}

/**
 * Billing information from Stripe subscription.
 * Available for both cloud and self-hosted with active subscription.
 */
export interface BillingInformation {
  tenant_id: string;
  status: string | null;
  plan_type: string | null;
  seats: number | null;
  billing_period: string | null;
  current_period_start: string | null;
  current_period_end: string | null;
  cancel_at_period_end: boolean;
  canceled_at: string | null;
  trial_start: string | null;
  trial_end: string | null;
  payment_method_enabled: boolean;
}

/**
 * Response when no subscription exists.
 */
export interface SubscriptionStatus {
  subscribed: boolean;
}

export interface CreateCheckoutSessionRequest {
  billing_period?: "monthly" | "annual";
  seats?: number;
  email?: string;
}

export interface CreateCheckoutSessionResponse {
  stripe_checkout_url: string;
}

export interface CreateCustomerPortalSessionRequest {
  return_url?: string;
}

export interface CreateCustomerPortalSessionResponse {
  stripe_customer_portal_url: string;
}

export interface SeatUpdateResponse {
  success: boolean;
  current_seats: number;
  used_seats: number;
  message: string | null;
}

/**
 * Check if the response indicates an active subscription.
 * Returns true only if the data is BillingInformation with a non-null status.
 */
export function hasActiveSubscription(
  data: BillingInformation | SubscriptionStatus
): data is BillingInformation {
  // SubscriptionStatus (bare { subscribed: boolean }) is never BillingInformation
  if ("subscribed" in data) {
    return false;
  }
  return data.status !== null;
}

/** True when the subscription ran past its trial, so the tenant has paid. */
export function hadPaidSubscription(
  data: BillingInformation | SubscriptionStatus
): boolean {
  if (!hasActiveSubscription(data) || data.status === BillingStatus.TRIALING) {
    return false;
  }
  if (data.trial_end === null) return true;
  return (
    data.current_period_end !== null &&
    new Date(data.trial_end) < new Date(data.current_period_end)
  );
}

/**
 * False only for a tenant known never to have paid. With no live subscription
 * the control plane sends no payment history, and it refuses a card checkout
 * for a tenant that never paid.
 */
export function mayResubscribe(
  data: BillingInformation | SubscriptionStatus
): boolean {
  if ("subscribed" in data) return !data.subscribed;
  return hadPaidSubscription(data);
}

/** True once a license has run out, whether in grace or gated. */
export function isLicenseExpired(license: LicenseStatus | undefined): boolean {
  if (!license) return false;
  switch (license.status) {
    case "grace_period":
    case "gated_access":
      return true;
    case "active":
    case "payment_reminder":
      return false;
    default:
      // No verdict from the server, so this browser's clock decides.
      return (
        license.expires_at !== null && new Date(license.expires_at) < new Date()
      );
  }
}

/** True when a self-hosted instance may buy its lapsed subscription again. */
export function canRenewSubscription(
  license: LicenseStatus | undefined,
  billing: BillingInformation | null
): boolean {
  // The control plane sells only to a tenant it bills: a Stripe-issued license.
  if (license?.source !== "auto_fetch" || !isLicenseExpired(license)) {
    return false;
  }
  // A subscription that Stripe still runs is fixed in the portal.
  return (
    billing === null ||
    billing.status === BillingStatus.CANCELLED ||
    billing.status === BillingStatus.EXPIRED
  );
}

/**
 * Check if a license is valid and active.
 */
export function isLicenseValid(license: LicenseStatus): boolean {
  return license.has_license && license.status === "active";
}
