// Only an admin may start the Community downgrade from the lock page. A cloud
// tenant with no live subscription is offered a checkout, and the control
// plane refuses the ones that never paid.
import { render, screen, setupUser } from "@tests/setup/test-utils";
import { CONTACT_SALES_URL } from "@/lib/constants";
import {
  BillingStatus,
  type BillingInformation,
  type SubscriptionStatus,
} from "@/lib/billing/types";
import { ApplicationStatus } from "@/lib/settings/types";
import AccessRestrictedPage from "@/components/errorPages/AccessRestrictedPage";

const mockUseUser = jest.fn();
const mockUseBillingInformation = jest.fn();
const mockFlags = { cloud: false };

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ replace: jest.fn() }),
}));

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => mockUseUser(),
}));

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({
    application_status: ApplicationStatus.GATED_ACCESS,
    appName: "Onyx",
  }),
}));

jest.mock("@/hooks/useLicense", () => ({
  useLicense: () => ({ data: { has_license: true } }),
}));

jest.mock("@/hooks/useBillingInformation", () => ({
  useBillingInformation: (enabled: boolean) =>
    mockUseBillingInformation(enabled),
}));

jest.mock("@/lib/constants", () => ({
  ...jest.requireActual<typeof import("@/lib/constants")>("@/lib/constants"),
  get NEXT_PUBLIC_CLOUD_ENABLED() {
    return mockFlags.cloud;
  },
}));

const DAY_MS = 86_400_000;

function isoInDays(days: number): string {
  return new Date(Date.now() + days * DAY_MS).toISOString();
}

function makeBilling(
  overrides: Partial<BillingInformation>
): BillingInformation {
  return {
    tenant_id: "tenant_1",
    status: BillingStatus.CANCELLED,
    plan_type: null,
    seats: 10,
    billing_period: null,
    current_period_start: isoInDays(-40),
    current_period_end: isoInDays(-10),
    cancel_at_period_end: false,
    canceled_at: isoInDays(-10),
    trial_start: null,
    trial_end: null,
    payment_method_enabled: true,
    ...overrides,
  };
}

function setCloudBilling(
  data: BillingInformation | SubscriptionStatus | undefined
) {
  mockFlags.cloud = true;
  mockUseUser.mockReturnValue({ isAdmin: true });
  mockUseBillingInformation.mockReturnValue({ data, isLoading: false });
}

describe("AccessRestrictedPage", () => {
  beforeEach(() => {
    mockFlags.cloud = false;
    mockUseBillingInformation.mockReturnValue({
      data: undefined,
      isLoading: false,
    });
  });

  // The control plane reports a cancelled, past due or unpaid subscription as
  // no subscription at all.
  it("offers Resubscribe and sales to a cloud tenant with no live subscription", () => {
    setCloudBilling({ subscribed: false });

    render(<AccessRestrictedPage />);

    expect(screen.getByRole("button", { name: "Resubscribe" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Contact Sales" })).toHaveAttribute(
      "href",
      CONTACT_SALES_URL
    );
  });

  it("shows the reason when the server refuses to resubscribe", async () => {
    const user = setupUser();
    setCloudBilling({ subscribed: false });
    const fetchSpy = jest.spyOn(global, "fetch").mockResolvedValue({
      ok: false,
      status: 403,
      json: async () => ({ detail: "Contact sales to get a license." }),
    } as Response);
    const errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});

    render(<AccessRestrictedPage />);
    await user.click(screen.getByRole("button", { name: "Resubscribe" }));

    expect(
      await screen.findByText("Contact sales to get a license.")
    ).toBeVisible();
    fetchSpy.mockRestore();
    errorSpy.mockRestore();
  });

  it.each<[string, BillingInformation | SubscriptionStatus | undefined]>([
    [
      "it is in its trial",
      makeBilling({
        status: BillingStatus.TRIALING,
        trial_start: isoInDays(-10),
        trial_end: isoInDays(18),
        current_period_end: isoInDays(18),
        payment_method_enabled: false,
      }),
    ],
    ["billing cannot be read", undefined],
  ])("sends a cloud tenant to sales when %s", (_case, billing) => {
    setCloudBilling(billing);

    render(<AccessRestrictedPage />);

    expect(screen.getByRole("link", { name: "Contact Sales" })).toHaveAttribute(
      "href",
      CONTACT_SALES_URL
    );
    expect(
      screen.queryByRole("button", { name: "Resubscribe" })
    ).not.toBeInTheDocument();
  });

  it("tells a cloud member to ask an admin, and reads no billing for them", () => {
    setCloudBilling(
      makeBilling({ trial_start: isoInDays(-100), trial_end: isoInDays(-70) })
    );
    mockUseUser.mockReturnValue({ isAdmin: false });

    render(<AccessRestrictedPage />);

    expect(mockUseBillingInformation).toHaveBeenLastCalledWith(false);
    expect(
      screen.getByText(
        "Ask your workspace administrator to restore access to Onyx."
      )
    ).toBeVisible();
    expect(
      screen.queryByRole("link", { name: "Contact Sales" })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Resubscribe" })
    ).not.toBeInTheDocument();
  });

  it.each([
    [true, 1],
    [false, 0],
  ])("offers the downgrade when isAdmin is %s", (isAdmin, expectedCount) => {
    mockUseUser.mockReturnValue({ isAdmin });

    render(<AccessRestrictedPage />);

    expect(
      screen.queryAllByRole("button", { name: "Downgrade to Community" })
    ).toHaveLength(expectedCount);
    expect(screen.getByRole("button", { name: "Log out" })).toBeVisible();
  });
});
