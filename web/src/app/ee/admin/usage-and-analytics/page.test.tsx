import { render, screen } from "@tests/setup/test-utils";
import UsagePage from "@/app/ee/admin/usage-and-analytics/page";

let mockPlayground = false;
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ is_playground: mockPlayground }),
}));
jest.mock("@/views/admin/PerUserUsagePanel", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/views/admin/SystemUsagePanel", () => ({
  __esModule: true,
  default: () => null,
}));

describe("the Usage page", () => {
  test("says who pays on the playground", () => {
    mockPlayground = true;
    render(<UsagePage />);

    expect(
      screen.getByText("Onyx pays for the playground's models")
    ).toBeInTheDocument();
  });

  test("has no note elsewhere", () => {
    mockPlayground = false;
    render(<UsagePage />);

    expect(
      screen.queryByText("Onyx pays for the playground's models")
    ).not.toBeInTheDocument();
  });
});
