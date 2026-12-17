"""Constants for multi-tenant cloud subscription gating.

Cloud-only. Self-hosted licensing lives in `license_enforcement_config.py`
and is unrelated — do NOT merge the two surfaces.

Consumed by `tenant_tracking` middleware. When a tenant is in the
`gated_tenants` Redis set (control-plane marks `application_status =
GATED_ACCESS` on trial expiry / payment failure), every request whose
path is NOT in the allowlist below returns 402 SUBSCRIPTION_INACTIVE.
"""

# Paths reachable by a tenant whose subscription is inactive. Strict —
# anything not on this list returns 402. Direct evidence of who calls what
# comes from `web/src/components/errorPages/AccessRestrictedPage.tsx` and
# the `SettingsProvider` / `useSettings` hook:
#
#   /tenants/stripe-publishable-key      — Stripe SDK init
#   /tenants/create-subscription-session — Stripe checkout
#   /tenants/create-customer-portal-session — Stripe portal (payment method)
#   /tenants/billing-information         — current billing state for the UI
#   /billing, /admin/billing             — unified billing API
#   /me                                  — basic user info for the gated page
#   /settings                            — application_status flag the FE reads
#   /auth                                — login / logout while gated
#   /health                              — load-balancer probes
#   /playground/trial/talk-to-sales      — a lapsed playground admin asks sales
#                                          to extend the trial
#   /email/unsubscribe                   — the link in an email; its signed
#                                          token, not the session, says whose
#                                          emails stop
#
# Add entries only when the resubscribe flow actually fails without them.
MULTI_TENANT_GATING_ALLOWED_PREFIXES: frozenset[str] = frozenset(
    {
        "/auth",
        "/health",
        "/me",
        "/settings",
        "/enterprise-settings",
        "/billing",
        "/admin/billing",
        "/tenants/billing-information",
        "/tenants/create-customer-portal-session",
        "/tenants/create-subscription-session",
        "/tenants/stripe-publishable-key",
        "/playground/trial/talk-to-sales",
        "/email/unsubscribe",
    }
)

# Writes a read-only playground tenant may still make. Every other non-GET,
# non-HEAD, non-OPTIONS request is refused with TRIAL_READ_ONLY. Add a path
# only when it is a read sent as a write, or the way out of read-only:
#
#   /auth                           — sign in and out, magic links
#   /health                         — load-balancer probes
#   /playground/trial/talk-to-sales — an admin asks sales to extend the trial
#   /admin/search                   — the admin's document explorer; it reads
#                                     the index and calls no model
#   /email/unsubscribe              — stops optional emails; it changes no
#                                     workspace data
READ_ONLY_ALLOWED_WRITES: frozenset[str] = frozenset(
    {
        "/auth",
        "/health",
        "/playground/trial/talk-to-sales",
        "/admin/search",
        "/email/unsubscribe",
    }
)

# GET routes that write, refused for a read-only playground tenant like any
# other write. Each OAuth callback saves the credential it receives; the model
# key check calls the model and stores when it last passed.
READ_ONLY_REFUSED_READS: frozenset[str] = frozenset(
    {
        "/connector/oauth/callback",
        "/manage/connector/gmail/callback",
        "/manage/connector/google-drive/callback",
        "/manage/admin/genai-api-key/validate",
    }
)
