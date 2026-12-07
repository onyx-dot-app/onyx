import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import CustomizeSkillsPage from "@/sections/customize/CustomizeSkillsPage";
import messages from "@/i18n/messages/en.json";
import {
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";
import type { ChatSkill } from "@/lib/skills/types";

const copy = messages.customize.skills;
const groups = messages.customize.catalog.groups;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
  useParams: () => {
    const id = /^\/app\/customize\/skills\/(?!installed$)([^/]+)$/.exec(
      window.location.pathname
    )?.[1];
    return id ? { id } : {};
  },
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: false,
    isScopedManager: false,
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-me", email: "me@example.com" },
    isAdmin: false,
  }),
}));

const off = customFixture({
  id: "off-skill",
  name: "standup",
  enabled: false,
  owner: { id: "user-me", email: "me@example.com" },
});

function open(
  chatSkills: ChatSkill[] = [],
  path = "/app/customize/skills/installed"
) {
  window.history.replaceState(null, "", path);
  const fetchMock = mockFetch({
    "/api/plugins/chat-skills": chatSkills,
    "/api/plugins": {
      builtins: [builtinFixture({ id: "pptx", name: "pptx" })],
      customs: [
        off,
        customFixture({
          id: "org-skill",
          name: "weekly-report",
          owner: { id: "other", email: "other@example.com" },
          published_version_number: 1,
        }),
      ],
    },
    "PUT /api/plugins/off-skill/enabled": { ...off, enabled: true },
  });
  render(<CustomizeSkillsPage />);
  return fetchMock;
}

afterEach(() => {
  jest.restoreAllMocks();
});

test("lists the installed skills in groups and hides built-ins that chat does not offer", async () => {
  open();
  // The Installed pill is open, in the same header as the catalog.
  expect(
    await screen.findByRole("link", { name: /^Installed \(\d+\)$/ })
  ).toBeVisible();
  expect(
    within(
      await screen.findByRole("region", { name: groups.organization })
    ).getByText("weekly-report")
  ).toBeInTheDocument();
  // A skill that is not installed is in the catalog, not on this page.
  expect(
    screen.queryByRole("region", { name: groups.mine })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Open standup" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("region", { name: groups.builtin })
  ).not.toBeInTheDocument();
});

test("the catalog lists only the skills that are not installed", async () => {
  open([], "/app/customize/skills");
  expect(
    await screen.findByRole("button", { name: "Open standup" })
  ).toBeVisible();
  expect(screen.queryByText("weekly-report")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("region", { name: groups.organization })
  ).not.toBeInTheDocument();
});

test("the + button on a catalog item installs the skill in one click", async () => {
  const fetchMock = open([], "/app/customize/skills");
  await setupUser().click(
    await screen.findByRole("button", {
      name: messages.customize.catalog.install.replace("{name}", "standup"),
    })
  );
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/plugins/off-skill/enabled",
    expect.objectContaining({ method: "PUT" })
  );
});

test("a skill of a plugin to install is in the catalog, and + installs the plugin", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  const toastSuccess = jest.spyOn(toast, "success");
  const plugin = customFixture({
    id: "guide-plugin",
    name: "academy-guide",
    kind: "plugin",
    enabled: false,
    owner: { id: "other", email: "other@example.com" },
    marketplace: {
      id: "m1",
      name: "anthropic-agent-skills",
      kind: "github",
      repository: "anthropics/skills",
      personal: false,
    },
    plugin: {
      manifest: null,
      needs: [],
      skills: [
        {
          path: "skills/academy-guide",
          name: "academy-guide",
          description: "Recommends courses.",
        },
      ],
    },
  });
  const fetchMock = mockFetch({
    "/api/plugins": { builtins: [], customs: [plugin] },
    "PUT /api/plugins/guide-plugin/enabled": { ...plugin, enabled: true },
  });
  render(<CustomizeSkillsPage />);

  const marketplace = await screen.findByRole("region", {
    name: "anthropic-agent-skills (company)",
  });
  expect(
    within(marketplace).getByText("from academy-guide · Recommends courses.")
  ).toBeInTheDocument();
  await setupUser().click(
    within(marketplace).getByRole("button", {
      name: "Install the academy-guide plugin",
    })
  );
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/plugins/guide-plugin/enabled",
    expect.objectContaining({ method: "PUT" })
  );
  await waitFor(() =>
    expect(toastSuccess).toHaveBeenCalledWith(
      "Installed the academy-guide plugin"
    )
  );
});

test("shows the built-in skills that chat offers", async () => {
  open([
    {
      name: "pptx",
      source: null,
      description: "Make slides",
      short_description: null,
      version_id: "pptx",
      built_in_skill_id: "pptx",
      plugin_id: null,
    },
  ]);
  const builtins = await screen.findByRole("region", {
    name: groups.builtin,
  });
  expect(within(builtins).getByText("pptx")).toBeInTheDocument();
});

test("a built-in skill opens its page", async () => {
  open([
    {
      name: "pptx",
      source: null,
      description: "Make slides",
      short_description: null,
      version_id: "pptx",
      built_in_skill_id: "pptx",
      plugin_id: null,
    },
  ]);
  await setupUser().click(
    await screen.findByRole("button", { name: "Open pptx" })
  );
  expect(window.location.pathname).toBe("/app/customize/skills/pptx");
});

test("a skill that is not installed opens from its catalog item", async () => {
  open([], "/app/customize/skills");
  await setupUser().click(
    await screen.findByRole("button", { name: "Open standup" })
  );
  expect(window.location.pathname).toBe("/app/customize/skills/off-skill");
});

test("a synced skill names its marketplace and whether it is personal", async () => {
  window.history.replaceState(null, "", "/app/customize/skills/installed");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        customFixture({
          id: "synced-skill",
          name: "academy-guide",
          owner: { id: "user-me", email: "me@example.com" },
          marketplace: {
            id: "m-personal",
            name: "anthropic-agent-skills",
            kind: "github",
            repository: "anthropics/skills",
            personal: true,
          },
        }),
      ],
    },
  });
  render(<CustomizeSkillsPage />);

  expect(
    await screen.findByText(/^from anthropic-agent-skills \(personal\)/)
  ).toBeInTheDocument();
});

test("a source that a search empties shows All, and opens again when the search clears", async () => {
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills?source=organization"
  );
  mockFetch({
    "/api/plugins/chat-skills": [],
    "/api/plugins": {
      builtins: [],
      customs: [
        off,
        customFixture({
          id: "org-off",
          name: "weekly-report",
          enabled: false,
          owner: { id: "other", email: "other@example.com" },
          published_version_number: 1,
        }),
      ],
    },
  });
  render(<CustomizeSkillsPage />);
  const user = setupUser();

  expect(await screen.findByText("weekly-report")).toBeVisible();
  expect(screen.queryByText("standup")).not.toBeInTheDocument();
  // The search leaves From your organization empty, so All shows the match.
  await user.type(screen.getByRole("searchbox"), "standup");

  expect(await screen.findByText("standup")).toBeVisible();
  expect(
    screen.getByRole("button", { name: messages.customize.catalog.all })
  ).toHaveAttribute("data-interactive-state", "selected");
  // The URL keeps the source, so clearing the search opens it again.
  await user.clear(screen.getByRole("searchbox"));
  expect(screen.getByText("weekly-report")).toBeVisible();
  expect(screen.queryByText("standup")).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: groups.organization })
  ).toHaveAttribute("data-interactive-state", "selected");
});

test("the Installed pill counts every installed skill, whatever the search", async () => {
  open([], "/app/customize/skills");
  const user = setupUser();
  await screen.findByRole("button", { name: "Open standup" });

  await user.type(screen.getByRole("searchbox"), "standup");
  expect(screen.getByRole("link", { name: "Installed (1)" })).toBeVisible();
});

test("on the installed view, a search that matches nothing says so", async () => {
  open();
  const user = setupUser();
  await screen.findByText("weekly-report");

  await user.type(screen.getByRole("searchbox"), "nothing like this");
  expect(screen.getByText(copy.noMatches.title)).toBeVisible();
  expect(
    screen.queryByText(messages.customize.installed.empty)
  ).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Installed (1)" })).toBeVisible();

  await user.click(screen.getByRole("button", { name: copy.noMatches.clear }));
  expect(screen.getByText("weekly-report")).toBeVisible();
});

test("the catalog keeps organization and shared skills apart, and each marketplace is its own source", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  const other = { id: "other", email: "other@example.com" };
  const marketplace = {
    kind: "github" as const,
    repository: "acme/skills",
    personal: false,
  };
  mockFetch({
    "/api/plugins/chat-skills": [],
    "/api/plugins": {
      builtins: [],
      customs: [
        off,
        customFixture({
          id: "org-off",
          name: "weekly-report",
          enabled: false,
          owner: other,
          published_version_number: 1,
        }),
        customFixture({
          id: "shared-off",
          name: "release-notes",
          enabled: false,
          owner: other,
          published_version_number: null,
        }),
        customFixture({
          id: "tools-off",
          name: "lint",
          description: "Lints code.",
          enabled: false,
          owner: other,
          marketplace: { ...marketplace, id: "m-tools", name: "tools" },
        }),
        customFixture({
          id: "docs-off",
          name: "summarize",
          enabled: false,
          owner: other,
          marketplace: { ...marketplace, id: "m-docs", name: "docs" },
        }),
      ],
    },
  });
  render(<CustomizeSkillsPage />);

  await screen.findByRole("button", { name: "Open lint" });
  expect(
    screen.getAllByRole("region").map((region) => region.ariaLabel)
  ).toEqual([
    groups.organization,
    groups.shared,
    groups.mine,
    "docs (company)",
    "tools (company)",
  ]);
  // The source names the marketplace, so the card does not repeat it.
  expect(
    within(screen.getByRole("region", { name: "tools (company)" })).getByText(
      "Lints code."
    )
  ).toBeInTheDocument();
});

test("the installed view lists its groups in the order of the catalog", async () => {
  window.history.replaceState(null, "", "/app/customize/skills/installed");
  mockFetch({
    "/api/plugins/chat-skills": [],
    "/api/plugins": {
      builtins: [],
      customs: [
        customFixture({
          id: "mine-on",
          name: "standup",
          owner: { id: "user-me", email: "me@example.com" },
        }),
        customFixture({
          id: "synced-on",
          name: "lint",
          owner: { id: "other", email: "other@example.com" },
          marketplace: {
            id: "m-1",
            name: "tools",
            kind: "github",
            repository: "acme/tools",
            personal: false,
          },
        }),
        customFixture({
          id: "org-on",
          name: "weekly-report",
          owner: { id: "other", email: "other@example.com" },
          published_version_number: 1,
        }),
      ],
    },
  });
  render(<CustomizeSkillsPage />);

  await screen.findByText("weekly-report");
  expect(
    screen.getAllByRole("region").map((region) => region.ariaLabel)
  ).toEqual([groups.organization, groups.mine, groups.marketplace]);
});

test("a marketplace named like a source stays its own source", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  mockFetch({
    "/api/plugins/chat-skills": [],
    "/api/plugins": {
      builtins: [],
      customs: [
        customFixture({
          id: "shared-off",
          name: "release-notes",
          enabled: false,
          owner: { id: "other", email: "other@example.com" },
          published_version_number: null,
        }),
        customFixture({
          id: "synced-off",
          name: "lint",
          enabled: false,
          owner: { id: "other", email: "other@example.com" },
          marketplace: {
            id: "m-1",
            name: groups.shared,
            kind: "github",
            repository: "acme/skills",
            personal: false,
          },
        }),
      ],
    },
  });
  render(<CustomizeSkillsPage />);
  const user = setupUser();

  const marketplace = `${groups.shared} (company)`;
  // The pill comes before the section title of the same name.
  const [pill] = await screen.findAllByRole("button", { name: marketplace });
  await user.click(pill!);
  expect(screen.getByText("lint")).toBeVisible();
  expect(screen.queryByText("release-notes")).not.toBeInTheDocument();
});

test("a link to a skill that is gone says so, not the catalog", async () => {
  open([], "/app/customize/skills/gone-skill");
  expect(
    await screen.findByText(messages.customize.skillPage.loadFailed)
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Open standup" })
  ).not.toBeInTheDocument();
});

test("an invalid skill's + is disabled, since the server rejects it", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  mockFetch({
    "/api/plugins/chat-skills": [],
    "/api/plugins": {
      builtins: [],
      customs: [{ ...off, can_toggle: false }],
    },
  });
  render(<CustomizeSkillsPage />);

  expect(
    await screen.findByRole("button", {
      name: messages.customize.catalog.install.replace("{name}", "standup"),
    })
  ).toBeDisabled();
});
