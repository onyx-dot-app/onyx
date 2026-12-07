import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import CustomizeSkillsPage from "@/sections/customize/CustomizeSkillsPage";
import messages from "@/i18n/messages/en.json";
import {
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";
import type { ChatSkill } from "@/lib/skills/types";

const copy = messages.customize.skills;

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
      await screen.findByRole("region", { name: copy.groups.organization })
    ).getByText("weekly-report")
  ).toBeInTheDocument();
  // A skill that is not installed is in the catalog, not on this page.
  expect(
    screen.queryByRole("region", { name: copy.groups.mine })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Open standup" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("region", { name: copy.groups.builtin })
  ).not.toBeInTheDocument();
});

test("the catalog lists only the skills that are not installed", async () => {
  open([], "/app/customize/skills");
  expect(
    await screen.findByRole("button", { name: "Open standup" })
  ).toBeVisible();
  expect(screen.queryByText("weekly-report")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("region", { name: copy.groups.organization })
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
    name: copy.groups.marketplace,
  });
  expect(
    within(marketplace).getByText("from academy-guide · Recommends courses.")
  ).toBeInTheDocument();
  await setupUser().click(
    within(marketplace).getByRole("button", {
      name: messages.customize.catalog.install.replace(
        "{name}",
        "academy-guide"
      ),
    })
  );
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/plugins/guide-plugin/enabled",
    expect.objectContaining({ method: "PUT" })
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
    name: copy.groups.builtin,
  });
  expect(within(builtins).getByText("pptx")).toBeInTheDocument();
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
    `/app/customize/skills?source=${encodeURIComponent(copy.groups.shared)}`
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
  // The search leaves Shared with you empty, so All shows the match.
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
    screen.getByRole("button", { name: copy.groups.shared })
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
