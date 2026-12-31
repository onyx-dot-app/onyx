import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import type { AdminHostedPage } from "@onyx-ai/shared/api";
import { toast } from "@opal/layouts";
import {
  ApplicationStatus,
  QueryHistoryType,
  type AppSettings,
} from "@/lib/settings/types";
import HostedPagesPage from "@/views/admin/HostedPagesPage";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/admin/artifacts",
}));

jest.mock("@/lib/adminNavLabels", () => ({
  useAdminRouteTitle: () => () => "Artifacts",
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
  enterprise: null,
  appName: "Onyx",
  logoUrl: null,
  vectorDbEnabled: false,
  isLoading: false,
  error: undefined,
};

const LIST = "/api/chat/admin/pages";
const DASHBOARD: AdminHostedPage = {
  artifact_id: "5b1d2c3e-0000-4000-8000-000000000001",
  name: "dashboard.html",
  title: "Sales dashboard",
  version: 3,
  owner_email: "ana@example.com",
  updated_at: "2026-12-20T10:00:00Z",
  hosted_at: "2026-12-01T10:00:00Z",
  last_opened_at: null,
  published_at: "2026-12-20T10:00:00Z",
};
const NOTES: AdminHostedPage = {
  artifact_id: "5b1d2c3e-0000-4000-8000-000000000002",
  name: "notes.html",
  title: null,
  version: 1,
  owner_email: "ben@example.com",
  updated_at: "2026-12-10T10:00:00Z",
  hosted_at: "2026-12-10T10:00:00Z",
  last_opened_at: "2026-12-27T10:00:00Z",
  published_at: "2026-12-10T10:00:00Z",
};

function list(items: AdminHostedPage[], total = items.length): Response {
  return new Response(JSON.stringify({ items, total_items: total }), {
    headers: { "Content-Type": "application/json" },
  });
}

describe("HostedPagesPage", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
  });

  afterEach(() => jest.restoreAllMocks());

  const rowOf = async (text: string) =>
    within((await screen.findByText(text)).closest("tr")!);

  test("lists the pages of every user with their owner", async () => {
    fetchMock.mockResolvedValueOnce(list([DASHBOARD, NOTES]));
    render(<HostedPagesPage />);

    const dashboard = await rowOf("Sales dashboard");
    expect(dashboard.getByText("dashboard.html")).toBeVisible();
    expect(dashboard.getByText("ana@example.com")).toBeVisible();
    expect(dashboard.getByText("Never")).toBeVisible();
    const notes = await rowOf("notes.html");
    expect(notes.getByText("ben@example.com")).toBeVisible();
    expect(notes.queryByText("Never")).toBeNull();
    expect(fetchMock).toHaveBeenCalledWith(`${LIST}?page_num=0&page_size=100`);
    expect(screen.getByRole("heading", { name: "Artifacts" })).toBeVisible();
    expect(screen.getByText("All Artifacts")).toBeVisible();
  });

  test("a list that cannot be read says so and keeps the settings", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "No" }), { status: 500 })
    );
    render(<HostedPagesPage />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not load the artifacts."
    );
    expect(screen.getByRole("switch", { name: /^Artifacts / })).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
  });

  describe("the settings", () => {
    const SETTINGS = "/api/admin/settings";

    beforeEach(() => {
      fetchMock.mockImplementation(async (input, init) =>
        input === SETTINGS && init?.method === "PATCH"
          ? new Response(null, { status: 204 })
          : list([DASHBOARD])
      );
    });

    afterEach(() => {
      delete settings.hosted_pages_enabled;
      delete settings.hosted_page_retention_days;
    });

    const enabled = () => screen.getByRole("switch", { name: /^Artifacts / });
    const period = () =>
      screen.queryByRole("combobox", { name: "Keep Unused Artifacts For" });
    const saveOf = (updates: Partial<AppSettings>) => ({
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updates),
    });

    test("while artifacts are off, offers the switch alone and still lists the artifacts", async () => {
      const user = setupUser();
      render(<HostedPagesPage />);

      expect(enabled()).not.toBeChecked();
      expect(period()).toBeNull();
      // An admin can still delete an artifact.
      expect(
        await screen.findByRole("button", { name: "Delete Sales dashboard" })
      ).toBeVisible();

      await user.click(enabled());
      await waitFor(() =>
        expect(fetchMock).toHaveBeenCalledWith(
          SETTINGS,
          saveOf({ hosted_pages_enabled: true })
        )
      );
    });

    test("the switch turns artifacts off", async () => {
      settings.hosted_pages_enabled = true;
      const user = setupUser();
      render(<HostedPagesPage />);

      expect(enabled()).toBeChecked();
      await user.click(enabled());
      await waitFor(() =>
        expect(fetchMock).toHaveBeenCalledWith(
          SETTINGS,
          saveOf({ hosted_pages_enabled: false })
        )
      );
    });

    test("a save that the server refuses says so", async () => {
      fetchMock.mockImplementation(async (input) =>
        input === SETTINGS
          ? new Response(JSON.stringify({ detail: "No" }), { status: 500 })
          : list([])
      );
      const error = jest.spyOn(toast, "error");
      const user = setupUser();
      render(<HostedPagesPage />);

      await user.click(enabled());
      await waitFor(() =>
        expect(error).toHaveBeenCalledWith("Failed to update settings")
      );
    });

    test("shows the period while artifacts are on", async () => {
      settings.hosted_pages_enabled = true;
      render(<HostedPagesPage />);
      expect(period()).toHaveValue("90 days");
      await screen.findByText("Sales dashboard");
    });

    test("saves a period that the admin selects", async () => {
      settings.hosted_pages_enabled = true;
      const user = setupUser();
      render(<HostedPagesPage />);

      await user.click(period()!);
      await user.click(await screen.findByRole("option", { name: "30 days" }));

      await waitFor(() =>
        expect(fetchMock).toHaveBeenCalledWith(
          SETTINGS,
          saveOf({ hosted_page_retention_days: 30 })
        )
      );
    });

    test("a second pick of the saved period saves nothing", async () => {
      settings.hosted_pages_enabled = true;
      settings.hosted_page_retention_days = 60;
      const user = setupUser();
      render(<HostedPagesPage />);

      await user.click(period()!);
      await user.click(await screen.findByRole("option", { name: "60 days" }));

      expect(period()).toHaveValue("60 days");
      expect(fetchMock).not.toHaveBeenCalledWith(SETTINGS, expect.anything());
      await screen.findByText("Sales dashboard");
    });

    test("shows a period that is not one of the choices", async () => {
      settings.hosted_pages_enabled = true;
      settings.hosted_page_retention_days = 45;
      const user = setupUser();
      render(<HostedPagesPage />);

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

  test("reads the list in batches and finds a page of a later batch", async () => {
    const first = Array.from({ length: 100 }, (_, index) => ({
      ...DASHBOARD,
      artifact_id: `artifact-${index}`,
      title: `Report ${index}`,
    }));
    fetchMock.mockResolvedValueOnce(list(first, 101));
    fetchMock.mockResolvedValueOnce(list([NOTES], 101));
    const user = setupUser();
    render(<HostedPagesPage />);

    await screen.findByText("Report 0");
    expect(fetchMock).toHaveBeenCalledWith(`${LIST}?page_num=1&page_size=100`);
    expect(screen.queryByText("notes.html")).toBeNull();
    await user.type(
      screen.getByPlaceholderText("Search artifacts or owners..."),
      "ben@"
    );
    expect(await screen.findByText("notes.html")).toBeVisible();
    expect(screen.queryByText("Report 0")).toBeNull();
  });

  test("the search reads the page, the file name and the owner only", async () => {
    fetchMock.mockResolvedValueOnce(list([DASHBOARD, NOTES]));
    const user = setupUser();
    render(<HostedPagesPage />);
    await screen.findByText("Sales dashboard");
    const search = screen.getByPlaceholderText("Search artifacts or owners...");

    await user.type(search, "DASHBOARD.HTML");
    expect(screen.getByText("Sales dashboard")).toBeVisible();
    expect(screen.queryByText("notes.html")).toBeNull();

    // Every row has a date of 2026.
    await user.clear(search);
    await user.type(search, "2026");
    expect(await screen.findByText("No artifacts found")).toBeVisible();
    expect(screen.queryByText("Sales dashboard")).toBeNull();
  });

  test("deletes a page after the admin confirms", async () => {
    fetchMock.mockResolvedValueOnce(list([DASHBOARD, NOTES]));
    const success = jest.spyOn(toast, "success");
    const user = setupUser();
    render(<HostedPagesPage />);

    await user.click(
      await screen.findByRole("button", { name: "Delete Sales dashboard" })
    );
    const modal = await screen.findByRole("dialog");
    expect(modal).toHaveTextContent(
      "Delete Sales dashboard of ana@example.com?"
    );
    const dialog = within(modal);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    fetchMock.mockResolvedValueOnce(new Response("null"));
    fetchMock.mockResolvedValueOnce(list([NOTES]));
    await user.click(dialog.getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(screen.queryByText("Sales dashboard")).toBeNull()
    );
    expect(fetchMock).toHaveBeenCalledWith(`${LIST}/${DASHBOARD.artifact_id}`, {
      method: "DELETE",
    });
    expect(success).toHaveBeenCalledWith("Deleted Sales dashboard.");
    expect(screen.getByText("notes.html")).toBeVisible();
  });

  test("a delete that the server refuses says why and reads the list again", async () => {
    fetchMock.mockResolvedValueOnce(list([DASHBOARD]));
    const error = jest.spyOn(toast, "error");
    const user = setupUser();
    render(<HostedPagesPage />);

    await user.click(
      await screen.findByRole("button", { name: "Delete Sales dashboard" })
    );
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "Artifact not found" }), {
        status: 404,
      })
    );
    fetchMock.mockResolvedValueOnce(list([]));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Delete",
      })
    );

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith("Artifact not found")
    );
    expect(await screen.findByText(/^No artifacts yet/)).toBeVisible();
  });

  test("says so when no page is hosted", async () => {
    fetchMock.mockResolvedValueOnce(list([]));
    render(<HostedPagesPage />);

    expect(await screen.findByText(/^No artifacts yet/)).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
  });
});
