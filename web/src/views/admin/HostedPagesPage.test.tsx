import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import type { AdminHostedPage } from "@onyx-ai/shared/api";
import { toast } from "@opal/layouts";
import HostedPagesPage from "@/views/admin/HostedPagesPage";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/admin/chat-preferences/hosted-pages",
}));

jest.mock("@/lib/adminNavLabels", () => ({
  useAdminRouteTitle: () => () => "Chat Preferences",
}));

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
  shares: { users: [], groups: [] },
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
    expect(
      screen.getByRole("link", { name: "Chat Preferences" })
    ).toHaveAttribute("href", "/admin/chat-preferences");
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
      screen.getByPlaceholderText("Search pages or owners..."),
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
    const search = screen.getByPlaceholderText("Search pages or owners...");

    await user.type(search, "DASHBOARD.HTML");
    expect(screen.getByText("Sales dashboard")).toBeVisible();
    expect(screen.queryByText("notes.html")).toBeNull();

    // Every row has a date of 2026.
    await user.clear(search);
    await user.type(search, "2026");
    expect(await screen.findByText("No pages found")).toBeVisible();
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
      new Response(JSON.stringify({ detail: "Page not found" }), {
        status: 404,
      })
    );
    fetchMock.mockResolvedValueOnce(list([]));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Delete",
      })
    );

    await waitFor(() => expect(error).toHaveBeenCalledWith("Page not found"));
    expect(await screen.findByText(/^No hosted pages yet/)).toBeVisible();
  });

  test("says so when no page is hosted", async () => {
    fetchMock.mockResolvedValueOnce(list([]));
    render(<HostedPagesPage />);

    expect(await screen.findByText(/^No hosted pages yet/)).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
  });
});
