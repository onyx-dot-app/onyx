import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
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
    jest.spyOn(global, "fetch").mockImplementation(async (input, init) => {
      if (input === "/api/admin/settings" && init?.method === "PATCH") {
        return new Response(null, { status: 204 });
      }
      if (
        input === "/api/admin/default-assistant" &&
        init?.method === "PATCH"
      ) {
        return new Response(null, { status: 204 });
      }
      let data: unknown;
      switch (input) {
        case SWR_KEYS.defaultAssistantConfig:
          data = {
            tool_ids: [],
            system_prompt: "Custom prompt",
            default_system_prompt: "Built-in prompt",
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

  test("restoring the default clears the saved prompt override", async () => {
    const user = setupUser();
    render(<ChatPreferencesPage />);
    await user.click(screen.getByText("Modify Prompt"));
    await screen.findByDisplayValue("Custom prompt");
    const dialog = within(screen.getByRole("dialog"));
    await user.click(dialog.getByLabelText("Restore default"));
    expect(screen.getByDisplayValue("Built-in prompt")).toBeInTheDocument();
    await user.click(dialog.getByText("Save"));
    await waitFor(() =>
      expect(global.fetch).toHaveBeenCalledWith(
        "/api/admin/default-assistant",
        expect.objectContaining({
          body: JSON.stringify({ system_prompt: null }),
        })
      )
    );
  });

  test("places Browser and Memory after the Actions & Tools heading", async () => {
    render(<ChatPreferencesPage />);

    expect(screen.getByDisplayValue("Example team")).toBeInTheDocument();
    const ordered = [
      "Default Language",
      "Multi-Model Generation",
      "Search Mode",
      "Auto-Detect Search Filters",
      "Team Name",
      "Actions & Tools",
      "Browser",
      "Use the User's Chrome",
      "Memory",
    ].map((text) => screen.getByText(text));
    ordered.slice(1).forEach((node, i) => {
      expect(
        ordered[i]!.compareDocumentPosition(node) &
          Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy();
    });
    expect(screen.queryByText("Reasoning Control")).not.toBeInTheDocument();
    expect(screen.queryByText("Temperature Control")).not.toBeInTheDocument();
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

  describe("the Hosted Pages card", () => {
    afterEach(() => {
      delete settings.hosted_pages_enabled;
      delete settings.hosted_page_retention_days;
      delete settings.hosted_page_data_requests_enabled;
    });

    const dataRequests = () =>
      screen.queryByRole("switch", { name: /^Data Requests / });

    const period = () =>
      screen.queryByRole("combobox", { name: "Keep Unused Pages For" });

    // The page's own reads end after the first render.
    const pageLoads = () =>
      waitFor(() =>
        expect(global.fetch).toHaveBeenCalledWith(
          SWR_KEYS.defaultAssistantConfig
        )
      );

    test("offers no period while hosted pages are off", async () => {
      render(<ChatPreferencesPage />);
      expect(
        screen.getByRole("switch", { name: /^Hosted Pages / })
      ).toBeVisible();
      expect(period()).toBeNull();
      await pageLoads();
    });

    test.each([true, false])(
      "links to the list of every hosted page, with the setting %s",
      async (enabled) => {
        settings.hosted_pages_enabled = enabled;
        render(<ChatPreferencesPage />);
        expect(
          screen.getByRole("link", { name: "View Pages" })
        ).toHaveAttribute("href", "/admin/chat-preferences/hosted-pages");
        await pageLoads();
      }
    );

    test("offers no Data Requests switch while hosted pages are off", async () => {
      render(<ChatPreferencesPage />);
      expect(dataRequests()).toBeNull();
      await pageLoads();
    });

    test("Data Requests is on until an admin turns it off", async () => {
      settings.hosted_pages_enabled = true;
      const user = setupUser();
      render(<ChatPreferencesPage />);

      expect(dataRequests()).toBeChecked();
      await user.click(dataRequests()!);
      await waitFor(() =>
        expect(global.fetch).toHaveBeenCalledWith("/api/admin/settings", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ hosted_page_data_requests_enabled: false }),
        })
      );
    });

    test("shows Data Requests off when the setting is off", async () => {
      settings.hosted_pages_enabled = true;
      settings.hosted_page_data_requests_enabled = false;
      render(<ChatPreferencesPage />);
      expect(dataRequests()).not.toBeChecked();
      await pageLoads();
    });

    test("shows the period while hosted pages are on", async () => {
      settings.hosted_pages_enabled = true;
      render(<ChatPreferencesPage />);
      expect(period()).toHaveValue("90 days");
      await pageLoads();
    });

    test("saves a period that the admin selects", async () => {
      settings.hosted_pages_enabled = true;
      const user = setupUser();
      render(<ChatPreferencesPage />);

      await user.click(period()!);
      await user.click(await screen.findByRole("option", { name: "30 days" }));

      await waitFor(() =>
        expect(global.fetch).toHaveBeenCalledWith("/api/admin/settings", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ hosted_page_retention_days: 30 }),
        })
      );
    });

    test("a second pick of the saved period saves nothing", async () => {
      settings.hosted_pages_enabled = true;
      settings.hosted_page_retention_days = 60;
      const user = setupUser();
      render(<ChatPreferencesPage />);

      await user.click(period()!);
      await user.click(await screen.findByRole("option", { name: "60 days" }));

      expect(period()).toHaveValue("60 days");
      expect(global.fetch).not.toHaveBeenCalledWith(
        "/api/admin/settings",
        expect.anything()
      );
      await pageLoads();
    });

    test("shows a period that is not one of the choices", async () => {
      settings.hosted_pages_enabled = true;
      settings.hosted_page_retention_days = 45;
      const user = setupUser();
      render(<ChatPreferencesPage />);

      expect(period()).toHaveValue("45 days");
      await user.click(period()!);
      expect(
        (await screen.findAllByRole("option")).map(
          (option) => option.textContent
        )
      ).toEqual([
        "30 days",
        "45 days",
        "60 days",
        "90 days",
        "180 days",
        "365 days",
      ]);
    });
  });

  test.each([[/^Memory /, "memory_enabled"]])(
    "the %s switch turns its feature off for everyone",
    async (name, field) => {
      const user = setupUser();
      render(<ChatPreferencesPage />);

      await user.click(screen.getByRole("switch", { name }));

      await waitFor(() =>
        expect(global.fetch).toHaveBeenCalledWith("/api/admin/settings", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ [field]: false }),
        })
      );
    }
  );
});
