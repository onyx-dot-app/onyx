import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { PluginNeed } from "@/lib/plugins/types";
import MemberPluginDetailPage from "@/sections/plugins/MemberPluginDetailPage";
import {
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import messages from "@/i18n/messages/en.json";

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
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { email: "me@example.com" } }),
}));

afterEach(() => jest.restoreAllMocks());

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

test("an uploaded plugin lists its needs and turning it on shows the ones not on", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const needs: PluginNeed[] = [
    {
      kind: "mcp",
      name: "linear",
      url: "https://mcp.linear.app/mcp",
      transport: "http",
      url_problem: null,
      supported: true,
      state: "not_added",
      integration_id: null,
    },
    {
      kind: "mcp",
      name: "git",
      url: null,
      transport: "stdio",
      url_problem: null,
      supported: false,
      state: "not_supported",
      integration_id: null,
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
  expect(screen.getByRole("tab", { name: "Skills · 2" })).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Install" }));
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText("review-kit is on")).toBeInTheDocument();
  expect(within(dialog).getByText("Not added")).toBeInTheDocument();
  expect(within(dialog).getByText("Not supported")).toBeInTheDocument();
});

test("turning on a plugin refreshes the integration rows it turned on", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins/${PLUGIN_ID}?tab=integrations`
  );
  const searchNeed = (state: PluginNeed["state"]): PluginNeed => ({
    kind: "mcp",
    name: "search",
    url: "https://example.com/search",
    transport: "http",
    url_problem: null,
    supported: true,
    state,
    integration_id: 3,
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
      needs: [searchNeed("turn_on")],
      hooks: [],
    },
  });
  let enabled = false;
  const integration = (): MemberIntegration => ({
    id: 3,
    kind: "mcp",
    shape: "mcp_server",
    name: "Search",
    description: null,
    preset_id: null,
    auth_mode: "none",
    auth_method: null,
    credential_fields: [],
    status: { state: "connected", reason: null },
    access: {
      state: enabled ? "on" : "turn_on",
      installation_policy: "AVAILABLE",
      user_choice: null,
      user_enabled: enabled,
      owner_email: null,
      is_owner: false,
      can_manage: false,
      shared_with_everyone: true,
    },
    users_can_save_always_allow: false,
    credential_values: {},
    external_app_id: null,
    service_urls: [],
    mcp_server_id: null,
    server_url: null,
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
        plugin: { ...plugin.plugin, needs: [searchNeed("on")] },
      };
    },
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  const row = await screen.findByRole("row", { name: /^search / });
  expect(await within(row).findByText("Turn on")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Install" }));

  await waitFor(() => expect(within(row).getByText("On")).toBeInTheDocument());
});

test("the turn-on dialog lists only the integrations that are not on", async () => {
  window.history.replaceState(null, "", `/app/customize/plugins/${PLUGIN_ID}`);
  const need = (name: string, state: PluginNeed["state"]): PluginNeed => ({
    kind: "mcp",
    name,
    url: `https://example.com/${name}`,
    transport: "http",
    url_problem: null,
    supported: true,
    state,
    integration_id: null,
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
      needs: [need("search", "on"), need("docs", "not_added")],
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

  await user.click(await screen.findByRole("button", { name: "Install" }));

  const dialog = await screen.findByRole("dialog");
  expect(
    await within(dialog).findByRole("row", { name: /^docs / })
  ).toBeInTheDocument();
  expect(
    within(dialog).queryByRole("row", { name: /^search / })
  ).not.toBeInTheDocument();
});

test("the owner shares, uploads a new version and deletes the plugin from its page", async () => {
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
    [`DELETE /api/plugins/${PLUGIN_ID}`]: new Response(null, {
      status: 204,
    }),
  });
  const user = setupUser();
  render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

  expect(
    await screen.findByRole("button", { name: "Share" })
  ).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "More actions" }));
  expect(
    await screen.findByRole("menuitem", { name: "Upload New Version" })
  ).toBeInTheDocument();
  await user.click(screen.getByRole("menuitem", { name: "Delete Plugin" }));
  const dialog = await screen.findByRole("dialog");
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

test("a skill from the Skills tab opens with the skill page's Overview and Contents", async () => {
  window.history.replaceState(
    null,
    "",
    `/app/customize/plugins/${PLUGIN_ID}?tab=skills`
  );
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
    [`/api/plugins/${PLUGIN_ID}/skill?path=skills%2Fplan`]: {
      instructions_markdown: "Write the plan first.",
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
  expect(screen.queryByText("Write the plan first.")).not.toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: "Contents" }));
  expect(window.location.search).toBe("?skill=skills%2Fplan&tab=contents");
  expect(await screen.findByText("Write the plan first.")).toBeVisible();
  // Only SKILL.md is known: no file list claims it is the whole skill.
  expect(screen.getByText("/SKILL.md")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "SKILL.md" })
  ).not.toBeInTheDocument();
  expect(
    screen.getByText(
      "Part of review-kit. To change it, upload a new version of review-kit."
    )
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Edit" })
  ).not.toBeInTheDocument();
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

describe("the page of a plugin's skill", () => {
  const notice =
    "This skill installs and uninstalls with the whole review-kit plugin.";
  const install = "Install plugin";
  const uninstall = "Uninstall plugin";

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
      [`/api/plugins/${PLUGIN_ID}/skill?path=skills%2Fplan`]: {
        instructions_markdown: "Write the plan first.",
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

  test("says Install acts on the whole plugin, installs it and names it in a toast", async () => {
    const toastSuccess = jest.spyOn(toast, "success");
    const fetchMock = openSkill();
    expect(await screen.findByText(notice)).toBeVisible();
    expect(screen.getByRole("button", { name: install })).toHaveTextContent(
      install
    );

    await setupUser().click(screen.getByRole("button", { name: install }));
    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith(
        "Installed the review-kit plugin"
      )
    );

    expect(fetchMock).toHaveBeenCalledWith(
      `/api/plugins/${PLUGIN_ID}/enabled`,
      expect.objectContaining({ method: "PUT" })
    );
    expect(
      await screen.findByRole("button", { name: uninstall })
    ).toBeVisible();
    expect(screen.getByText(notice)).toBeVisible();
  });

  test("a failed install shows no install toast and keeps the notice", async () => {
    const toastSuccess = jest.spyOn(toast, "success");
    const toastError = jest.spyOn(toast, "error");
    openSkill();
    await screen.findByText(notice);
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

  test("the trail links back to the plugin's Skills tab", async () => {
    openSkill();
    expect(
      await screen.findByRole("link", { name: "review-kit" })
    ).toHaveAttribute("href", `/app/customize/plugins/${PLUGIN_ID}?tab=skills`);
  });

  test("an installed plugin says Uninstall removes the whole plugin, and Uninstall shows no install toast", async () => {
    const toastSuccess = jest.spyOn(toast, "success");
    const fetchMock = openSkill({ enabled: true });
    await screen.findByText("Plan.");
    expect(screen.getByText(notice)).toBeVisible();

    await setupUser().click(screen.getByRole("button", { name: uninstall }));

    expect(await screen.findByRole("button", { name: install })).toBeVisible();
    expect(
      requestBody(fetchMock, "PUT", `/api/plugins/${PLUGIN_ID}/enabled`)
    ).toEqual({ enabled: false });
    expect(toastSuccess).not.toHaveBeenCalledWith(
      expect.stringMatching(/^Installed/)
    );
  });

  test("a plugin the user cannot install shows why, and no Install or notice", async () => {
    openSkill({ can_toggle: false, required_for_user: false });
    expect(
      await screen.findByText("You cannot turn this plugin on or off.")
    ).toBeVisible();
    expect(screen.queryByText(notice)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: install })
    ).not.toBeInTheDocument();
  });

  test("an installed plugin whose current version has errors says why it has no Uninstall", async () => {
    openSkill({ enabled: true, can_toggle: false, is_valid: false });
    expect(
      await screen.findByText(
        "This plugin's current version has errors. It does not run, and you cannot turn it on or off until its owner fixes it."
      )
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: uninstall })
    ).not.toBeInTheDocument();
  });

  test("shows Required for a required plugin as its badge only, and no Install or notice", async () => {
    openSkill({ can_toggle: false, required_for_user: true });
    expect(await screen.findByText("Required")).toBeVisible();
    expect(
      screen.queryByText(messages.customize.detail.problem.title)
    ).not.toBeInTheDocument();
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
  expect(screen.queryByRole("button", { name: "More actions" })).toBeNull();
});

test("in the admin panel a skill of the plugin opens on an admin page", async () => {
  window.history.replaceState(
    null,
    "",
    `/admin/plugins/${PLUGIN_ID}?tab=skills`
  );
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

test("a required plugin shows the Required badge only, and no Uninstall", async () => {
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
  expect(
    screen.queryByText(messages.customize.detail.problem.title)
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /^(Install|Uninstall)$/ })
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

  test("an Uninstall that gets a 404 shows the not-found state", async () => {
    mockDeletedAfterLoad(`PUT /api/plugins/${PLUGIN_ID}/enabled`);
    const user = setupUser();
    render(<MemberPluginDetailPage pluginId={PLUGIN_ID} />);

    await user.click(
      await screen.findByRole("button", { name: /^(Install|Uninstall)$/ })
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
    await screen.findByText(messages.customize.catalog.sections.builtin)
  ).toBeInTheDocument();
  expect(
    screen.getByText(messages.customize.catalog.state.alwaysOn)
  ).toBeInTheDocument();
  expect(
    await screen.findByRole("tab", { name: /Skills/ })
  ).toBeInTheDocument();
  for (const name of ["Share", "Install", "Uninstall", "More actions"])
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

  // Only the skill that chat offers has a name.
  expect(
    await screen.findByText("@onyx:deep-research:run")
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Copy @onyx:deep-research:run" })
  ).toBeInTheDocument();
  await user.click(await screen.findByRole("tab", { name: /Skills/ }));
  expect(
    await screen.findByText("In chat: @onyx:deep-research:run · Research.")
  ).toBeInTheDocument();
  expect(screen.getByText("Draft.")).toBeInTheDocument();
});
