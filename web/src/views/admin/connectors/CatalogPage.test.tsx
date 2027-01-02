import { render, screen, setupUser } from "@tests/setup/test-utils";
import CatalogPage from "@/views/admin/connectors/CatalogPage";

const mockGo = jest.fn();
let mockAtCap = true;
let mockSearchParams = new URLSearchParams();
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({
    ...jest
      .requireActual<typeof import("@opal/navigation")>("@opal/navigation")
      .useNavigation(),
    go: mockGo,
  }),
  useSearchParams: () => mockSearchParams,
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
    caps: { connectors: { used: mockAtCap ? 5 : 0, limit: 5 } },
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
    render(<CatalogPage />);
    const buttons = screen.getAllByRole("button", { name: "Connect Slack" });
    for (const button of buttons) expect(button).toBeEnabled();
  });
});

describe("CatalogPage opened from the playground's onboarding", () => {
  afterEach(() => {
    mockSearchParams = new URLSearchParams();
    mockGo.mockReset();
  });

  it("sends the way back on to the add page", async () => {
    mockSearchParams = new URLSearchParams({ return_to: "/app" });
    const user = setupUser();
    render(<CatalogPage />);

    await user.click(
      screen.getAllByRole("button", { name: "Connect Slack" })[0]!
    );

    expect(mockGo).toHaveBeenCalledWith(
      "/admin/connectors/slack?return_to=%2Fapp"
    );
  });
});

afterEach(() => {
  mockAtCap = true;
  mockGo.mockReset();
});

test("Jira Service Management opens its own setup page", async () => {
  mockAtCap = false;
  const user = setupUser();
  render(<CatalogPage />);
  await user.click(
    screen.getAllByRole("button", {
      name: "Connect Jira Service Management",
    })[0]!
  );
  expect(mockGo).toHaveBeenCalledWith(
    "/admin/connectors/jira_service_management"
  );
});
