import { isLicenseExpired, type LicenseStatus } from "@/lib/billing/types";

const DAY_MS = 86_400_000;

function license(overrides: Partial<LicenseStatus>): LicenseStatus {
  return {
    has_license: true,
    seats: 10,
    used_seats: 1,
    plan_type: "monthly",
    issued_at: null,
    expires_at: new Date(Date.now() + 20 * DAY_MS).toISOString(),
    grace_period_end: null,
    status: "active",
    expiry_warning_stage: "none",
    source: "auto_fetch",
    trial_end: null,
    ...overrides,
  };
}

const PAST = new Date(Date.now() - DAY_MS).toISOString();

describe("isLicenseExpired", () => {
  it.each(["grace_period", "gated_access"] as const)(
    "takes the server's %s over a date this browser reads as future",
    (status) => {
      expect(isLicenseExpired(license({ status }))).toBe(true);
    }
  );

  it("takes the server's active over a date this browser reads as past", () => {
    expect(isLicenseExpired(license({ expires_at: PAST }))).toBe(false);
  });

  it("falls back to the date when the server sends no status", () => {
    expect(isLicenseExpired(license({ status: null, expires_at: PAST }))).toBe(
      true
    );
    expect(isLicenseExpired(license({ status: null }))).toBe(false);
  });
});
