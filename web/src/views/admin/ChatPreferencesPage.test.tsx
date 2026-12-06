import {
  makeProvider,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import ChatPreferencesPage from "@/views/admin/ChatPreferencesPage";
import {
  ApplicationStatus,
  QueryHistoryType,
  type AppSettings,
} from "@/lib/settings/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { usePermissionAuthority } from "@/lib/permissions/hooks";

jest.mock("@/lib/permissions/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/permissions/hooks")>(
    "@/lib/permissions/hooks"
  ),
  usePermissionAuthority: jest.fn(),
}));

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ refresh: jest.fn() }),
  usePathname: () => "/admin/chat-preferences",
}));

jest.mock("@/lib/adminNavLabels", () => ({
  useAdminRouteTitle: () => () => "Chat Preferences",
}));

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => settings,
}));

const mockUseAdminLanguageModels = jest.fn();

jest.mock("@/lib/languageModels/hooks", () => ({
  useAdminLanguageModels: () => mockUseAdminLanguageModels(),
  useDecisionModel: () => ({
    model: null,
    providers: [],
    error: undefined,
    refetch: jest.fn(),
  }),
}));

const settings: AppSettings = {
  default_language: "en",
  anonymous_user_enabled: false,
  invite_only_enabled: false,
  notifications: [],
  needs_reindexing: false,
  gpu_enabled: false,
  application_status: ApplicationStatus.ACTIVE,
  auto_scroll: true,
  temperature_override_enabled: true,
  reasoning_override_enabled: true,
  query_history_type: QueryHistoryType.NORMAL,
  company_name: "Example team",
  enterprise: null,
  appName: "Onyx",
  logoUrl: null,
  vectorDbEnabled: false,
  isLoading: false,
  error: undefined,
};

describe("ChatPreferencesPage", () => {
  beforeEach(() => {
    jest
      .mocked(usePermissionAuthority)
      .mockReturnValue({ isGlobalHolder: true, isScopedManager: false });
    mockUseAdminLanguageModels.mockReset();
    mockUseAdminLanguageModels.mockReturnValue({
      llmProviders: [makeProvider({})],
      defaultChatNaming: null,
      defaultMemoryDreaming: null,
      defaultSearchSelection: null,
      modelPaging: undefined,
      refetch: jest.fn(),
      error: undefined,
    });
    jest.spyOn(global, "fetch").mockImplementation(async (input, init) => {
      if (input === "/api/admin/settings" && init?.method === "PATCH") {
        return new Response(null, { status: 204 });
      }
      let data: unknown;
      switch (input) {
        case SWR_KEYS.defaultAssistantConfig:
          data = {
            tool_ids: [],
            system_prompt: null,
            default_system_prompt: "",
          };
          break;
        case SWR_KEYS.connectorStatus:
        case SWR_KEYS.tools:
          data = [];
          break;
        default:
          throw new Error(`Unexpected request: ${String(input)}`);
      }
      return new Response(JSON.stringify(data), {
        headers: { "Content-Type": "application/json" },
      });
    });
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  test("groups chat settings before search settings and team context", async () => {
    render(<ChatPreferencesPage />);

    expect(screen.getByDisplayValue("Example team")).toBeInTheDocument();
    const ordered = [
      "Default Language",
      "Chat Naming Model",
      "Multi-Model Generation",
      "Search Mode",
      "Auto-Detect Search Filters",
      "Search Decision Model",
      "Team Name",
    ].map((text) => screen.getByText(text));
    ordered.slice(1).forEach((node, i) => {
      expect(
        ordered[i]!.compareDocumentPosition(node) &
          Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy();
    });
    expect(screen.queryByText("Reasoning Control")).not.toBeInTheDocument();
    expect(screen.queryByText("Temperature Control")).not.toBeInTheDocument();
    expect(mockUseAdminLanguageModels).toHaveBeenCalled();
    expect(screen.getAllByDisplayValue("Chat Default")).toHaveLength(3);
    expect(screen.queryByText("Fast Model")).not.toBeInTheDocument();
    await waitFor(() =>
      expect(global.fetch).toHaveBeenCalledWith(SWR_KEYS.defaultAssistantConfig)
    );
    expect(global.fetch).not.toHaveBeenCalledWith(
      SWR_KEYS.adminLlmProvidersPaged
    );
  });

  test("lists every connector source and explains the section", async () => {
    const fetchMock = jest.mocked(global.fetch);
    const baseFetch = fetchMock.getMockImplementation();
    fetchMock.mockImplementation(async (input, init) => {
      if (input === SWR_KEYS.connectorStatus) {
        const ccPairs = ["web", "github", "slack", "confluence", "notion"].map(
          (source) => ({ has_successful_run: true, source, status: "ACTIVE" })
        );
        return new Response(JSON.stringify(ccPairs), {
          headers: { "Content-Type": "application/json" },
        });
      }
      return baseFetch!(input, init);
    });

    render(<ChatPreferencesPage />);

    for (const name of ["Web", "GitHub", "Slack", "Confluence", "Notion"]) {
      expect(await screen.findByText(name)).toBeInTheDocument();
    }
    expect(
      screen.getByText(/Sources that Internal Search uses in chat/)
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /Manage connectors/ })
    ).toHaveAttribute("href", "/admin/indexing-status");
  });

  test("still saves a changed team name on blur", async () => {
    const user = setupUser();
    render(<ChatPreferencesPage />);

    const input = screen.getByDisplayValue("Example team");
    await user.clear(input);
    await user.type(input, "New team");
    await user.tab();

    await waitFor(() =>
      expect(global.fetch).toHaveBeenCalledWith("/api/admin/settings", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ company_name: "New team" }),
      })
    );
  });

  test("a switch saves only its own field", async () => {
    const user = setupUser();
    render(<ChatPreferencesPage />);

    await user.click(screen.getByRole("switch", { name: /^Browser / }));

    await waitFor(() =>
      expect(global.fetch).toHaveBeenCalledWith("/api/admin/settings", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ browser_enabled: false }),
      })
    );
  });
});
