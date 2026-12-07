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
// The playground notice renders as Opal markdown. Under Jest, react-markdown's
// default export loads as a module object, so render the source text as is.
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
    // Its form links to the federated setup, which adds no connector, and
    // refuses an indexed connector itself.
    render(<CatalogPage />);
    const buttons = screen.getAllByRole("button", { name: "Connect Slack" });
    for (const button of buttons) expect(button).toBeEnabled();
  });
});
