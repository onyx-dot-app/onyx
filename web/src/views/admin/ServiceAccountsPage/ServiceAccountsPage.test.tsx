import { render, screen } from "@tests/setup/test-utils";
import { BillingStatus } from "@/lib/billing/types";
import ServiceAccountsPage from "@/views/admin/ServiceAccountsPage";

// Keep SWRConfig for the test providers; only the hook is stubbed.
jest.mock("swr", () => ({
  ...jest.requireActual("swr"),
  __esModule: true,
  default: () => ({ data: [], isLoading: false, error: undefined }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ isLoading: false, appName: "Onyx" }),
}));
jest.mock("@/hooks/useBillingInformation", () => ({
  useBillingInformation: () => ({
    data: {
      status: BillingStatus.TRIALING,
      trial_end: "2099-01-01T00:00:00Z",
      current_period_end: "2099-01-01T00:00:00Z",
    },
    isLoading: false,
  }),
}));

describe("ServiceAccountsPage", () => {
  it("lets a cloud trial workspace create service accounts", () => {
    render(<ServiceAccountsPage />);

    expect(
      screen.getByRole("button", { name: "New Service Account" })
    ).toBeEnabled();
    expect(screen.queryByText(/paid plan/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/trial accounts/i)).not.toBeInTheDocument();
  });
});
