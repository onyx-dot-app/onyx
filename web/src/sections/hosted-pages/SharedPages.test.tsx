import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import type { SharedHostedPage } from "@onyx-ai/shared/api";
import { DEFAULT_SETTINGS } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import SharedPages from "@/sections/hosted-pages/SharedPages";

const LIST = "/api/chat/shared-pages";
const DASHBOARD: SharedHostedPage = {
  artifact_id: "5b1d2c3e-0000-4000-8000-000000000001",
  name: "dashboard.html",
  title: "Sales dashboard",
  owner_email: "ana@example.com",
  role: "VIEWER",
  updated_at: "2026-12-20T10:00:00Z",
};
const NOTES: SharedHostedPage = {
  artifact_id: "5b1d2c3e-0000-4000-8000-000000000002",
  name: "notes.html",
  title: null,
  owner_email: "ben@example.com",
  role: "EDITOR",
  updated_at: "2026-12-10T10:00:00Z",
};

function list(items: SharedHostedPage[], total = items.length): Response {
  return new Response(JSON.stringify({ items, total_items: total }));
}

function reports(count: number, from = 0): SharedHostedPage[] {
  return Array.from({ length: count }, (_, index) => ({
    ...DASHBOARD,
    artifact_id: `artifact-${from + index}`,
    title: `Report ${from + index}`,
  }));
}

describe("SharedPages", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;

  beforeEach(() => {
    fetchMock = jest.spyOn(global, "fetch");
    window.history.replaceState(null, "", "/artifacts");
  });

  afterEach(() => jest.restoreAllMocks());

  function renderList(hostedPages = true) {
    return render(<SharedPages />, {
      swrConfig: {
        fallback: {
          [SWR_KEYS.settings]: {
            ...DEFAULT_SETTINGS,
            ee_features_enabled: false,
            hosted_pages_enabled: hostedPages,
          },
        },
      },
    });
  }

  const rowOf = async (text: string) =>
    within((await screen.findByText(text)).closest("tr")!);

  test("lists the pages that are shared with the user, each a link to its page", async () => {
    fetchMock.mockResolvedValueOnce(list([DASHBOARD, NOTES]));
    renderList();

    const dashboard = await rowOf("Sales dashboard");
    expect(dashboard.getByText("dashboard.html")).toBeVisible();
    expect(dashboard.getByText("ana@example.com")).toBeVisible();
    expect(dashboard.getByText("Viewer")).toBeVisible();
    expect(
      dashboard.getByRole("link", { name: /Sales dashboard/ })
    ).toHaveAttribute("href", `/artifacts/${DASHBOARD.artifact_id}`);
    const notes = await rowOf("notes.html");
    expect(notes.getByText("ben@example.com")).toBeVisible();
    expect(notes.getByText("Editor")).toBeVisible();
    expect(notes.getByRole("link", { name: /notes.html/ })).toHaveAttribute(
      "href",
      `/artifacts/${NOTES.artifact_id}`
    );

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith(`${LIST}?page_num=0&page_size=25`);
    expect(
      screen.getByRole("heading", { name: "Shared Artifacts" })
    ).toBeVisible();
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute(
      "href",
      "/app"
    );
    expect(document.title).toBe("Shared Artifacts | Onyx");
    // One page of rows has no page controls.
    expect(screen.queryByRole("button", { name: "Next page" })).toBeNull();
  });

  test("a click on a row opens its page", async () => {
    fetchMock.mockResolvedValueOnce(list([DASHBOARD, NOTES]));
    renderList();

    await setupUser().click(await screen.findByText("ben@example.com"));
    expect(window.location.pathname).toBe(`/artifacts/${NOTES.artifact_id}`);
  });

  test("says so when no page is shared with the user", async () => {
    fetchMock.mockResolvedValueOnce(list([]));
    renderList();

    expect(await screen.findByText("No shared artifacts yet")).toBeVisible();
    expect(
      screen.getByText(
        "An artifact shows here after its owner shares it with you."
      )
    ).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
  });

  test("reads each page of the list from the server", async () => {
    fetchMock.mockResolvedValueOnce(list(reports(25), 26));
    renderList();
    await screen.findByText("Report 0");
    expect(screen.queryByText("notes.html")).toBeNull();

    fetchMock.mockResolvedValueOnce(list([NOTES], 26));
    await setupUser().click(screen.getByRole("button", { name: "Next page" }));

    expect(await screen.findByText("notes.html")).toBeVisible();
    expect(screen.queryByText("Report 0")).toBeNull();
    expect(fetchMock).toHaveBeenLastCalledWith(
      `${LIST}?page_num=1&page_size=25`
    );
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  test("a list that got shorter than the shown page starts at its first page again", async () => {
    fetchMock.mockResolvedValueOnce(list(reports(25), 26));
    renderList();
    await screen.findByText("Report 0");

    // The one page on the second page lost its share.
    fetchMock.mockResolvedValueOnce(list([], 25));
    fetchMock.mockResolvedValueOnce(list(reports(25), 25));
    await setupUser().click(screen.getByRole("button", { name: "Next page" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    expect(fetchMock).toHaveBeenLastCalledWith(
      `${LIST}?page_num=0&page_size=25`
    );
    expect(await screen.findByText("Report 0")).toBeVisible();
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Next page" })).toBeNull()
    );
  });

  test("with hosted pages off, says so and asks the server for nothing", async () => {
    renderList(false);

    expect(
      await screen.findByText("Published artifacts are off")
    ).toBeVisible();
    expect(
      screen.getByText(
        "Your admin turned off published artifacts for this workspace."
      )
    ).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("a read that the server refuses says why", async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({ detail: "Published artifacts are turned off." }),
        {
          status: 403,
        }
      )
    );
    renderList();

    expect(
      await screen.findByText("Published artifacts are turned off.")
    ).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
  });
});
