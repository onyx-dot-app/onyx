import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { SkillReviewRequest } from "@/lib/skills/types";
import {
  PluginPolicyPage,
  PluginRequestsPage,
} from "@/sections/plugins/PluginAdminPages";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/admin/plugins",
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ isLoading: false, error: undefined }),
}));

afterEach(() => {
  jest.restoreAllMocks();
});

const REQUEST: SkillReviewRequest = {
  skill_id: "plugin-1",
  name: "review-kit",
  version_id: "version-2",
  version_number: 2,
  published_version_number: 1,
  author_email: "author@example.com",
  version_created_at: "2026-11-01T10:00:00Z",
};
const VERSION_URL = SWR_KEYS.pluginVersion("plugin-1", "version-2");

test("the requests page has a link back to Plugins, lists the requests and reviews one in place", async () => {
  let pending = [REQUEST];
  const fetchMock = mockFetch({
    [SWR_KEYS.pluginReviewRequests]: () => pending,
    [VERSION_URL]: {
      description: "Reviews code.",
      instructions_markdown: "",
      files: [{ path: "plugin.json", size: 20 }],
      plugin: { manifest: null, skills: [], needs: [], hooks: [] },
    },
    [SWR_KEYS.pluginVersionChanges("plugin-1", "version-2")]: [
      { path: "plugin.json", status: "modified", size: 20 },
    ],
    [SWR_KEYS.pluginVersionFile("plugin-1", "version-2", "plugin.json")]: {
      text: '{"name": "review-kit"}',
      published_text: '{"name": "kit"}',
    },
    [`POST ${VERSION_URL}/approve`]: () => {
      pending = [];
      return {};
    },
  });
  const onReviewed = jest.fn();
  render(<PluginRequestsPage onReviewed={onReviewed} />);
  const user = setupUser();

  expect(await screen.findByRole("link", { name: "Plugins" })).toHaveAttribute(
    "href",
    "/admin/plugins"
  );
  // The link is above the title, and the title row is not a trail.
  expect(
    within(screen.getByLabelText("admin-page-title")).queryByRole("link")
  ).not.toBeInTheDocument();
  const table = await screen.findByRole("table", { name: "Publish Requests" });
  expect(within(table).getByText("review-kit")).toBeVisible();
  expect(within(table).getByText("v2 · Update from v1")).toBeVisible();

  await user.click(screen.getByRole("button", { name: "Review review-kit" }));
  const dialog = await screen.findByRole("dialog");
  await user.click(
    await within(dialog).findByRole("button", { name: "Approve" })
  );

  await waitFor(() => expect(onReviewed).toHaveBeenCalledTimes(1));
  expect(
    fetchMock.mock.calls.some(
      ([url, init]) =>
        url === `${VERSION_URL}/approve` && init?.method === "POST"
    )
  ).toBe(true);
  // The page stays, with nothing left to review.
  expect(await screen.findByText("No publish requests")).toBeVisible();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("the search of the requests page filters by the name and by the author", async () => {
  mockFetch({
    [SWR_KEYS.pluginReviewRequests]: [
      REQUEST,
      {
        ...REQUEST,
        skill_id: "plugin-2",
        name: "plan-kit",
        version_id: "version-9",
        author_email: "planner@example.com",
      },
      {
        ...REQUEST,
        skill_id: "plugin-3",
        name: null,
        version_id: "version-5",
        author_email: null,
      },
    ],
  });
  render(<PluginRequestsPage onReviewed={jest.fn()} />);
  const user = setupUser();

  const table = await screen.findByRole("table", { name: "Publish Requests" });
  const shown = () =>
    within(table)
      .getAllByRole("button", { name: /^Review / })
      .map((button) => button.getAttribute("aria-label"));
  expect(shown()).toEqual([
    "Review review-kit",
    "Review plan-kit",
    "Review Unnamed skill",
  ]);

  const search = screen.getByRole("searchbox", { name: "Search requests" });
  await user.type(search, "PLAN-KIT");
  expect(shown()).toEqual(["Review plan-kit"]);

  await user.clear(search);
  await user.type(search, "author@");
  expect(shown()).toEqual(["Review review-kit"]);

  // A request with no name or no author is found by what its row shows.
  await user.clear(search);
  await user.type(search, "unnamed unknown");
  expect(shown()).toEqual(["Review Unnamed skill"]);

  await user.clear(search);
  await user.type(search, "no such request");
  expect(within(table).getByText("No matching requests")).toBeVisible();
  expect(
    within(table).queryByRole("button", { name: /^Review / })
  ).not.toBeInTheDocument();
});

test("the requests page says so when no request waits", async () => {
  mockFetch({ [SWR_KEYS.pluginReviewRequests]: [] });
  render(<PluginRequestsPage onReviewed={jest.fn()} />);

  expect(await screen.findByText("No publish requests")).toBeVisible();
  expect(
    screen.queryByRole("table", { name: "Publish Requests" })
  ).not.toBeInTheDocument();
});

test("the requests page shows an error when the requests do not load", async () => {
  mockFetch({
    [SWR_KEYS.pluginReviewRequests]: new Response(
      JSON.stringify({ detail: "Down." }),
      { status: 500 }
    ),
  });
  render(<PluginRequestsPage onReviewed={jest.fn()} />);

  expect(
    await screen.findByText("Could not load the publish requests.")
  ).toBeVisible();
  expect(screen.queryByText("No publish requests")).not.toBeInTheDocument();
});

test("the requests page keeps its requests when a reload fails", async () => {
  let failing = false;
  const fetchMock = mockFetch({
    [SWR_KEYS.pluginReviewRequests]: () =>
      failing
        ? new Response(JSON.stringify({ detail: "Down." }), { status: 500 })
        : [REQUEST],
  });
  render(<PluginRequestsPage onReviewed={jest.fn()} />, {
    swrConfig: { focusThrottleInterval: 0 },
  });
  await screen.findByRole("table", { name: "Publish Requests" });

  failing = true;
  const loads = fetchMock.mock.calls.length;
  act(() => {
    window.dispatchEvent(new Event("focus"));
  });
  await waitFor(() =>
    expect(fetchMock.mock.calls.length).toBeGreaterThan(loads)
  );

  expect(screen.getByRole("table", { name: "Publish Requests" })).toBeVisible();
  expect(
    screen.queryByText("Could not load the publish requests.")
  ).not.toBeInTheDocument();
});

test("a review of a request that someone else reviewed first closes", async () => {
  let pending = [REQUEST];
  mockFetch({
    [SWR_KEYS.pluginReviewRequests]: () => pending,
    [VERSION_URL]: {
      description: "Reviews code.",
      instructions_markdown: "",
      files: [{ path: "plugin.json", size: 20 }],
      plugin: { manifest: null, skills: [], needs: [], hooks: [] },
    },
    [SWR_KEYS.pluginVersionChanges("plugin-1", "version-2")]: [],
    [SWR_KEYS.pluginVersionFile("plugin-1", "version-2", "plugin.json")]: {
      text: '{"name": "review-kit"}',
      published_text: null,
    },
    [`POST ${VERSION_URL}/approve`]: () => {
      pending = [];
      return new Response(
        JSON.stringify({ detail: "No pending request matches." }),
        { status: 409 }
      );
    },
  });
  const logged = jest.spyOn(console, "error").mockImplementation(() => {});
  const onReviewed = jest.fn();
  render(<PluginRequestsPage onReviewed={onReviewed} />);
  const user = setupUser();

  await user.click(
    await screen.findByRole("button", { name: "Review review-kit" })
  );
  await user.click(
    await within(await screen.findByRole("dialog")).findByRole("button", {
      name: "Approve",
    })
  );

  expect(await screen.findByText("No publish requests")).toBeVisible();
  expect(logged).toHaveBeenCalledWith(
    "Failed to approve skill publish request",
    expect.any(Error)
  );
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  );
  expect(onReviewed).not.toHaveBeenCalled();
});

test("a review that the admin opens while the list reloads stays open", async () => {
  const other: SkillReviewRequest = {
    ...REQUEST,
    skill_id: "plugin-2",
    name: "plan-kit",
    version_id: "version-9",
    published_version_number: null,
  };
  const otherUrl = SWR_KEYS.pluginVersion("plugin-2", "version-9");
  const preview = {
    description: "",
    instructions_markdown: "",
    files: [{ path: "plugin.json", size: 20 }],
    plugin: { manifest: null, skills: [], needs: [], hooks: [] },
  };
  let loads = 0;
  let finishReload: (rows: SkillReviewRequest[]) => void = () => {};
  mockFetch({
    [SWR_KEYS.pluginReviewRequests]: () => {
      loads += 1;
      return loads === 1
        ? [REQUEST, other]
        : new Promise<SkillReviewRequest[]>((resolve) => {
            finishReload = resolve;
          });
    },
    [VERSION_URL]: preview,
    [SWR_KEYS.pluginVersionChanges("plugin-1", "version-2")]: [],
    [SWR_KEYS.pluginVersionFile("plugin-1", "version-2", "plugin.json")]: {
      text: "{}",
      published_text: null,
    },
    [otherUrl]: preview,
    [SWR_KEYS.pluginVersionFile("plugin-2", "version-9", "plugin.json")]: {
      text: "{}",
      published_text: null,
    },
    [`POST ${VERSION_URL}/approve`]: {},
  });
  render(<PluginRequestsPage onReviewed={jest.fn()} />);
  const user = setupUser();

  await user.click(
    await screen.findByRole("button", { name: "Review review-kit" })
  );
  await user.click(
    await within(await screen.findByRole("dialog")).findByRole("button", {
      name: "Approve",
    })
  );
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  );
  await user.click(screen.getByRole("button", { name: "Review plan-kit" }));
  const dialog = await screen.findByRole("dialog");

  await act(async () => {
    finishReload([other]);
  });

  expect(dialog).toBeVisible();
  expect(dialog).toHaveAccessibleName(/^plan-kit/);
});

test("the policy page shows the publishing, default access, sharing and hook settings", async () => {
  mockFetch({
    [SWR_KEYS.organizationLibraryDefaultAccess]: {
      installation_policy: "DEFAULT",
    },
  });
  render(<PluginPolicyPage />);

  expect(
    await screen.findByRole("heading", { level: 1, name: /^Policy/ })
  ).toBeVisible();
  expect(screen.getByRole("link", { name: "Plugins" })).toHaveAttribute(
    "href",
    "/admin/plugins"
  );
  expect(
    within(screen.getByLabelText("admin-page-title")).queryByRole("link")
  ).not.toBeInTheDocument();
  expect(
    await screen.findByRole("combobox", { name: "Default Access" })
  ).toHaveValue("On by default");
  for (const name of ["Skill Publishing", "Plugin Hooks"])
    expect(screen.getByRole("combobox", { name })).toBeVisible();
  expect(screen.getByText("Sharing")).toBeVisible();
  expect(screen.getByRole("switch")).toBeChecked();
});
