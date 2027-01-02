// What the billing page offers per deployment, subscription and license state.
import React from "react";
import { act } from "@testing-library/react";
import { toast } from "@opal/layouts";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import BillingPage from "@/app/admin/billing/page";
import { CONTACT_SALES_URL } from "@/lib/constants";
import {
  BillingStatus,
  type BillingInformation,
  type LicenseStatus,
  type SubscriptionStatus,
} from "@/lib/billing/types";

const mockFlags = { cloud: false };
const mockUseBillingInformation = jest.fn();
const mockUseLicense = jest.fn();
const mockCreateCheckoutSession = jest.fn();
const mockClaimLicense = jest.fn();
const mockRouter = { replace: jest.fn(), refresh: jest.fn(), push: jest.fn() };
const mockSearchParams = new URLSearchParams();

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => mockRouter,
  usePathname: () => "/admin/billing",
  useSearchParams: () => mockSearchParams,
}));

jest.mock("@opal/layouts", () => ({
  ...jest.requireActual<typeof import("@opal/layouts")>("@opal/layouts"),
  SettingsLayouts: {
    Root: ({ children }: { children: React.ReactNode }) => (
      <div>{children}</div>
    ),
    Header: ({ title }: { title: string }) => <h1>{title}</h1>,
    Body: ({ children }: { children: React.ReactNode }) => (
      <div>{children}</div>
    ),
  },
}));

jest.mock("@/lib/constants", () => ({
  ...jest.requireActual<typeof import("@/lib/constants")>("@/lib/constants"),
  get NEXT_PUBLIC_CLOUD_ENABLED() {
    return mockFlags.cloud;
  },
}));

jest.mock("@/hooks/useBillingInformation", () => ({
  useBillingInformation: () => mockUseBillingInformation(),
}));

jest.mock("@/hooks/useLicense", () => ({
  useLicense: () => mockUseLicense(),
}));

jest.mock("@/hooks/useUsers", () => ({
  __esModule: true,
  default: () => ({
    data: { accepted: [], slack_users: [], invited: [] },
    isLoading: false,
  }),
}));

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { email: "admin@example.com" } }),
}));

jest.mock("@/lib/billing/svc", () => ({
  ...jest.requireActual<typeof import("@/lib/billing/svc")>(
    "@/lib/billing/svc"
  ),
  createCheckoutSession: (...args: unknown[]) =>
    mockCreateCheckoutSession(...args),
  claimLicense: () => mockClaimLicense(),
}));

const DAY_MS = 86_400_000;
// Read once: the page compares these dates, so equal offsets must give equal dates.
const NOW = Date.now();

function isoInDays(days: number): string {
  return new Date(NOW + days * DAY_MS).toISOString();
}

function makeBilling(
  overrides: Partial<BillingInformation> = {}
): BillingInformation {
  return {
    tenant_id: "tenant_1",
    status: BillingStatus.ACTIVE,
    plan_type: null,
    seats: 10,
    billing_period: "monthly",
    current_period_start: isoInDays(-10),
    current_period_end: isoInDays(20),
    cancel_at_period_end: false,
    canceled_at: null,
    trial_start: null,
    trial_end: null,
    payment_method_enabled: true,
    ...overrides,
  };
}

function makeLicense(overrides: Partial<LicenseStatus> = {}): LicenseStatus {
  return {
    has_license: true,
    seats: 10,
    used_seats: 1,
    plan_type: "monthly",
    issued_at: isoInDays(-10),
    expires_at: isoInDays(20),
    grace_period_end: null,
    status: "active",
    expiry_warning_stage: "none",
    source: "auto_fetch",
    trial_end: null,
    ...overrides,
  };
}

const NO_LICENSE: LicenseStatus = makeLicense({
  has_license: false,
  seats: 0,
  used_seats: 0,
  plan_type: null,
  issued_at: null,
  expires_at: null,
  status: null,
  source: null,
});

const LAPSED_STRIPE_LICENSE: LicenseStatus = makeLicense({
  plan_type: "monthly",
  seats: 12,
  expires_at: isoInDays(-20),
  status: "gated_access",
});

function setState(state: {
  cloud: boolean;
  /** An Error stands for a billing read that failed. */
  billing: BillingInformation | SubscriptionStatus | Error;
  license?: LicenseStatus;
}) {
  const billingFailed = state.billing instanceof Error;
  mockFlags.cloud = state.cloud;
  mockUseBillingInformation.mockReturnValue({
    data: billingFailed ? undefined : state.billing,
    isLoading: false,
    error: billingFailed ? state.billing : undefined,
    refresh: jest.fn().mockResolvedValue(undefined),
  });
  mockUseLicense.mockReturnValue({
    data: state.license,
    isLoading: false,
    error: undefined,
    refresh: jest.fn().mockResolvedValue(undefined),
  });
}

function expectNoCheckout() {
  expect(screen.queryByText("Renew Plan")).not.toBeInTheDocument();
  expect(screen.queryByText("Continue to Payment")).not.toBeInTheDocument();
  expect(screen.queryByText(/Business/)).not.toBeInTheDocument();
}

describe("BillingPage states", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("offers an unlicensed self-hosted instance only Enterprise through sales", () => {
    setState({
      cloud: false,
      billing: { subscribed: false },
      license: NO_LICENSE,
    });

    render(<BillingPage />);

    expect(screen.getByLabelText("Enterprise plan card")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Contact Sales" })).toHaveAttribute(
      "href",
      CONTACT_SALES_URL
    );
    expect(
      screen.getByText("Role Based Access Control (RBAC)")
    ).toBeInTheDocument();
    expect(screen.getByText("SCIM / Group Sync")).toBeInTheDocument();
    expect(screen.getByText("Activate License Key")).toBeInTheDocument();
    expectNoCheckout();
  });

  // The control plane reports a cancelled, past due or unpaid subscription as
  // no subscription, and refuses the checkout of a tenant that never paid.
  it("lets a cloud tenant with no live subscription renew by card or reach sales", async () => {
    const user = setupUser();
    setState({ cloud: true, billing: { subscribed: false } });
    mockCreateCheckoutSession.mockRejectedValue(
      new Error("Contact sales to get a license.")
    );
    const consoleError = jest
      .spyOn(console, "error")
      .mockImplementation(() => {});
    const toastError = jest.spyOn(toast, "error").mockReturnValue("toast-id");

    render(<BillingPage />);

    expect(screen.getByRole("link", { name: "Contact Sales" })).toHaveAttribute(
      "href",
      CONTACT_SALES_URL
    );
    expect(screen.queryByText("Activate License Key")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Renew Plan" }));

    expect(mockCreateCheckoutSession).toHaveBeenCalledWith();
    expect(toastError).toHaveBeenCalledWith("Contact sales to get a license.");
    consoleError.mockRestore();
    toastError.mockRestore();
  });

  it("gives a cloud trial its end date and sales, with no way to pay", () => {
    setState({
      cloud: true,
      billing: makeBilling({
        status: BillingStatus.TRIALING,
        trial_end: isoInDays(5),
        payment_method_enabled: false,
      }),
    });

    render(<BillingPage />);

    expect(screen.getByText("Enterprise Plan")).toBeInTheDocument();
    expect(screen.getByText(/^Trial ends on /)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Contact Sales" })).toHaveAttribute(
      "href",
      CONTACT_SALES_URL
    );
    expect(screen.queryByText("Upgrade now")).not.toBeInTheDocument();
    expect(screen.queryByText("Manage Plan")).not.toBeInTheDocument();
    expect(screen.queryByText("Update Seats")).not.toBeInTheDocument();
    expectNoCheckout();
  });

  it("lets a cloud trial with a saved card reach the portal, and still sells through sales", () => {
    setState({
      cloud: true,
      billing: makeBilling({
        status: BillingStatus.TRIALING,
        trial_end: isoInDays(5),
        payment_method_enabled: true,
      }),
    });

    render(<BillingPage />);

    expect(screen.getByText("Manage Plan")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Contact Sales" })).toHaveAttribute(
      "href",
      CONTACT_SALES_URL
    );
    expect(screen.queryByText("Update Seats")).not.toBeInTheDocument();
    expectNoCheckout();
  });

  it("keeps Manage Plan and Update Seats for a cloud subscriber, labelled Enterprise", () => {
    setState({ cloud: true, billing: makeBilling() });

    render(<BillingPage />);

    expect(screen.getByText("Enterprise Plan")).toBeInTheDocument();
    expect(screen.getByText("Manage Plan")).toBeInTheDocument();
    expect(screen.getByText("Update Seats")).toBeInTheDocument();
    expectNoCheckout();
  });

  it("shows a subscriber Enterprise as the current plan", async () => {
    const user = setupUser();
    setState({ cloud: true, billing: makeBilling() });

    render(<BillingPage />);
    await user.click(screen.getByText("View Plan Details"));

    expect(screen.getByText("Your Current Plan")).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "Contact Sales" })
    ).not.toBeInTheDocument();
    expectNoCheckout();
  });

  it("keeps Manage Plan, Update Seats and Sync License for a Stripe-licensed instance", () => {
    setState({ cloud: false, billing: makeBilling(), license: makeLicense() });

    render(<BillingPage />);

    expect(screen.getByText("Enterprise Plan")).toBeInTheDocument();
    expect(screen.getByText("Manage Plan")).toBeInTheDocument();
    expect(screen.getByText("Update Seats")).toBeInTheDocument();
    expect(screen.getByText("Sync License")).toBeInTheDocument();
    expectNoCheckout();
  });

  it("lets a lapsed Stripe-licensed instance renew with its last seats and period", async () => {
    const user = setupUser();
    setState({
      cloud: false,
      billing: makeBilling({ status: BillingStatus.CANCELLED }),
      license: LAPSED_STRIPE_LICENSE,
    });
    mockCreateCheckoutSession.mockRejectedValue(
      new Error("Subscription ended more than 14 days ago")
    );
    const consoleError = jest
      .spyOn(console, "error")
      .mockImplementation(() => {});

    render(<BillingPage />);
    await user.click(screen.getByText("Renew Plan"));

    expect(screen.getByText("Renew Enterprise Plan")).toBeInTheDocument();
    expect(screen.queryByText(/free trial/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/\$/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Business/)).not.toBeInTheDocument();

    await user.click(screen.getByText("Continue to Payment"));

    expect(mockCreateCheckoutSession).toHaveBeenCalledWith({
      billing_period: "monthly",
      seats: 12,
      email: "admin@example.com",
    });
    expect(
      await screen.findByText("Subscription ended more than 14 days ago")
    ).toBeInTheDocument();
    expect(consoleError).toHaveBeenCalledWith(
      "Error creating checkout session:",
      expect.any(Error)
    );
  });

  it("offers no renewal while Stripe still runs the subscription", () => {
    setState({
      cloud: false,
      billing: makeBilling({ status: BillingStatus.PAST_DUE }),
      license: LAPSED_STRIPE_LICENSE,
    });

    render(<BillingPage />);

    expect(screen.getByText("Manage Plan")).toBeInTheDocument();
    expectNoCheckout();
  });

  it("offers Connect to Stripe, not renewal, when Stripe is unreachable", () => {
    setState({
      cloud: false,
      billing: new Error("Stripe connection temporarily disabled"),
      license: LAPSED_STRIPE_LICENSE,
    });

    render(<BillingPage />);

    expect(screen.getByText("Connect to Stripe")).toBeInTheDocument();
    expectNoCheckout();
  });

  it("hides renewal while the grace sync looks for a renewed license", async () => {
    let finishSync: (value: { success: boolean }) => void = () => {};
    mockClaimLicense.mockReturnValue(
      new Promise<{ success: boolean }>((resolve) => {
        finishSync = resolve;
      })
    );
    setState({
      cloud: false,
      billing: makeBilling({ status: BillingStatus.CANCELLED }),
      license: makeLicense({
        expires_at: isoInDays(-2),
        status: "grace_period",
        expiry_warning_stage: "grace",
      }),
    });

    render(<BillingPage />);

    expect(
      await screen.findByText("Checking for a renewed license…")
    ).toBeInTheDocument();
    expectNoCheckout();

    await act(async () => finishSync({ success: true }));

    expect(await screen.findByText("Renew Plan")).toBeInTheDocument();
  });

  it("offers no renewal for a lapsed license that sales issued", () => {
    setState({
      cloud: false,
      billing: { subscribed: false },
      license: { ...LAPSED_STRIPE_LICENSE, source: "manual_upload" },
    });

    render(<BillingPage />);

    expect(screen.getByText("Enterprise Plan")).toBeInTheDocument();
    expectNoCheckout();
  });

  it("sends a cloud trial that ended unpaid to sales, with no plan or seat change", () => {
    setState({
      cloud: true,
      billing: makeBilling({
        status: BillingStatus.CANCELLED,
        trial_end: isoInDays(-3),
        current_period_end: isoInDays(-3),
        payment_method_enabled: false,
      }),
    });

    render(<BillingPage />);

    expect(screen.getByRole("link", { name: "Contact Sales" })).toHaveAttribute(
      "href",
      CONTACT_SALES_URL
    );
    expect(screen.queryByText("Manage Plan")).not.toBeInTheDocument();
    expect(screen.queryByText("Update Seats")).not.toBeInTheDocument();
    expectNoCheckout();
  });

  it.each([
    ["has no end date", null],
    ["is past its end date", isoInDays(-1)],
  ])("promises a cloud trial that %s no payment", (_case, trialEnd) => {
    setState({
      cloud: true,
      billing: makeBilling({
        status: BillingStatus.TRIALING,
        trial_end: trialEnd,
        current_period_end: trialEnd,
        payment_method_enabled: false,
      }),
    });

    render(<BillingPage />);

    expect(screen.getByText("Free trial")).toBeInTheDocument();
    expect(screen.queryByText(/Next payment/)).not.toBeInTheDocument();
  });

  it("locks the seat count while a self-hosted license is expired", () => {
    setState({
      cloud: false,
      billing: makeBilling({ status: BillingStatus.CANCELLED }),
      license: LAPSED_STRIPE_LICENSE,
    });

    render(<BillingPage />);

    expect(screen.getByText("Renew Plan")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Update Seats" })).toBeDisabled();
  });

  it("hides renewal while a purchased license is still activating", async () => {
    mockClaimLicense.mockReturnValue(new Promise(() => {}));
    sessionStorage.setItem(
      "billing_license_activating_until",
      String(Date.now() + 60_000)
    );
    setState({
      cloud: false,
      billing: makeBilling({ status: BillingStatus.CANCELLED }),
      license: LAPSED_STRIPE_LICENSE,
    });

    render(<BillingPage />);

    expect(
      await screen.findByText("Your license is still activating")
    ).toBeInTheDocument();
    expectNoCheckout();
    sessionStorage.clear();
  });

  it("shows no expiry banner when the server says the license is active", () => {
    setState({
      cloud: false,
      billing: makeBilling(),
      // A browser clock that runs ahead reads this date as past.
      license: makeLicense({ status: "active", expires_at: isoInDays(-1) }),
    });

    render(<BillingPage />);

    expect(screen.getByText("Manage Plan")).toBeInTheDocument();
    expect(screen.queryByText(/expired/i)).not.toBeInTheDocument();
  });
});
