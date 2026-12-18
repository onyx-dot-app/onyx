import {
  expectFillsPage,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import type { PluginNeedView } from "@onyx-ai/shared/api";
import MemberPluginDetailPage from "@/sections/plugins/MemberPluginDetailPage";
import { customizeListQueries } from "@/sections/customize/useListCrumb";
import {
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import { headerActionNames, headerActions } from "@tests/setup/detailHeader";
import messages from "@/i18n/messages/en.json";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

const PLUGIN_ID = "11111111-1111-4111-8111-111111111111";
const NOT_FOUND = "This plugin is not available to you, or it was removed.";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: false,
    isScopedManager: false,
  }),
}));
const mockDownloadFile = jest.fn();
jest.mock("@/lib/download", () => ({
  downloadFile: (...args: unknown[]) => mockDownloadFile(...args),
}));
let mockIsAdmin = false;
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { email: "me@example.com" },
    isAdmin: mockIsAdmin,
    adminCapabilities: mockIsAdmin ? ["admin"] : [],
  }),
}));

afterEach(() => {
  jest.restoreAllMocks();
  mockIsAdmin = false;
  customizeListQueries.clear();
});

function integrationNeed(
  name: string,
  integrationId: number,
  state: PluginNeedView["state"],
  reason: PluginNeedView["reason"] = null
): PluginNeedView {
  return {
    kind: "mcp",
    name,
    url: `https://example.com/${integrationId}`,
    transport: "http",
    url_problem: null,
    supported: true,
    state,
    reason,
    integration_id: integrationId,
    catalog_key: null,
    can_set_up: false,
    can_set_up_personally: false,
  };
}

test("a plugin that is one skill opens the skill page", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        customFixture({
          id: PLUGIN_ID,
          name: "report-writer",
          user_permission: "OWNER",
        }),
      ],
    },
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
  await waitFor(() =>
    expect(window.location.pathname).toBe(`/app/customize/skills/${PLUGIN_ID}`)
  );
  expect(
    screen.queryByRole("tab", { name: /^Skills/ })
  ).not.toBeInTheDocument();
});

test("the member page does not open a plugin that members cannot see", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        customFixture({
          id: PLUGIN_ID,
          name: "private-kit",
          kind: "plugin",
          member_visible: false,
        }),
      ],
    },
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(await screen.findByText(NOT_FOUND)).toBeInTheDocument();
  expect(screen.queryByText("private-kit")).not.toBeInTheDocument();
});

test("a plugin id that is not a UUID is not available, as an unknown id is", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins/nope");
  mockFetch({ "/api/plugins": { builtins: [], customs: [] } });
  render(<MemberPluginDetailPage pluginId="nope" />);

  expect(await screen.findByText(NOT_FOUND)).toBeInTheDocument();
});

test("an uploaded plugin lists its needs and Add opens the turn-on dialog with the ones not connected", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const needs: PluginNeedView[] = [
    {
      kind: "mcp",
      name: "linear",
      url: "https://mcp.linear.app/mcp",
      transport: "http",
      url_problem: null,
      supported: true,
      state: "not_available",
      reason: "not_set_up",
      integration_id: null,
      catalog_key: null,
      can_set_up: false,
      can_set_up_personally: false,
    },
    {
      kind: "mcp",
      name: "git",
      url: null,
      transport: "stdio",
      url_problem: null,
      supported: false,
      state: "not_available",
      reason: "not_supported",
      integration_id: null,
      catalog_key: null,
      can_set_up: false,
      can_set_up_personally: false,
    },
  ];
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    enabled: false,
    kind: "plugin",
    needed_count: 1,
    integration_ids: [],
    plugin: {
      manifest: null,
      skills: [
        { path: "skills/review", name: "review", description: "Review." },
        { path: "skills/plan", name: "plan", description: "Plan." },
      ],
      needs,
      hooks: [],
    },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    "/api/integrations": [],
    [`PUT /api/plugins/${PLUGIN_ID}/enabled`]: { ...plugin, enabled: true },
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(
    await screen.findByRole("tab", { name: "Integrations · 2" })
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Read the plan skill" })
  ).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Enable" }));
  const dialog = await screen.findByRole("dialog");
  expect(
    within(dialog).getByText(
      messages.plugins.turnOn.title.replace("{name}", "review-kit")
    )
  ).toBeInTheDocument();
  expect(dialog).toHaveAccessibleDescription(
    "review-kit works without them. Connect them so that review-kit can use their tools."
  );
  const linear = within(dialog).getByRole("row", { name: /^linear / });
  expect(within(linear).getByText("Not available")).toBeInTheDocument();
  expect(
    within(linear).getByText("Ask your admin to set this up.")
  ).toBeInTheDocument();
  const git = within(dialog).getByRole("row", { name: /^git / });
  expect(within(git).getByText("Not available")).toBeInTheDocument();
  expect(
    within(git).getByText("Onyx cannot use this server.")
  ).toBeInTheDocument();
});

test("turning on a plugin refreshes the states of its integration rows", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins/${PLUGIN_ID}?tab=integrations`
  );
  const searchNeed = (state: PluginNeedView["state"]): PluginNeedView => ({
    kind: "mcp",
    name: "search",
    url: "https://example.com/search",
    transport: "http",
    url_problem: null,
    supported: true,
    state,
    reason: null,
    integration_id: 3,
    catalog_key: null,
    can_set_up: false,
    can_set_up_personally: false,
  });
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    enabled: false,
    kind: "plugin",
    plugin: {
      manifest: null,
      skills: [
        { path: "skills/review", name: "review", description: "Review." },
      ],
      needs: [searchNeed("not_connected")],
      hooks: [],
    },
  });
  let enabled = false;
  const integration = () =>
    makeMemberIntegration({
      id: 3,
      name: "Search",
      auth_mode: "none",
      auth_method: null,
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: enabled
        ? makeAccess({ state: "connected", reason: null })
        : makeAccess({ reason: "turned_off", user_enabled: false }),
    });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    "/api/integrations": () => [integration()],
    [`PUT /api/plugins/${PLUGIN_ID}/enabled`]: () => {
      enabled = true;
      return {
        ...plugin,
        enabled: true,
        plugin: { ...plugin.plugin, needs: [searchNeed("connected")] },
      };
    },
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
  expect(
    await screen.findByText(
      "review-kit works without the apps that are not connected."
    )
  ).toBeInTheDocument();

  const row = await screen.findByRole("row", { name: "Open search" });
  expect(await within(row).findByText("Not connected")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Enable" }));

  await waitFor(() =>
    expect(within(row).getByText("Connected")).toBeInTheDocument()
  );
});

test("rows open their integration on the Integrations tab, and stay passive in the turn-on dialog", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins/${PLUGIN_ID}?tab=integrations`
  );
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    enabled: false,
    kind: "plugin",
    plugin: {
      manifest: null,
      skills: [
        { path: "skills/review", name: "review", description: "Review." },
      ],
      needs: [integrationNeed("search", 3, "not_connected", "never_connected")],
      hooks: [],
    },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    "/api/integrations": [
      makeMemberIntegration({
        id: 3,
        name: "Search",
        auth_mode: "none",
        auth_method: null,
        access: makeAccess({
          state: "not_connected",
          reason: "never_connected",
        }),
      }),
    ],
    [`PUT /api/plugins/${PLUGIN_ID}/enabled`]: { ...plugin, enabled: true },
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
  const tabRow = await screen.findByRole("row", { name: "Open search" });
  expect(tabRow).toHaveAttribute("data-clickable", "true");

  await user.click(screen.getByRole("button", { name: "Enable" }));
  const dialog = await screen.findByRole("dialog");
  const dialogRow = await within(dialog).findByRole("row", {
    name: /search/,
  });
  expect(
    await within(dialogRow).findByRole("button", { name: "Connect Search" })
  ).toBeInTheDocument();
  expect(dialogRow).not.toHaveAttribute("data-clickable");
  expect(dialogRow).not.toHaveAttribute("tabindex");
  expect(dialogRow).toHaveAttribute("data-passive", "true");
  await user.click(within(dialogRow).getByText("search"));
  expect(window.location.pathname).toBe(`/app/customize/plugins/${PLUGIN_ID}`);

  await user.click(within(dialog).getByRole("button", { name: "Done" }));
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  );
  await user.click(screen.getByRole("row", { name: "Open search" }));
  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/customize/integrations/3")
  );
});

test("the turn-on dialog lists only the integrations that are not connected", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const need = (
    name: string,
    state: PluginNeedView["state"]
  ): PluginNeedView => ({
    kind: "mcp",
    name,
    url: `https://example.com/${name}`,
    transport: "http",
    url_problem: null,
    supported: true,
    state,
    reason: null,
    integration_id: null,
    catalog_key: null,
    can_set_up: false,
    can_set_up_personally: false,
  });
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    enabled: false,
    kind: "plugin",
    plugin: {
      manifest: null,
      skills: [
        { path: "skills/review", name: "review", description: "Review." },
      ],
      needs: [need("search", "connected"), need("docs", "not_connected")],
      hooks: [],
    },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    "/api/integrations": [],
    [`PUT /api/plugins/${PLUGIN_ID}/enabled`]: { ...plugin, enabled: true },
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  await user.click(await screen.findByRole("button", { name: "Enable" }));

  const dialog = await screen.findByRole("dialog");
  expect(
    await within(dialog).findByRole("row", { name: /^docs / })
  ).toBeInTheDocument();
  expect(
    within(dialog).queryByRole("row", { name: /^search / })
  ).not.toBeInTheDocument();
});

test("the turn-on dialog matches needs by integration, not by name, and keeps a product that is off", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    enabled: false,
    kind: "plugin",
    plugin: {
      manifest: null,
      skills: [
        { path: "skills/review", name: "review", description: "Review." },
      ],
      needs: [
        integrationNeed("Tracker", 1, "connected"),
        integrationNeed("Tracker", 2, "not_connected", "never_connected"),
        integrationNeed("Drive", 3, "connected", "product_off"),
      ],
      hooks: [],
    },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    "/api/integrations": [],
    [`PUT /api/plugins/${PLUGIN_ID}/enabled`]: { ...plugin, enabled: true },
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  await user.click(await screen.findByRole("button", { name: "Enable" }));

  const dialog = await screen.findByRole("dialog");
  expect(
    await within(dialog).findByRole("row", { name: /^Drive / })
  ).toBeInTheDocument();
  const trackers = within(dialog).getAllByRole("row", { name: /^Tracker / });
  expect(trackers).toHaveLength(1);
  expect(trackers[0]).toHaveTextContent("Not connected");
});

test("the turn-on dialog opens when the only need left is a product that is off", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    enabled: false,
    kind: "plugin",
    plugin: {
      manifest: null,
      skills: [
        { path: "skills/review", name: "review", description: "Review." },
      ],
      needs: [integrationNeed("Drive", 3, "connected", "product_off")],
      hooks: [],
    },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    "/api/integrations": [],
    [`PUT /api/plugins/${PLUGIN_ID}/enabled`]: { ...plugin, enabled: true },
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  await user.click(await screen.findByRole("button", { name: "Enable" }));

  const dialog = await screen.findByRole("dialog");
  expect(
    await within(dialog).findByRole("row", { name: /^Drive / })
  ).toBeInTheDocument();
});

test("the owner's header is the trash, Share, Add and More, which holds Upload New Version; the trash deletes", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    user_permission: "OWNER",
    can_delete: true,
    enabled: false,
    plugin: {
      manifest: null,
      skills: [
        { path: "skills/review", name: "review", description: "Review." },
      ],
      needs: [],
      hooks: [],
    },
  });
  const fetchMock = mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    [`/api/plugins/${PLUGIN_ID}/versions`]: [],
    [`DELETE /api/plugins/${PLUGIN_ID}`]: new Response(null, {
      status: 204,
    }),
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(
    await screen.findByRole("button", { name: "Share" })
  ).toBeInTheDocument();
  expect(headerActionNames()).toEqual([
    "Delete plugin",
    "Share",
    "Enable",
    "More actions for review-kit",
  ]);
  expect(headerActions()[2]).toHaveAttribute(
    "data-interactive-prominence",
    "primary"
  );
  await user.click(screen.getByRole("tab", { name: /Versions/ }));
  await waitFor(() =>
    expect(screen.getByRole("tab", { name: /Versions/ })).toHaveAttribute(
      "aria-selected",
      "true"
    )
  );
  expect(
    screen.queryByRole("button", { name: "Upload New Version" })
  ).not.toBeInTheDocument();
  await user.click(
    screen.getByRole("button", { name: "More actions for review-kit" })
  );
  expect(
    within(await screen.findByRole("menu"))
      .getAllByRole("menuitem")
      .map((item) => item.textContent)
  ).toEqual(["Upload New Version"]);
  await user.keyboard("{Escape}");

  await user.click(screen.getByRole("button", { name: "Delete plugin" }));
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("review-kit");
  await user.click(within(dialog).getByRole("button", { name: "Delete" }));

  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/customize/plugins")
  );
  expect(
    fetchMock.mock.calls.some(
      ([url, init]) =>
        String(url).endsWith(`/api/plugins/${PLUGIN_ID}`) &&
        init?.method === "DELETE"
    )
  ).toBe(true);
});

test("Upload New Version in the More menu opens the upload", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    user_permission: "OWNER",
    plugin: { manifest: null, skills: [], needs: [], hooks: [] },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    [`/api/plugins/${PLUGIN_ID}/versions`]: [],
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
  const user = setupUser();

  await user.click(
    await screen.findByRole("button", { name: "More actions for review-kit" })
  );
  await user.click(
    await screen.findByRole("menuitem", { name: "Upload New Version" })
  );

  await waitFor(() => expect(window.location.search).toBe("?upload="));
});

function versionedPlugin(permission: "OWNER" | "VIEWER") {
  return customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    user_permission: permission,
    current_version_id: "version-2",
    current_version_number: 2,
    plugin: {
      manifest: null,
      skills: [
        { path: "skills/review", name: "review", description: "Review." },
      ],
      needs: [],
      hooks: [],
    },
  });
}

test("the Files tab shows an owner the files of a version by folder, in a form to read", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins/${PLUGIN_ID}?tab=files`
  );
  const plugin = versionedPlugin("OWNER");
  const manifestPath = ".claude-plugin/plugin.json";
  const skillPath = "skills/review/SKILL.md";
  const fileUrl = (versionId: string, path: string) =>
    `/api/plugins/${PLUGIN_ID}/versions/${versionId}/file?path=${encodeURIComponent(path)}`;
  const preview = {
    description: "Review kit",
    instructions_markdown: "",
    files: [
      { path: manifestPath, size: 22 },
      { path: skillPath, size: 40 },
    ],
    plugin: plugin.plugin,
  };
  const version = (number: number) => ({
    id: `version-${number}`,
    version_number: number,
    created_at: "2026-12-01T00:00:00Z",
    created_by_email: "owner@example.com",
    is_current: number === 2,
    review_status: "draft",
    manifest_version: `${number}.0.0`,
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    [`/api/plugins/${PLUGIN_ID}/versions`]: [version(2), version(1)],
    [`/api/plugins/${PLUGIN_ID}/versions/version-2`]: preview,
    [`/api/plugins/${PLUGIN_ID}/versions/version-1`]: preview,
    [fileUrl("version-2", manifestPath)]: {
      text: '{"name":"review-kit","version":"2.0.0"}',
      published_text: null,
    },
    [fileUrl("version-1", manifestPath)]: {
      text: '{"name":"review-kit","version":"1.0.0"}',
      published_text: null,
    },
    [fileUrl("version-2", skillPath)]: {
      text: "---\nname: review\ndescription: Review.\n---\n\n# Review steps\n",
      published_text: null,
    },
    [fileUrl("version-1", skillPath)]: {
      text: "---\nname: review\ndescription: Review.\n---\n\n# First steps\n",
      published_text: null,
    },
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(await screen.findByRole("tab", { name: "Files" })).toBeVisible();
  // Each folder of a small plugin is open, and the first file opens.
  expect(
    await screen.findByRole("treeitem", { name: "review" })
  ).toHaveAttribute("aria-expanded", "true");
  expect(
    screen.getByRole("region", { name: ".claude-plugin/plugin.json" })
  ).toBeVisible();
  // The files and the viewer take the height left in the window.
  expectFillsPage(
    screen.getByRole("tree", { name: "Files" }).closest(".opal-card")
  );
  // A JSON file on one line shows one field to a line.
  expect(await screen.findByText(/"2\.0\.0"/)).toBeVisible();
  expect(within(screen.getByRole("table")).getAllByRole("row")).toHaveLength(4);

  // A markdown file opens rendered, with no front matter, and has its source.
  await user.click(screen.getByRole("treeitem", { name: "SKILL.md" }));
  expect(await screen.findByText("Review steps")).toBeVisible();
  expect(screen.queryByText(/name: review/)).not.toBeInTheDocument();
  // The toggle sits in the open file's header, as on a skill's Contents.
  expect(
    screen.getByRole("region", { name: "skills/review/SKILL.md" })
  ).toContainElement(screen.getByRole("button", { name: "Raw markdown" }));
  await user.click(screen.getByRole("button", { name: "Raw markdown" }));
  expect(await screen.findByText(/name: review/)).toBeVisible();

  // The picker shows the same file of another version, in the same view.
  await user.click(screen.getByRole("button", { name: "Version" }));
  await user.click(await screen.findByRole("option", { name: /v1/ }));
  expect(await screen.findByText(/# First steps/)).toBeVisible();
  expect(
    screen.getByRole("region", { name: "skills/review/SKILL.md" })
  ).toBeVisible();
  await user.click(
    await screen.findByRole("treeitem", { name: "plugin.json" })
  );
  expect(await screen.findByText(/"1\.0\.0"/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Download ZIP" })).toBeVisible();
});

test("the Files tab names the current version and offers Retry when the versions fail to load", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins/${PLUGIN_ID}?tab=files`
  );
  const plugin = versionedPlugin("OWNER");
  let fails = true;
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    [`/api/plugins/${PLUGIN_ID}/versions`]: () =>
      fails
        ? new Response(JSON.stringify({ detail: "" }), { status: 500 })
        : [
            {
              id: "version-2",
              version_number: 2,
              created_at: "2026-12-01T00:00:00Z",
              created_by_email: "owner@example.com",
              is_current: true,
              review_status: "draft",
              manifest_version: null,
            },
          ],
    [`/api/plugins/${PLUGIN_ID}/versions/version-2`]: {
      description: "Review kit",
      instructions_markdown: "",
      files: [{ path: "README.md", size: 8 }],
      plugin: plugin.plugin,
    },
    [`/api/plugins/${PLUGIN_ID}/versions/version-2/file?path=README.md`]: {
      text: "# Kit\n",
      published_text: null,
    },
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  // The files still show, under the version they belong to.
  expect(await screen.findByText("Kit")).toBeVisible();
  expect(await screen.findByText("Couldn't load versions")).toBeVisible();
  expect(screen.getByText("v2 · current")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Version" })).toBeNull();

  fails = false;
  await user.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("button", { name: "Version" })).toBeVisible();
  expect(screen.queryByText("Couldn't load versions")).toBeNull();
});

test("the plugin page's title continues the trail from Plugins", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = versionedPlugin("OWNER");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  const title = await screen.findByLabelText("admin-page-title");
  expect(within(title).getByRole("link", { name: "Plugins" })).toHaveAttribute(
    "href",
    "/app/customize/plugins"
  );
  expect(screen.getByRole("heading", { name: /review-kit/ })).toBeVisible();
});

test("the Plugins crumb keeps the search and section of the list", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  customizeListQueries.set("/app/customize/plugins", "section=yours&q=kit");
  const plugin = versionedPlugin("OWNER");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(await screen.findByRole("link", { name: "Plugins" })).toHaveAttribute(
    "href",
    "/app/customize/plugins?section=yours&q=kit"
  );
});

test("the new version page reads Plugins › the plugin › Upload New Version", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins/${PLUGIN_ID}?upload=`
  );
  const plugin = versionedPlugin("OWNER");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  const title = await screen.findByLabelText("admin-page-title");
  expect(
    within(title)
      .getAllByRole("link")
      .map((link) => [link.textContent, link.getAttribute("href")])
  ).toEqual([
    ["Plugins", "/app/customize/plugins"],
    ["review-kit", `/app/customize/plugins/${PLUGIN_ID}`],
  ]);
});

test("a user who cannot edit the plugin gets no Files tab", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins/${PLUGIN_ID}?tab=files`
  );
  const plugin = versionedPlugin("VIEWER");
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(await screen.findByRole("tab", { name: "Overview" })).toBeVisible();
  expect(screen.queryByRole("tab", { name: "Files" })).not.toBeInTheDocument();
});

test("a skill from the Overview opens with the skill page's Overview and Contents", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    plugin: {
      manifest: null,
      skills: [
        { path: "skills/review", name: "review", description: "Review." },
        { path: "skills/plan", name: "plan", description: "Plan." },
      ],
      needs: [],
      hooks: [],
    },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    [`/api/plugins/${PLUGIN_ID}/preview?path=skills%2Fplan`]: {
      source: "custom",
      id: PLUGIN_ID,
      name: "plan",
      description: "Plan.",
      author_email: null,
      instructions_markdown: "Write the plan first. See [the notes](notes.md).",
      files: [{ path: "notes.md", size: 9 }],
    },
    [`/api/plugins/${PLUGIN_ID}/file?path=skills%2Fplan%2Fnotes.md`]: {
      text: "The plan notes.",
    },
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  await user.click(
    await screen.findByRole("button", { name: "Read the plan skill" })
  );

  // As on a skill page: the description on Overview, SKILL.md on Contents.
  expect(
    await screen.findByText(messages.customize.detail.description)
  ).toBeVisible();
  expect(screen.getByText("Plan.")).toBeVisible();
  expect(screen.getByText("Audience")).toBeVisible();
  expect(screen.queryByText(/Write the plan first\./)).not.toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: "Contents" }));
  expect(window.location.search).toBe("?skill=skills%2Fplan&tab=contents");
  // The skill's files list beside SKILL.md, and its link opens one.
  expect(
    await screen.findByRole("treeitem", { name: "notes.md" })
  ).toBeVisible();
  // The files and the viewer take the height left in the window.
  expectFillsPage(
    screen.getByRole("tree", { name: "Skill files" }).closest(".opal-card")
  );
  await user.click(
    within(screen.getByText(/Write the plan first\./)).getByRole("button", {
      name: "the notes",
    })
  );
  expect(await screen.findByText("The plan notes.")).toBeVisible();
  expect(
    screen.getByText("To change it, upload a new version of review-kit.")
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Edit" })
  ).not.toBeInTheDocument();
});

test("the plugin has no Skills tab: its Overview lists every skill, ten to a page, and a link to the old tab opens the Overview", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins/${PLUGIN_ID}?tab=skills`
  );
  const skills = Array.from({ length: 12 }, (_, index) => ({
    path: `skills/task-${index + 1}`,
    name: `task-${index + 1}`,
    description: "",
  }));
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "big-kit",
    kind: "plugin",
    plugin: { manifest: null, skills, needs: [], hooks: [] },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(
    await screen.findByRole("button", { name: "Read the task-10 skill" })
  ).toBeVisible();
  expect(screen.queryByRole("tab", { name: /Skills/ })).not.toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  expect(
    screen.queryByRole("button", { name: "Read the task-11 skill" })
  ).not.toBeInTheDocument();
  await setupUser().click(screen.getByRole("button", { name: "Next page" }));
  expect(
    screen.getByRole("button", { name: "Read the task-11 skill" })
  ).toBeVisible();
});

test("the plugin's Overview shows its description beside its facts", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    description: "Reviews pull requests.",
    kind: "plugin",
    plugin: { manifest: null, skills: [], needs: [], hooks: [] },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  const panel = await screen.findByRole("tabpanel");
  expect(
    within(panel).getByText(messages.customize.detail.description)
  ).toBeVisible();
  expect(within(panel).getByText("Reviews pull requests.")).toBeVisible();
  expect(screen.getAllByText("Reviews pull requests.")).toHaveLength(1);
});

test("the Overview lists every skill and copies no chat name for many", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const skills = [1, 2, 3, 4, 5, 6, 7].map((n) => ({
    path: `skills/task-${n}`,
    name: `task-${n}`,
    description: `Do task ${n}.`,
  }));
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "big-kit",
    kind: "plugin",
    plugin: { manifest: null, skills, needs: [], hooks: [] },
  });
  mockFetch({
    "/api/plugins/chat-skills": skills.map((skill) => ({
      name: `big-kit:${skill.name}`,
      source: null,
      description: skill.description,
      short_description: null,
      version_id: PLUGIN_ID,
      path: skill.path,
      built_in_skill_id: null,
      plugin_id: PLUGIN_ID,
    })),
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(
    await screen.findByText("In chat: \u2066/big-kit:task-5\u2069 · Do task 5.")
  ).toBeVisible();
  expect(screen.getByText(/Do task 7\./)).toBeVisible();
  expect(screen.queryByRole("button", { name: /^Copy \// })).toBeNull();
});

test("the Overview lists the first three needed integrations and links to the rest", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const needs: PluginNeedView[] = ["linear", "notion", "sentry", "figma"].map(
    (name) => ({
      kind: "mcp",
      name,
      url: `https://mcp.${name}.example/mcp`,
      transport: "http",
      url_problem: null,
      supported: true,
      state: "not_available",
      reason: "not_set_up",
      integration_id: null,
      catalog_key: null,
      can_set_up: false,
      can_set_up_personally: false,
    })
  );
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    needed_count: 4,
    plugin: { manifest: null, skills: [], needs, hooks: [] },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    "/api/integrations": [],
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(await screen.findByText("sentry")).toBeVisible();
  expect(screen.queryByText("figma")).not.toBeInTheDocument();
  // The three rows are not the whole list, so no footer counts them.
  expect(screen.queryByText(/^Showing/)).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Show all 4" }));
  expect(await screen.findByText("figma")).toBeVisible();
  expect(screen.getByText(/^Showing/)).toHaveTextContent("Showing 1–4 of 4");
  expect(screen.getByRole("tab", { name: /Integrations/ })).toHaveAttribute(
    "aria-selected",
    "true"
  );
});

describe.each([
  ["a member", false],
  ["an admin", true],
])("for %s, the Overview's sections are cards", (_role, isAdmin) => {
  async function renderOverview(needs: PluginNeedView[]) {
    mockIsAdmin = isAdmin;
    window.history.replaceState(
      null,
      "",
      `/app/customize/plugins/${PLUGIN_ID}`
    );
    const plugin = customFixture({
      id: PLUGIN_ID,
      name: "review-kit",
      description: "Reviews pull requests.",
      kind: "plugin",
      needed_count: needs.length,
      plugin: {
        manifest: null,
        skills: [
          { path: "skills/review", name: "review", description: "Review." },
        ],
        needs,
        hooks: [],
      },
    });
    mockFetch({
      "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
      [`/api/plugins/${PLUGIN_ID}`]: plugin,
      "/api/integrations": [],
    });
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
    const panel = await screen.findByRole("tabpanel");
    await within(panel).findByText("review");
    return panel;
  }

  test("the Skills and Integrations cards follow the Description card", async () => {
    const panel = await renderOverview([
      integrationNeed("linear", 7, "not_available", "not_set_up"),
    ]);

    const cards = within(panel)
      .getAllByRole("region")
      .map((card) => card.getAttribute("aria-label"));
    expect(cards.slice(0, 3)).toEqual([
      messages.customize.detail.description,
      messages.plugins.member.detail.tabs.skills,
      messages.customize.tabs.integrations,
    ]);
    expect(
      within(
        within(panel).getByRole("region", {
          name: messages.plugins.member.detail.tabs.skills,
        })
      ).getByText("review")
    ).toBeVisible();
    expect(
      within(
        within(panel).getByRole("region", {
          name: messages.customize.tabs.integrations,
        })
      ).getByText("linear")
    ).toBeVisible();
  });

  test("a plugin with no needs has no Integrations card", async () => {
    const panel = await renderOverview([]);

    expect(
      within(panel).getByRole("region", {
        name: messages.plugins.member.detail.tabs.skills,
      })
    ).toBeVisible();
    expect(
      within(panel).queryByRole("region", {
        name: messages.customize.tabs.integrations,
      })
    ).not.toBeInTheDocument();
  });
});

describe("the page of a plugin's skill", () => {
  const notice =
    "This skill is enabled and disabled with the whole review-kit plugin.";
  const install = "Enable plugin";
  const uninstall = "Disable plugin";

  function openSkill(overrides: Parameters<typeof customFixture>[0] = {}) {
    window.history.replaceState(
      null,
      "",
      `/app/customize/plugins/${PLUGIN_ID}?skill=skills%2Fplan`
    );
    let plugin = customFixture({
      id: PLUGIN_ID,
      name: "review-kit",
      kind: "plugin",
      enabled: false,
      plugin: {
        manifest: null,
        skills: [{ path: "skills/plan", name: "plan", description: "Plan." }],
        needs: [],
        hooks: [],
      },
      ...overrides,
    });
    const fetchMock = mockFetch({
      "/api/plugins": () => ({
        builtins: [],
        customs: [{ ...plugin, plugin: null }],
      }),
      [`/api/plugins/${PLUGIN_ID}`]: () => plugin,
      [`/api/plugins/${PLUGIN_ID}/preview?path=skills%2Fplan`]: {
        source: "custom",
        id: PLUGIN_ID,
        name: "plan",
        description: "Plan.",
        author_email: null,
        instructions_markdown: "Write the plan first.",
        files: [],
      },
      "/api/integrations": [],
      [`PUT /api/plugins/${PLUGIN_ID}/enabled`]: (init?: RequestInit) => {
        const { enabled } = JSON.parse(String(init?.body)) as {
          enabled: boolean;
        };
        plugin = { ...plugin, enabled };
        return plugin;
      },
    });
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
    return fetchMock;
  }

  test("says Add acts on the whole plugin, adds it and names it in a toast", async () => {
    const toastSuccess = jest.spyOn(toast, "success");
    const fetchMock = openSkill();
    const button = await screen.findByRole("button", { name: install });
    expect(button).toHaveTextContent(install);
    // The header holds no notice line: the button's tooltip says it.
    expect(screen.queryByText(notice)).not.toBeInTheDocument();
    await setupUser().hover(button);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(notice);

    await setupUser().click(screen.getByRole("button", { name: install }));
    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith("Enabled the review-kit plugin")
    );

    expect(fetchMock).toHaveBeenCalledWith(
      `/api/plugins/${PLUGIN_ID}/enabled`,
      expect.objectContaining({ method: "PUT" })
    );
    expect(
      await screen.findByRole("button", { name: uninstall })
    ).toBeVisible();
  });

  test("a failed add shows no add toast", async () => {
    const toastSuccess = jest.spyOn(toast, "success");
    const toastError = jest.spyOn(toast, "error");
    openSkill();
    await screen.findByRole("button", { name: install });
    // The PUT that installs the plugin fails.
    mockFetch({
      "/api/plugins": { builtins: [], customs: [] },
      [`PUT /api/plugins/${PLUGIN_ID}/enabled`]: () =>
        new Response(JSON.stringify({ detail: "" }), { status: 500 }),
    });

    await setupUser().click(screen.getByRole("button", { name: install }));

    await waitFor(() => expect(toastError).toHaveBeenCalled());
    expect(toastSuccess).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: install })).toBeVisible();
  });

  test("the trail reads Plugins › the plugin, and the one-line subtitle links to the plugin", async () => {
    openSkill();
    await screen.findByRole("button", { name: install });
    // The trail, then the subtitle's link.
    expect(
      within(screen.getByLabelText("admin-page-title"))
        .getAllByRole("link")
        .map((link) => [link.textContent, link.getAttribute("href")])
    ).toEqual([
      ["Plugins", "/app/customize/plugins"],
      ["review-kit", `/app/customize/plugins/${PLUGIN_ID}`],
      ["review-kit", `/app/customize/plugins/${PLUGIN_ID}`],
    ]);
    expect(screen.getByText(/^Part of/)).toBeVisible();
    expect(screen.queryByText(/Uploaded plugin/)).not.toBeInTheDocument();
    expect(screen.queryByText(/^In chat:/)).not.toBeInTheDocument();
  });

  test("the one-line subtitle shows a plugin name with markdown characters as written", async () => {
    openSkill({ name: "kit](https://evil.example) *bold*" });
    await screen.findByText("Plan.");
    // The trail and the subtitle both link to the plugin.
    expect(
      screen
        .getAllByRole("link", { name: "kit](https://evil.example) *bold*" })
        .map((link) => link.getAttribute("href"))
    ).toEqual([
      `/app/customize/plugins/${PLUGIN_ID}`,
      `/app/customize/plugins/${PLUGIN_ID}`,
    ]);
  });

  test("an added plugin says Remove removes the whole plugin, and Remove shows no add toast", async () => {
    const toastSuccess = jest.spyOn(toast, "success");
    const fetchMock = openSkill({ enabled: true });
    await screen.findByText("Plan.");

    await setupUser().click(screen.getByRole("button", { name: uninstall }));

    expect(await screen.findByRole("button", { name: install })).toBeVisible();
    expect(
      requestBody(fetchMock, "PUT", `/api/plugins/${PLUGIN_ID}/enabled`)
    ).toEqual({ enabled: false });
    expect(toastSuccess).not.toHaveBeenCalledWith(
      expect.stringMatching(/^Added/)
    );
  });

  test("on Customize, a skill of a plugin that a manager sees but cannot get is not available", async () => {
    openSkill({
      can_toggle: false,
      required_for_user: false,
      member_visible: false,
    });
    expect(await screen.findByText(NOT_FOUND)).toBeVisible();
    expect(screen.queryByText("Problem")).not.toBeInTheDocument();
    expect(screen.queryByText(notice)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: install })
    ).not.toBeInTheDocument();
  });

  test("a plugin whose version has errors shows its skill's page with Has errors to an editor who is not the owner", async () => {
    openSkill({
      user_permission: "EDITOR",
      enabled: false,
      can_toggle: false,
      is_valid: false,
    });
    expect(
      within(await screen.findByLabelText("admin-page-title")).getByText(
        messages.customize.detail.status.invalid
      )
    ).toBeVisible();
    expect(screen.queryByText(NOT_FOUND)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: install })
    ).not.toBeInTheDocument();
  });

  test("an added plugin whose current version has errors has the Has errors badge and no Remove", async () => {
    openSkill({ enabled: true, can_toggle: false, is_valid: false });
    const badge = within(
      await screen.findByLabelText("admin-page-title")
    ).getByText(messages.customize.detail.status.invalid);
    await setupUser().hover(badge);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "This plugin's current version has errors. It does not run, and you cannot turn it on or off until its owner fixes it."
    );
    expect(screen.queryByText("Problem")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: uninstall })
    ).not.toBeInTheDocument();
  });

  test("shows Required for a required plugin as its badge only, and no Add or notice", async () => {
    openSkill({ can_toggle: false, required_for_user: true });
    expect(await screen.findByText("Required")).toBeVisible();
    expect(screen.queryByText("Problem")).not.toBeInTheDocument();
    expect(screen.queryByText(notice)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: install })
    ).not.toBeInTheDocument();
  });
});

test("a synced plugin says it changes in GitHub and hides restore and publish", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins/${PLUGIN_ID}?tab=versions`
  );
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    user_permission: "OWNER",
    current_version_id: "version-2",
    current_version_number: 2,
    published_version_number: 1,
    content_locked: true,
    marketplace: {
      id: "22222222-2222-4222-8222-222222222222",
      name: "acme/plugins",
      kind: "github",
      repository: "acme/plugins",
      personal: true,
    },
    plugin: { manifest: null, skills: [], needs: [], hooks: [] },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
    [`/api/plugins/${PLUGIN_ID}/versions`]: [
      {
        id: "version-2",
        version_number: 2,
        created_at: "2026-11-02T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: true,
        review_status: "draft",
      },
      {
        id: "version-1",
        version_number: 1,
        created_at: "2026-11-01T10:00:00Z",
        created_by_email: "me@example.com",
        is_current: false,
        review_status: "published",
      },
    ],
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(
    await screen.findByText(
      "This plugin syncs from GitHub, so you change it in GitHub."
    )
  ).toBeInTheDocument();
  expect(await screen.findByText("v1")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Restore version 1" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Publish update" })
  ).not.toBeInTheDocument();
});

test("a synced plugin names its marketplace as its Source, not in the trail", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    user_permission: "OWNER",
    owner: { id: "me", email: "me@example.com" },
    content_locked: true,
    marketplace: {
      id: "22222222-2222-4222-8222-222222222222",
      name: "acme-tools",
      kind: "github",
      repository: "acme/plugins",
      personal: true,
    },
    plugin: { manifest: null, skills: [], needs: [], hooks: [] },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  // The marketplace is a fact, with whose it is; the trail is only Plugins.
  expect(
    await screen.findByText(messages.customize.detail.source.label)
  ).toBeVisible();
  expect(screen.getByText("acme-tools (personal)")).toBeVisible();
  expect(
    screen.queryByRole("link", { name: "acme-tools (personal)" })
  ).not.toBeInTheDocument();
  expect(screen.queryByText("Location")).toBeNull();
  expect(screen.queryByText("My uploads")).not.toBeInTheDocument();
});

test("a personal synced plugin offers neither Share nor Upload New Version", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    user_permission: "OWNER",
    can_delete: false,
    content_locked: true,
    marketplace: {
      id: "22222222-2222-4222-8222-222222222222",
      name: "acme-tools",
      kind: "github",
      repository: "acme/plugins",
      personal: true,
    },
    plugin: { manifest: null, skills: [], needs: [], hooks: [] },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(await screen.findByText("acme-tools (personal)")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Share" })).toBeNull();
  expect(screen.queryByRole("button", { name: /More/ })).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Upload New Version" })
  ).toBeNull();
});

test("in the admin panel a skill of the plugin opens on an admin page", async () => {
  window.history.replaceState(null, "", `/admin/plugins/${PLUGIN_ID}`);
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    user_permission: "OWNER",
    plugin: {
      manifest: null,
      skills: [{ path: "skills/review", name: "review", description: "" }],
      needs: [],
      hooks: [],
    },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  await setupUser().click(
    await screen.findByRole("button", { name: "Read the review skill" })
  );
  expect(window.location.pathname + window.location.search).toBe(
    `/admin/plugins/${PLUGIN_ID}?skill=skills%2Freview`
  );
});

test("a required plugin shows the Required badge only, and no Remove", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    enabled: true,
    can_toggle: false,
    required_for_user: true,
    plugin: { manifest: null, skills: [], needs: [], hooks: [] },
  });
  mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(await screen.findByText("Required")).toBeVisible();
  expect(screen.queryByText("Problem")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /^(Enable|Disable)$/ })
  ).not.toBeInTheDocument();
});

describe("a plugin deleted in another tab", () => {
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    user_permission: "OWNER",
    enabled: true,
    plugin: { manifest: null, skills: [], needs: [], hooks: [] },
  });

  function mockDeletedAfterLoad(route: string) {
    let deleted = false;
    mockFetch({
      "/api/plugins": () => ({
        builtins: [],
        customs: deleted ? [] : [{ ...plugin, plugin: null }],
      }),
      [`/api/plugins/${PLUGIN_ID}`]: plugin,
      [route]: () => {
        deleted = true;
        return new Response(JSON.stringify({ detail: "Skill not found" }), {
          status: 404,
        });
      },
    });
  }

  beforeEach(() =>
    window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`)
  );

  test("a Remove that gets a 404 shows the not-found state", async () => {
    mockDeletedAfterLoad(`PUT /api/plugins/${PLUGIN_ID}/enabled`);
    const user = setupUser();
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

    await user.click(
      await screen.findByRole("button", { name: /^(Enable|Disable)$/ })
    );

    expect(await screen.findByText(NOT_FOUND)).toBeInTheDocument();
  });

  test("Share that gets a 404 shows the not-found state", async () => {
    mockDeletedAfterLoad(`/api/plugins/${PLUGIN_ID}/share`);
    const user = setupUser();
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

    await user.click(await screen.findByRole("button", { name: "Share" }));

    expect(await screen.findByText(NOT_FOUND)).toBeInTheDocument();
  });
});

test("a built-in plugin's page is read-only", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = builtinFixture({
    id: PLUGIN_ID,
    name: "deep-research",
    kind: "plugin",
    can_delete: false,
    plugin: {
      manifest: null,
      skills: [{ path: "skills/run", name: "run", description: "Research." }],
      needs: [],
      hooks: [],
    },
  });
  mockFetch({
    "/api/plugins": { builtins: [plugin], customs: [] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(
    await screen.findByText(messages.customize.catalog.placement.source.onyx)
  ).toBeInTheDocument();
  expect(
    screen.getByText(messages.customize.catalog.state.alwaysOn)
  ).toBeInTheDocument();
  expect(
    await screen.findByRole("tab", { name: "Overview" })
  ).toBeInTheDocument();
  for (const name of ["Share", "Enable", "Disable", "More actions"])
    expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
  expect(
    screen.queryByRole("tab", { name: "Versions" })
  ).not.toBeInTheDocument();
});

test("a plugin shows the name that picks each of its skills in chat", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const plugin = builtinFixture({
    id: PLUGIN_ID,
    name: "deep-research",
    kind: "plugin",
    plugin: {
      manifest: null,
      skills: [
        { path: "skills/run", name: "run", description: "Research." },
        { path: "skills/draft", name: "draft", description: "Draft." },
      ],
      needs: [],
      hooks: [],
    },
  });
  mockFetch({
    "/api/plugins/chat-skills": [
      {
        name: "onyx:deep-research:run",
        source: null,
        description: "Research.",
        short_description: null,
        version_id: PLUGIN_ID,
        path: "skills/run",
        built_in_skill_id: "deep-research",
        plugin_id: null,
      },
    ],
    "/api/plugins": { builtins: [plugin], customs: [] },
    [`/api/plugins/${PLUGIN_ID}`]: plugin,
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  // Only the skill that chat offers has a name. It reads left to right in
  // a right-to-left language too, inside the Overview's sentence.
  expect(
    await screen.findByText(
      "In chat: \u2066/onyx:deep-research:run\u2069 · Research."
    )
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Copy /onyx:deep-research:run" })
  ).toBeInTheDocument();
  // A skill's page names it in chat on its Overview, not in the header.
  await user.click(screen.getByRole("button", { name: "Read the run skill" }));
  const panel = await screen.findByRole("tabpanel");
  expect(
    within(panel).getByText(messages.plugins.member.detail.overview.inChat)
  ).toBeVisible();
  expect(within(panel).getByText("/onyx:deep-research:run")).toBeVisible();
  expect(
    within(panel).getByRole("button", { name: "Copy /onyx:deep-research:run" })
  ).toBeInTheDocument();
});

describe("the gear, to the plugin's admin page", () => {
  const plugin = customFixture({
    id: PLUGIN_ID,
    name: "review-kit",
    kind: "plugin",
    user_permission: "EDITOR",
    can_delete: true,
    plugin: { manifest: null, skills: [], needs: [], hooks: [] },
  });

  function open(path: string) {
    window.history.replaceState(null, "", path);
    mockFetch({
      "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
      [`/api/plugins/${PLUGIN_ID}`]: plugin,
    });
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
  }

  test("an admin gets it first, as Manage in Admin, and no trash: the organization's plugin is deleted in Admin", async () => {
    mockIsAdmin = true;
    open(`/app/customize/plugins/${PLUGIN_ID}`);
    const gear = await screen.findByRole("link", { name: "Manage in Admin" });
    expect(gear).toHaveAttribute("href", `/admin/plugins/${PLUGIN_ID}`);
    expect(gear).toHaveAttribute("data-interactive-prominence", "tertiary");
    expect(headerActionNames()[0]).toBe("Manage in Admin");
    expect(
      screen.queryByRole("button", { name: "Delete plugin" })
    ).not.toBeInTheDocument();
  });

  test("an admin who only views the plugin gets it too", async () => {
    mockIsAdmin = true;
    window.history.replaceState(
      null,
      "",
      `/app/customize/plugins/${PLUGIN_ID}`
    );
    const viewed = { ...plugin, user_permission: "VIEWER" as const };
    mockFetch({
      "/api/plugins": { builtins: [], customs: [{ ...viewed, plugin: null }] },
      [`/api/plugins/${PLUGIN_ID}`]: viewed,
    });
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
    expect(
      await screen.findByRole("link", { name: "Manage in Admin" })
    ).toHaveAttribute("href", `/admin/plugins/${PLUGIN_ID}`);
  });

  test("a user who is not an admin does not get it", async () => {
    // An editor of the organization's plugin, without the admin panel.
    open(`/app/customize/plugins/${PLUGIN_ID}`);
    expect(
      await screen.findByRole("heading", { name: "review-kit" })
    ).toBeVisible();
    expect(
      screen.queryByRole("link", { name: "Manage in Admin" })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Delete plugin" })
    ).not.toBeInTheDocument();
  });

  test("the owner's Personal plugin has the trash in Customize", async () => {
    window.history.replaceState(
      null,
      "",
      `/app/customize/plugins/${PLUGIN_ID}`
    );
    const personal = {
      ...plugin,
      user_permission: "OWNER" as const,
      owner: { id: "user-me", email: "me@example.com" },
    };
    mockFetch({
      "/api/plugins": {
        builtins: [],
        customs: [{ ...personal, plugin: null }],
      },
      [`/api/plugins/${PLUGIN_ID}`]: personal,
    });
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
    expect(
      await screen.findByRole("button", { name: "Delete plugin" })
    ).toBeVisible();
  });

  test("an admin's own private plugin has it too, beside the trash: Admin is where a plugin is managed", async () => {
    mockIsAdmin = true;
    window.history.replaceState(
      null,
      "",
      `/app/customize/plugins/${PLUGIN_ID}`
    );
    const own = {
      ...plugin,
      user_permission: "OWNER" as const,
      is_personal: true,
      owner: { id: "me", email: "me@example.com" },
    };
    mockFetch({
      "/api/plugins": { builtins: [], customs: [{ ...own, plugin: null }] },
      [`/api/plugins/${PLUGIN_ID}`]: own,
    });
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
    expect(
      await screen.findByRole("button", { name: "Delete plugin" })
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Manage in Admin" })
    ).toHaveAttribute("href", `/admin/plugins/${PLUGIN_ID}`);
  });

  test("the admin panel's own page does not offer it", async () => {
    mockIsAdmin = true;
    open(`/admin/plugins/${PLUGIN_ID}`);
    expect(
      await screen.findByRole("button", { name: "Delete plugin" })
    ).toBeVisible();
    expect(headerActionNames()[0]).toBe("Delete plugin");
    expect(
      screen.queryByRole("link", { name: "Manage in Admin" })
    ).not.toBeInTheDocument();
  });
});

test.each([
  ["/app/customize/plugins", true],
  ["/admin/plugins", false],
])(
  "a plugin that a manager sees but cannot get, at %s: not available on Customize, managed with no Add or Remove on Admin",
  async (path, hidden) => {
    mockIsAdmin = true;
    window.history.replaceState(null, "", `${path}/${PLUGIN_ID}`);
    const plugin = customFixture({
      id: PLUGIN_ID,
      name: "review-kit",
      kind: "plugin",
      enabled: false,
      can_toggle: false,
      member_visible: false,
      plugin: { manifest: null, skills: [], needs: [], hooks: [] },
    });
    mockFetch({
      "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
      [`/api/plugins/${PLUGIN_ID}`]: plugin,
    });
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

    if (hidden) expect(await screen.findByText(NOT_FOUND)).toBeVisible();
    else {
      expect(
        await screen.findByRole("tab", { name: /Overview/ })
      ).toBeVisible();
      expect(screen.queryByText(NOT_FOUND)).not.toBeInTheDocument();
    }
    expect(screen.queryByText("Problem")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^(Enable|Disable)$/ })
    ).not.toBeInTheDocument();
  }
);

describe("the header's More menu", () => {
  const more = messages.customize.catalog.state.menuLabel.replace(
    "{name}",
    "review-kit"
  );
  const links = messages.customize.catalog.placement.links;

  test.each([
    [true, links.manageMarketplace],
    [false, links.viewMarketplace],
  ])(
    "a synced plugin links to its marketplace's own page (can manage: %s) as %s",
    async (canManage, label) => {
      window.history.replaceState(
        null,
        "",
        `/app/customize/plugins/${PLUGIN_ID}`
      );
      const plugin = customFixture({
        id: PLUGIN_ID,
        name: "review-kit",
        kind: "plugin",
        content_locked: true,
        marketplace: {
          id: "m-acme",
          name: "acme/plugins",
          kind: "github",
          repository: "acme/plugins",
          personal: false,
        },
        plugin: { manifest: null, skills: [], needs: [], hooks: [] },
      });
      mockFetch({
        "/api/plugins": { builtins: [], customs: [plugin] },
        [`/api/plugins/${PLUGIN_ID}`]: plugin,
        "/api/marketplaces": {
          marketplaces: [
            {
              id: "m-acme",
              name: "acme/plugins",
              scope: "company",
              repository: "acme/plugins",
              folder: null,
              ref: null,
              default_installation_policy: null,
              can_manage: canManage,
              login_user: null,
              plugin_count: 1,
              last_synced_at: null,
              last_synced_revision: null,
              last_error: null,
              syncing: false,
              created_at: "2026-10-01T10:00:00Z",
            },
          ],
        },
      });
      render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
      const user = setupUser();

      await user.click(await screen.findByRole("button", { name: more }));
      await user.click(await screen.findByRole("menuitem", { name: label }));
      expect(window.location.pathname + window.location.search).toBe(
        "/app/customize/plugins?marketplaces=m-acme"
      );
    }
  );

  test("the owner's private plugin offers Move to organization, which opens the share dialog", async () => {
    window.history.replaceState(
      null,
      "",
      `/app/customize/plugins/${PLUGIN_ID}`
    );
    const plugin = {
      ...versionedPlugin("OWNER"),
      owner: { id: "me", email: "me@example.com" },
      public_permission: null,
      is_personal: true,
    };
    mockFetch({
      "/api/plugins": { builtins: [], customs: [plugin] },
      [`/api/plugins/${PLUGIN_ID}`]: plugin,
      [`/api/plugins/${PLUGIN_ID}/share`]: plugin,
    });
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
    const user = setupUser();

    await user.click(await screen.findByRole("button", { name: more }));
    // Upload New Version, then the move.
    expect(
      within(await screen.findByRole("menu"))
        .getAllByRole("menuitem")
        .map((item) => item.textContent)
    ).toEqual([
      messages.plugins.member.detail.actions.uploadVersion,
      messages.skills.modals.share.moveButton.label,
    ]);
    await user.click(
      screen.getByRole("menuitem", {
        name: messages.skills.modals.share.moveButton.label,
      })
    );
    // Main's share dialog, ready to publish: General access starts at the
    // organization.
    const dialog = await screen.findByRole("dialog", {
      name: "Move review-kit to your organization",
    });
    expect(
      await within(dialog).findByText(
        messages.skills.modals.share.publishWarning.title
      )
    ).toBeVisible();
  });
});

describe("the Contents of a plugin's skill", () => {
  const RUNS = "version-1";
  const NEWER_OLD = "version-0";
  function version(id: string, number: number, runs: boolean) {
    return {
      id,
      version_number: number,
      created_at: "2026-11-01T10:00:00Z",
      created_by_email: "me@example.com",
      is_current: runs,
      user_runs: runs,
      review_status: "published",
      manifest_version: null,
    };
  }

  function openContents(
    path: string,
    routes: Record<string, unknown | ((init?: RequestInit) => unknown)> = {}
  ) {
    window.history.replaceState(null, "", path);
    const plugin = customFixture({
      id: PLUGIN_ID,
      name: "review-kit",
      kind: "plugin",
      user_permission: "VIEWER",
      plugin: {
        manifest: null,
        skills: [{ path: "skills/plan", name: "plan", description: "Plan." }],
        needs: [],
        hooks: [],
      },
    });
    mockFetch({
      "/api/plugins": { builtins: [], customs: [{ ...plugin, plugin: null }] },
      [`/api/plugins/${PLUGIN_ID}`]: plugin,
      [`/api/plugins/${PLUGIN_ID}/preview?path=skills%2Fplan`]: {
        source: "custom",
        id: PLUGIN_ID,
        name: "plan",
        description: "Plan.",
        author_email: null,
        instructions_markdown: "Write the plan first.",
        files: [],
      },
      [`/api/plugins/${PLUGIN_ID}/versions`]: [
        version(RUNS, 2, true),
        version(NEWER_OLD, 1, false),
      ],
      [`/api/plugins/${PLUGIN_ID}/versions/${RUNS}`]: {
        description: "",
        instructions_markdown: "",
        files: [
          { path: "skills/plan/SKILL.md", size: 10 },
          { path: "skills/plan/checklist.md", size: 10 },
        ],
        plugin: null,
      },
      [`/api/plugins/${PLUGIN_ID}/versions/${RUNS}/file?path=skills%2Fplan%2FSKILL.md`]:
        {
          text: "---\nname: plan\ndescription: Plan v2.\n---\n\nThe second plan.",
        },
      [`/api/plugins/${PLUGIN_ID}/versions/${NEWER_OLD}`]: {
        description: "",
        instructions_markdown: "",
        files: [
          { path: "skills/plan/SKILL.md", size: 10 },
          { path: "skills/plan/notes.md", size: 10 },
          { path: "skills/other/SKILL.md", size: 10 },
        ],
        plugin: null,
      },
      [`/api/plugins/${PLUGIN_ID}/versions/${NEWER_OLD}/file?path=skills%2Fplan%2FSKILL.md`]:
        {
          text: "---\nname: plan\ndescription: Plan v1.\n---\n\nThe first plan.",
        },
      ...routes,
    });
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);
  }

  test("the version the viewer runs shows by its ID, so its body, files and Download are one version", async () => {
    openContents(
      `/app/customize/plugins/${PLUGIN_ID}?skill=skills%2Fplan&tab=contents`
    );
    expect(await screen.findByText("The second plan.")).toBeVisible();
    expect(screen.getByText("checklist.md")).toBeVisible();
    expect(screen.queryByText("Write the plan first.")).not.toBeInTheDocument();
    await setupUser().click(
      screen.getByRole("button", { name: "Download review-kit" })
    );
    expect(mockDownloadFile).toHaveBeenCalledWith(
      "review-kit-v2.zip",
      expect.objectContaining({
        url: `/api/plugins/${PLUGIN_ID}/versions/${RUNS}/bundle`,
      })
    );
  });

  test("versions that fail to load keep the running contents and offer Retry", async () => {
    let failing = true;
    openContents(
      `/app/customize/plugins/${PLUGIN_ID}?skill=skills%2Fplan&tab=contents`,
      {
        [`/api/plugins/${PLUGIN_ID}/versions`]: () =>
          failing
            ? new Response(JSON.stringify({ detail: "down" }), { status: 503 })
            : [version(RUNS, 2, true)],
      }
    );
    expect(await screen.findByText("Write the plan first.")).toBeVisible();
    expect(
      screen.getByText(messages.skills.modals.versions.loadError.title)
    ).toBeVisible();
    failing = false;
    await setupUser().click(
      screen.getByRole("button", {
        name: messages.customize.skillPage.contents.retry,
      })
    );
    expect(
      await screen.findByRole("button", { name: "Download review-kit" })
    ).toBeVisible();
  });

  test("a viewer gets Download and the versions they may read, marking the one they run", async () => {
    openContents(
      `/app/customize/plugins/${PLUGIN_ID}?skill=skills%2Fplan&tab=contents`
    );
    expect(
      await screen.findByRole("button", { name: "Download review-kit" })
    ).toBeVisible();
    await setupUser().click(
      await screen.findByRole("button", { name: "Version" })
    );
    expect(
      (await screen.findAllByText(messages.skills.modals.versions.yoursBadge))
        .length
    ).toBeGreaterThan(0);
    // The note names only how the skill changes: the header says Part of.
    expect(
      screen.getByText("To change it, upload a new version of review-kit.")
    ).toBeVisible();
  });

  test("Download names the plugin and saves the plugin's version, since its bundle is the whole plugin", async () => {
    openContents(
      `/app/customize/plugins/${PLUGIN_ID}?skill=skills%2Fplan&tab=contents`
    );
    await setupUser().click(
      await screen.findByRole("button", { name: "Download review-kit" })
    );
    expect(mockDownloadFile).toHaveBeenCalledWith(
      "review-kit-v2.zip",
      expect.objectContaining({
        url: `/api/plugins/${PLUGIN_ID}/versions/${RUNS}/bundle`,
      })
    );
    expect(
      screen.queryByRole("button", {
        name: messages.customize.skillPage.contents.download,
      })
    ).not.toBeInTheDocument();
  });

  test("an earlier version shows that version's SKILL.md and the skill's own files", async () => {
    openContents(
      `/app/customize/plugins/${PLUGIN_ID}?skill=skills%2Fplan&tab=contents&version=${NEWER_OLD}`
    );
    expect(await screen.findByText("The first plan.")).toBeVisible();
    expect(screen.getByText("notes.md")).toBeVisible();
    expect(screen.queryByText("Write the plan first.")).not.toBeInTheDocument();
  });

  test("a version the list does not hold shows an error, never the current contents under its URL", async () => {
    openContents(
      `/app/customize/plugins/${PLUGIN_ID}?skill=skills%2Fplan&tab=contents&version=gone`
    );
    expect(
      await screen.findByText(messages.plugins.member.detail.skills.readFailed)
    ).toBeVisible();
    expect(screen.queryByText("Write the plan first.")).not.toBeInTheDocument();
  });
});
