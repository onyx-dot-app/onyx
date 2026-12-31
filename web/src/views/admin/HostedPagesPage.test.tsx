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

const mockReplace = jest.fn();

jest.mock("next/navigation", () => {
  const { nextNavigationMock } = jest.requireActual<
    typeof import("@tests/setup/mocks/nextNavigation")
  >("@tests/setup/mocks/nextNavigation");
  return {
    ...nextNavigationMock,
    useRouter: () => ({
      ...nextNavigationMock.useRouter(),
      replace: mockReplace,
    }),
    usePathname: () => "/admin/artifacts",
  };
});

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
  integrations: ["GitHub", "Linear"],
  shares: { users: [], groups: [] },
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
  integrations: [],
  shares: { users: [], groups: [] },
};

const SHARED: AdminHostedPage = {
  ...DASHBOARD,
  shares: {
    users: [
      { user_id: "ben-id", email: "ben@example.com", role: "VIEWER" },
      { user_id: "cara-id", email: "cara@example.com", role: "VIEWER" },
    ],
    groups: [{ group_id: 7, name: "Sales", role: "VIEWER" }],
  },
};
const SHARES_OF_DASHBOARD = `${LIST}/${DASHBOARD.artifact_id}/shares`;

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

  describe("a click on a row", () => {
    afterEach(() => {
      delete settings.hosted_pages_enabled;
      mockReplace.mockClear();
      // A navigation writes the URL before the router has it.
      window.history.replaceState(null, "", "/");
    });

    test("opens the artifact of that row", async () => {
      settings.hosted_pages_enabled = true;
      fetchMock.mockResolvedValueOnce(list([DASHBOARD, NOTES]));
      const user = setupUser();
      render(<HostedPagesPage />);

      await user.click(await screen.findByText("ana@example.com"));
      expect(mockReplace.mock.calls.map(([href]) => href)).toEqual([
        `/artifacts/${DASHBOARD.artifact_id}`,
      ]);
      // The row is a control with a name for a screen reader.
      expect(
        screen.getByRole("row", { name: "Open Sales dashboard" })
      ).toBeVisible();
    });

    test("opens nothing while artifacts are off", async () => {
      fetchMock.mockResolvedValueOnce(list([DASHBOARD]));
      const user = setupUser();
      render(<HostedPagesPage />);

      await user.click(await screen.findByText("ana@example.com"));
      expect(mockReplace).not.toHaveBeenCalled();
    });

    test("a press on a control of the row opens nothing", async () => {
      settings.hosted_pages_enabled = true;
      fetchMock.mockResolvedValueOnce(list([DASHBOARD]));
      const user = setupUser();
      render(<HostedPagesPage />);

      await user.click(
        await screen.findByRole("button", { name: "Delete Sales dashboard" })
      );
      expect(mockReplace).not.toHaveBeenCalled();
    });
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
      delete settings.hosted_page_data_requests_enabled;
    });

    const enabled = () => screen.getByRole("switch", { name: /^Artifacts / });
    const dataRequests = () =>
      screen.queryByRole("switch", { name: /^Data Requests / });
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
      expect(dataRequests()).toBeNull();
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

    test("Data Requests is on until an admin turns it off", async () => {
      settings.hosted_pages_enabled = true;
      const user = setupUser();
      render(<HostedPagesPage />);

      expect(dataRequests()).toBeChecked();
      await user.click(dataRequests()!);
      await waitFor(() =>
        expect(fetchMock).toHaveBeenCalledWith(
          SETTINGS,
          saveOf({ hosted_page_data_requests_enabled: false })
        )
      );
    });

    test("shows Data Requests off when the setting is off", async () => {
      settings.hosted_pages_enabled = true;
      settings.hosted_page_data_requests_enabled = false;
      render(<HostedPagesPage />);
      expect(dataRequests()).not.toBeChecked();
      await screen.findByText("Sales dashboard");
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

  test("shows the integrations that each page reads and its last publish", async () => {
    fetchMock.mockResolvedValueOnce(list([DASHBOARD, NOTES]));
    render(<HostedPagesPage />);

    const dashboard = await rowOf("Sales dashboard");
    expect(dashboard.getByText("GitHub and Linear")).toBeVisible();
    expect((await rowOf("notes.html")).getByText("Nothing")).toBeVisible();
    for (const header of ["Reads", "Last Published"])
      expect(screen.getByRole("columnheader", { name: header })).toBeVisible();
  });

  const USERS = "/api/users?include_api_keys=false";
  const PEOPLE = [
    { id: "ana-id", email: "ana@example.com" },
    { id: "ben-id", email: "ben@example.com" },
  ];

  /** Opens the hand-over dialog of the dashboard and picks its new owner. */
  async function pickNewOwner(user: ReturnType<typeof setupUser>) {
    fetchMock.mockResolvedValueOnce(list([DASHBOARD]));
    // GET /api/users
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify(PEOPLE)));
    render(<HostedPagesPage />);
    await user.click(
      await screen.findByRole("button", { name: "Hand over Sales dashboard" })
    );
    const dialog = within(await screen.findByRole("dialog"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(USERS));
    await user.click(dialog.getByRole("combobox", { name: "New Owner" }));
    return dialog;
  }

  test("a hand-over says what it does and waits for a new owner", async () => {
    const user = setupUser();
    const dialog = await pickNewOwner(user);

    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Hand Sales dashboard of ana@example.com to a new owner. The current owner loses the artifact. The artifact moves to the new owner with its link, versions, shares and saved data. The automations of the current owner for this artifact pause."
    );
    expect(dialog.getByRole("button", { name: "Hand Over" })).toBeDisabled();
    // The owner is no choice.
    const owner = await screen.findByRole("option", {
      name: /ana@example\.com/,
    });
    expect(owner).toHaveAttribute("aria-disabled", "true");
    expect(owner).toHaveTextContent("Current owner");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  test("hands a page to the user that the admin picks", async () => {
    const success = jest.spyOn(toast, "success");
    const user = setupUser();
    const dialog = await pickNewOwner(user);
    await user.click(
      await screen.findByRole("option", { name: /ben@example\.com/ })
    );

    // PUT /api/chat/admin/pages/{id}/owner
    fetchMock.mockResolvedValueOnce(new Response("null"));
    fetchMock.mockResolvedValueOnce(
      list([{ ...DASHBOARD, owner_email: "ben@example.com" }])
    );
    await user.click(dialog.getByRole("button", { name: "Hand Over" }));

    await waitFor(() =>
      expect(success).toHaveBeenCalledWith(
        "Handed Sales dashboard to ben@example.com."
      )
    );
    expect(fetchMock).toHaveBeenCalledWith(
      `${LIST}/${DASHBOARD.artifact_id}/owner`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_id: "ben-id" }),
      }
    );
    expect(
      (await rowOf("Sales dashboard")).getByText("ben@example.com")
    ).toBeVisible();
  });

  test("typed text that is no pick hands nothing over", async () => {
    const user = setupUser();
    const dialog = await pickNewOwner(user);
    await user.click(
      await screen.findByRole("option", { name: /ben@example\.com/ })
    );
    expect(dialog.getByRole("button", { name: "Hand Over" })).toBeEnabled();
    await user.type(dialog.getByRole("combobox", { name: "New Owner" }), "x");
    expect(dialog.getByRole("button", { name: "Hand Over" })).toBeDisabled();
  });

  test("a hand-over that the server refuses says why and reads the list again", async () => {
    const error = jest.spyOn(toast, "error");
    const user = setupUser();
    const dialog = await pickNewOwner(user);
    await user.click(
      await screen.findByRole("option", { name: /ben@example\.com/ })
    );

    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          detail: "Only an active user who can use Onyx can own an artifact.",
        }),
        { status: 400 }
      )
    );
    fetchMock.mockResolvedValueOnce(list([DASHBOARD]));
    await user.click(dialog.getByRole("button", { name: "Hand Over" }));

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "Only an active user who can use Onyx can own an artifact."
      )
    );
    expect(
      (await rowOf("Sales dashboard")).getByText("ana@example.com")
    ).toBeVisible();
  });

  test("says so when no page is hosted", async () => {
    fetchMock.mockResolvedValueOnce(list([]));
    render(<HostedPagesPage />);

    expect(await screen.findByText(/^No artifacts yet/)).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
  });

  // Opens the menu of the page's shares and picks one, which asks to remove it.
  async function askToRemove(share: string) {
    const user = setupUser();
    const row = await rowOf("Sales dashboard");
    await user.click(row.getByRole("button", { name: "ben@example.com" }));
    await user.click(await screen.findByRole("menuitem", { name: share }));
    return within(await screen.findByRole("dialog"));
  }

  test("shows who each page is shared with, a group by its name", async () => {
    fetchMock.mockResolvedValueOnce(list([SHARED, NOTES]));
    const user = setupUser();
    render(<HostedPagesPage />);

    expect((await rowOf("notes.html")).getByText("Not shared")).toBeVisible();
    expect(
      screen.getByRole("columnheader", { name: "Shared With" })
    ).toBeVisible();
    // The first share by name, and the count of the others, which opens
    // the same list.
    const dashboard = await rowOf("Sales dashboard");
    expect(
      dashboard.getByRole("button", { name: "ben@example.com" })
    ).toBeVisible();
    await user.click(dashboard.getByRole("button", { name: "+2" }));
    await screen.findByRole("menuitem", { name: "Sales" });
    expect(
      screen.getAllByRole("menuitem").map((item) => item.textContent)
    ).toEqual(["ben@example.com", "cara@example.com", "Sales"]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  test("a page with one share names it alone", async () => {
    fetchMock.mockResolvedValueOnce(
      list([{ ...SHARED, shares: { users: [], groups: SHARED.shares.groups } }])
    );
    render(<HostedPagesPage />);

    const dashboard = await rowOf("Sales dashboard");
    expect(dashboard.getByRole("button", { name: "Sales" })).toBeVisible();
    expect(dashboard.queryByRole("button", { name: /^\+/ })).toBeNull();
  });

  test("removes a user's share after the admin confirms", async () => {
    fetchMock.mockResolvedValueOnce(list([SHARED]));
    const success = jest.spyOn(toast, "success");
    render(<HostedPagesPage />);

    const dialog = await askToRemove("ben@example.com");
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Stop sharing Sales dashboard of ana@example.com with ben@example.com?"
    );
    expect(fetchMock).toHaveBeenCalledTimes(1);

    fetchMock.mockResolvedValueOnce(new Response("null"));
    fetchMock.mockResolvedValueOnce(
      list([
        {
          ...SHARED,
          shares: { ...SHARED.shares, users: SHARED.shares.users.slice(1) },
        },
      ])
    );
    await setupUser().click(dialog.getByRole("button", { name: "Remove" }));

    const dashboard = await rowOf("Sales dashboard");
    expect(
      await dashboard.findByRole("button", { name: "cara@example.com" })
    ).toBeVisible();
    expect(dashboard.getByRole("button", { name: "+1" })).toBeVisible();
    expect(fetchMock).toHaveBeenCalledWith(
      `${SHARES_OF_DASHBOARD}/users/ben-id`,
      { method: "DELETE" }
    );
    expect(success).toHaveBeenCalledWith("Share removed.", {
      description: "Sales dashboard is no longer shared with ben@example.com.",
    });
  });

  test("removes a group's share, which it names as a group", async () => {
    fetchMock.mockResolvedValueOnce(list([SHARED]));
    render(<HostedPagesPage />);

    const dialog = await askToRemove("Sales");
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Stop sharing Sales dashboard of ana@example.com with the group Sales?"
    );
    fetchMock.mockResolvedValueOnce(new Response("null"));
    fetchMock.mockResolvedValueOnce(list([SHARED]));
    await setupUser().click(dialog.getByRole("button", { name: "Remove" }));

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        `${SHARES_OF_DASHBOARD}/groups/7`,
        { method: "DELETE" }
      )
    );
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
  });

  test("keeps the share when the admin cancels", async () => {
    fetchMock.mockResolvedValueOnce(list([SHARED]));
    render(<HostedPagesPage />);

    const dialog = await askToRemove("ben@example.com");
    await setupUser().click(dialog.getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  test("a share removal that the server refuses says why and reads the list again", async () => {
    fetchMock.mockResolvedValueOnce(list([SHARED]));
    const error = jest.spyOn(toast, "error");
    render(<HostedPagesPage />);

    const dialog = await askToRemove("ben@example.com");
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "Share not found" }), {
        status: 404,
      })
    );
    fetchMock.mockResolvedValueOnce(list([DASHBOARD]));
    await setupUser().click(dialog.getByRole("button", { name: "Remove" }));

    await waitFor(() => expect(error).toHaveBeenCalledWith("Share not found"));
    expect(
      await (await rowOf("Sales dashboard")).findByText("Not shared")
    ).toBeVisible();
  });
});
