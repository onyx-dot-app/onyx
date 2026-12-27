import { render, screen, waitFor } from "@tests/setup/test-utils";
import { SalesPanelProvider } from "@/lib/playground-sales/providers";

let mockParams = new URLSearchParams();
let mockIsAdmin = true;
let mockUserResolution = "resolved";
const mockGo = jest.fn();

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useSearchParams: () => mockParams,
  usePathname: () => "/admin/connectors",
  useNavigation: () => ({ go: mockGo }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({
    is_playground: true,
    playground_sales_email_enabled: true,
    isLoading: false,
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    isAdmin: mockIsAdmin,
    userResolution: mockUserResolution,
    user: { email: "sam@acme.com" },
  }),
}));

beforeEach(() => {
  mockGo.mockClear();
  mockIsAdmin = true;
  mockUserResolution = "resolved";
  mockParams = new URLSearchParams({
    "talk-to-sales": "deep-link",
    tab: "all",
  });
});

describe("sales panel deep link", () => {
  test("opens the panel for an admin and drops the parameter", async () => {
    render(<SalesPanelProvider>{null}</SalesPanelProvider>);

    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(mockGo).toHaveBeenCalledWith("/admin/connectors?tab=all", {
      replace: true,
      shallow: true,
    });
  });

  test("drops the parameter for a member without opening anything", async () => {
    mockIsAdmin = false;
    render(<SalesPanelProvider>{null}</SalesPanelProvider>);

    await waitFor(() => expect(mockGo).toHaveBeenCalled());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("keeps the parameter while /api/me is still retrying", () => {
    mockUserResolution = "loading";
    render(<SalesPanelProvider>{null}</SalesPanelProvider>);

    expect(mockGo).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("opens nothing until asked", () => {
    mockParams = new URLSearchParams();
    render(<SalesPanelProvider>{null}</SalesPanelProvider>);

    expect(mockGo).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
