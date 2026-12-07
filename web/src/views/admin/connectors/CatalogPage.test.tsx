import { render, screen } from "@tests/setup/test-utils";
import CatalogPage from "@/views/admin/connectors/CatalogPage";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ is_playground: true }),
}));
jest.mock("@/lib/adminNavLabels", () => ({
  useAdminRouteTitle: () => () => "Connectors",
}));
jest.mock("@/lib/connectors/hooks", () => ({
  useFederatedConnectors: () => ({ data: [] }),
}));
jest.mock("@/lib/playground/hooks", () => ({
  ...jest.requireActual("@/lib/playground/hooks"),
  usePlaygroundCaps: () => ({
    caps: { connectors: { used: 5, limit: 5 } },
    isLoading: false,
  }),
}));
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));

describe("CatalogPage at the playground's connector cap", () => {
  it("closes an indexed-only source", () => {
    render(<CatalogPage />);
    const buttons = screen.getAllByRole("button", {
      name: "Connect Confluence",
    });
    for (const button of buttons) expect(button).toBeDisabled();
  });

  it("keeps a source with a federated setup open", () => {
    render(<CatalogPage />);
    const buttons = screen.getAllByRole("button", { name: "Connect Slack" });
    for (const button of buttons) expect(button).toBeEnabled();
  });
});
