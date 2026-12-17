import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  cleanup,
  render,
  screen,
  setupUser,
  within,
} from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import CustomizeSkillsPage from "@/sections/customize/CustomizeSkillsPage";
import CustomizeSidebarContent from "@/sections/customize/CustomizeSidebarContent";
import { customizeListQueries } from "@/sections/customize/useListCrumb";
import messages from "@/i18n/messages/en.json";
import {
  ORGANIZATION_LIBRARY,
  builtinFixture,
  customFixture,
  githubMarketplace,
} from "@/lib/skills/__fixtures__/picker";
import type { ChatSkill, CustomSkill } from "@/lib/skills/types";

const copy = messages.customize.skills;
const catalogCopy = messages.customize.catalog;
const sections = catalogCopy.sections;

// The path of the route on screen, when it lags behind the URL as it does
// while the next route loads.
let mockRenderedPath: string | null = null;
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
  useParams: () => {
    const id = /^\/app\/customize\/skills\/([^/]+)$/.exec(
      mockRenderedPath ?? window.location.pathname
    )?.[1];
    return id ? { id } : {};
  },
}));
let mockCanCreatePlugins = true;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: (permission: string) => ({
    isGlobalHolder: permission === "create:plugins" && mockCanCreatePlugins,
    isScopedManager: false,
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-me", email: "me@example.com" },
    isAdmin: false,
    adminCapabilities: [],
  }),
}));

const ME = { id: "user-me", email: "me@example.com" };
const OTHER = { id: "other", email: "other@example.com" };

function own(id: string, name: string, over: Partial<CustomSkill> = {}) {
  return customFixture({
    id,
    name,
    owner: ME,
    user_permission: "OWNER",
    ...over,
  });
}

function shared(id: string, name: string, over: Partial<CustomSkill> = {}) {
  return customFixture({ id, name, owner: OTHER, ...over });
}

/** `count` skills that other users shared, so From your organization has
 * that many cards. */
function sharedSkills(count: number) {
  return Array.from({ length: count }, (_, index) =>
    shared(`shared-${index}`, `shared-${String(index).padStart(2, "0")}`)
  );
}

function chatSkill(over: Partial<ChatSkill>): ChatSkill {
  return {
    name: "",
    source: null,
    description: "",
    short_description: null,
    version_id: "v1",
    path: "",
    built_in_skill_id: null,
    plugin_id: null,
    ...over,
  };
}

function open(
  customs: CustomSkill[],
  {
    path = "/app/customize/skills",
    chatSkills = [],
    builtins = [],
    extra = {},
  }: {
    path?: string;
    chatSkills?: ChatSkill[];
    builtins?: ReturnType<typeof builtinFixture>[];
    extra?: Parameters<typeof mockFetch>[0];
  } = {}
) {
  window.history.replaceState(null, "", path);
  const fetchMock = mockFetch({
    "/api/plugins/chat-skills": chatSkills,
    "/api/plugins": { builtins, customs },
    ...extra,
  });
  const { rerender } = render(<CustomizeSkillsPage />);
  return { fetchMock, rerender };
}

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

afterEach(() => {
  jest.restoreAllMocks();
  customizeListQueries.clear();
  mockRenderedPath = null;
  mockCanCreatePlugins = true;
});

test("the header explains the tab, and the user's own skills are only under Created by you", async () => {
  open([own("mine", "my-notes"), shared("theirs", "team-notes")]);

  expect(await screen.findByText(copy.description)).toBeVisible();
  const organization = await screen.findByRole("region", {
    name: sections.organization,
  });
  expect(within(organization).getByText("team-notes")).toBeInTheDocument();
  expect(screen.queryByText("my-notes")).not.toBeInTheDocument();

  const mine = screen.getByRole("link", { name: catalogCopy.filters.mine });
  expect(mine).toHaveAttribute("href", "/app/customize/skills?filter=mine");
  expect(mine).not.toHaveAttribute("aria-current");
  expect(
    screen.getByRole("link", { name: catalogCopy.filters.discover })
  ).toHaveAttribute("aria-current", "page");
});

// A user who lost create:plugins keeps the skills they created.
test.each([true, false])(
  "Created by you shows only the user's own skills (can create: %s)",
  async (canCreate) => {
    mockCanCreatePlugins = canCreate;
    open([own("mine", "my-notes"), shared("theirs", "team-notes")], {
      path: "/app/customize/skills?filter=mine",
    });
    expect(await screen.findByText("my-notes")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: catalogCopy.filters.mine })
    ).toHaveAttribute("aria-current", "page");
    expect(screen.queryByText("team-notes")).not.toBeInTheDocument();
    expect(screen.queryByRole("region")).not.toBeInTheDocument();
  }
);

test("a skill another user shared and an Organization library skill are both From your organization", async () => {
  open([
    shared("theirs", "team-notes"),
    shared("library", "weekly-report", { marketplace: ORGANIZATION_LIBRARY }),
  ]);

  const organization = await screen.findByRole("region", {
    name: sections.organization,
  });
  expect(within(organization).getByText("team-notes")).toBeInTheDocument();
  expect(within(organization).getByText("weekly-report")).toBeInTheDocument();
  expect(screen.getAllByRole("region")).toHaveLength(1);
});

test("a skill from a company marketplace is in its marketplace's section, after the organization's", async () => {
  open([
    shared("theirs", "team-notes"),
    shared("synced", "academy-guide", {
      owner: null,
      marketplace: githubMarketplace({
        id: "m-acme",
        name: "acme-skills",
        repository: "acme/skills",
      }),
    }),
  ]);

  const marketplace = await screen.findByRole("region", {
    name: "acme-skills",
  });
  expect(within(marketplace).getByText("academy-guide")).toBeInTheDocument();
  expect(
    within(marketplace).getByText("Marketplace · acme/skills")
  ).toBeVisible();
  expect(
    screen
      .getAllByRole("region")
      .map((region) => region.getAttribute("aria-label"))
  ).toEqual([sections.organization, "acme-skills"]);
});

test("a section shows 8 cards; Show all opens the rest in place and says so, and Show less closes them", async () => {
  const { rerender } = open(sharedSkills(10));
  const cards = () =>
    within(
      screen.getByRole("region", { name: sections.organization })
    ).getAllByRole("link", { name: /^shared-/ });
  await screen.findByRole("region", { name: sections.organization });
  expect(cards()).toHaveLength(8);
  const showAll = screen.getByRole("button", { name: "Show all (10)" });
  expect(showAll).toHaveAttribute("aria-expanded", "false");

  // Show all keeps its state in the URL, and the mocked router does not
  // render again on a URL change, so the test renders again.
  await user().click(showAll);
  rerender(<CustomizeSkillsPage />);
  expect(cards()).toHaveLength(10);
  const showLess = screen.getByRole("button", { name: catalogCopy.showLess });
  expect(showLess).toHaveAttribute("aria-expanded", "true");

  await user().click(showLess);
  rerender(<CustomizeSkillsPage />);
  expect(cards()).toHaveLength(8);
  expect(screen.getByRole("button", { name: "Show all (10)" })).toHaveAttribute(
    "aria-expanded",
    "false"
  );
});

test("a section that Show all opened shows its cards 12 to a page", async () => {
  const { rerender } = open(sharedSkills(15));
  const cards = () =>
    within(
      screen.getByRole("region", { name: sections.organization })
    ).getAllByRole("link", { name: /^shared-/ });
  await screen.findByRole("region", { name: sections.organization });

  await user().click(screen.getByRole("button", { name: "Show all (15)" }));
  rerender(<CustomizeSkillsPage />);
  expect(cards()).toHaveLength(12);

  await user().click(screen.getByRole("button", { name: "Next page" }));
  expect(cards()).toHaveLength(3);
});

test("From your plugins lists an installed plugin's skills by plugin, and a card opens under Plugins", async () => {
  open([
    shared("kit", "review-kit", {
      kind: "plugin",
      enabled: true,
      plugin: {
        manifest: null,
        needs: [],
        hooks: [],
        skills: [{ path: "skills/plan", name: "plan", description: "Plan." }],
      },
    }),
    shared("idle", "idle-kit", {
      kind: "plugin",
      enabled: false,
      plugin: {
        manifest: null,
        needs: [],
        hooks: [],
        skills: [{ path: "skills/idle", name: "idle", description: "" }],
      },
    }),
  ]);

  const plugins = await screen.findByRole("region", { name: sections.plugins });
  // The skill names its plugin; a plugin that is not installed has no card.
  expect(within(plugins).getByText("review-kit")).toBeVisible();
  expect(screen.queryByText("idle")).not.toBeInTheDocument();
  expect(
    within(plugins).getByRole("link", { name: catalogCopy.viewPlugins })
  ).toHaveAttribute("href", "/app/customize/plugins");

  await user().click(within(plugins).getByText("plan"));
  expect(window.location.pathname + window.location.search).toBe(
    "/app/customize/plugins/kit?skill=skills%2Fplan"
  );
});

test("+ installs a skill in one click", async () => {
  const skill = shared("off-skill", "standup", { enabled: false });
  const { fetchMock } = open([skill], {
    extra: {
      "PUT /api/plugins/off-skill/enabled": { ...skill, enabled: true },
    },
  });

  await user().click(
    await screen.findByRole("button", { name: "Install standup" })
  );
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/plugins/off-skill/enabled",
    expect.objectContaining({ method: "PUT" })
  );
});

test("a skill a manager sees but was not given is left out, and one whose version has errors shows Has errors and no control", async () => {
  open([
    shared("not-given", "not-given-skill", {
      enabled: false,
      can_toggle: false,
      member_visible: false,
    }),
    shared("broken", "broken-skill", {
      enabled: false,
      can_toggle: false,
      is_valid: false,
    }),
    shared("on", "team-notes"),
  ]);
  expect(await screen.findByText("team-notes")).toBeInTheDocument();
  expect(screen.getByText("broken-skill")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Install broken-skill" })
  ).not.toBeInTheDocument();
  const badge = screen.getByText(messages.customize.detail.status.invalid);
  await user().hover(badge);
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "This skill's current version has errors. It does not run, and you cannot turn it on or off until its owner fixes it."
  );
  expect(screen.queryByText("not-given-skill")).not.toBeInTheDocument();
});

test("Try in chat opens a new chat with the skill as the @ menu names it", async () => {
  open([shared("plugin-id", "team-notes")], {
    chatSkills: [
      chatSkill({
        name: "acme:team-notes",
        source: "acme",
        plugin_id: "plugin-id",
      }),
    ],
  });
  const u = user();
  await u.click(
    await screen.findByRole("button", {
      name: catalogCopy.state.menuLabel.replace("{name}", "team-notes"),
    })
  );
  await u.click(
    await screen.findByRole("menuitem", { name: catalogCopy.state.tryInChat })
  );
  expect(window.location.pathname + window.location.search).toBe(
    "/app?skill=acme%3Ateam-notes"
  );
});

test("Try in chat on a plugin's skill and command opens each one, also under a suffixed name", async () => {
  open(
    [
      shared("kit", "kit", {
        kind: "plugin",
        enabled: true,
        plugin: {
          manifest: null,
          needs: [],
          hooks: [],
          skills: [
            { path: "skills/review", name: "review", description: "Skill." },
            {
              path: "onyx-commands/command-review",
              name: "command-review",
              description: "Command.",
            },
          ],
        },
      }),
    ],
    {
      chatSkills: [
        // Another plugin holds `kit:review`, so this skill has a suffix.
        chatSkill({
          name: "kit:review-1a2b3c",
          path: "skills/review",
          plugin_id: "kit",
        }),
        chatSkill({
          name: "kit:command-review",
          path: "onyx-commands/command-review",
          plugin_id: "kit",
        }),
      ],
    }
  );
  const u = user();
  const plugins = await screen.findByRole("region", { name: sections.plugins });
  const tryInChat = async (name: string) => {
    await u.click(
      within(plugins).getByRole("button", {
        name: catalogCopy.state.menuLabel.replace("{name}", name),
      })
    );
    await u.click(
      await screen.findByRole("menuitem", {
        name: catalogCopy.state.tryInChat,
      })
    );
    return window.location.pathname + window.location.search;
  };
  expect(await tryInChat("review")).toBe("/app?skill=kit%3Areview-1a2b3c");
  window.history.replaceState(null, "", "/app/customize/skills");
  expect(await tryInChat("command-review")).toBe(
    "/app?skill=kit%3Acommand-review"
  );
});

test("a built-in that chat offers is From Onyx under its display name, always on, and a search finds it by that name", async () => {
  open([shared("on", "team-notes")], {
    builtins: [builtinFixture({ id: "pptx", name: "pptx" })],
    chatSkills: [
      chatSkill({
        name: "onyx:pptx",
        built_in_skill_id: "pptx",
        version_id: "pptx",
      }),
    ],
  });
  const builtins = await screen.findByRole("region", {
    name: sections.builtin,
  });
  const name = messages.customize.builtinNames.pptx;
  expect(within(builtins).getByText(name)).toBeInTheDocument();
  expect(within(builtins).getByText(catalogCopy.state.alwaysOn)).toBeVisible();

  await user().type(screen.getByRole("searchbox"), name.toLowerCase());
  expect(screen.queryByText("team-notes")).not.toBeInTheDocument();
  expect(screen.getByText(name)).toBeInTheDocument();
});

test("a search that matches skills of plugins the user has not installed points to Plugins", async () => {
  open([
    shared("idle", "idle-kit", {
      kind: "plugin",
      enabled: false,
      plugin: {
        manifest: null,
        needs: [],
        hooks: [],
        skills: [{ path: "skills/budget", name: "budget", description: "" }],
      },
    }),
  ]);
  await user().type(await screen.findByRole("searchbox"), "budget");

  expect(
    await screen.findByText(
      catalogCopy.pluginMatches.replace(
        "{count, plural, one {# plugin has} other {# plugins have}}",
        "1 plugin has"
      )
    )
  ).toBeVisible();
  expect(
    screen.getByRole("link", { name: catalogCopy.viewPlugins })
  ).toHaveAttribute("href", "/app/customize/plugins?q=budget");
});

test("a search that matches only the user's own plugins points to Plugins under Created by you", async () => {
  open([
    own("idle", "idle-kit", {
      kind: "plugin",
      enabled: false,
      plugin: {
        manifest: null,
        needs: [],
        hooks: [],
        skills: [{ path: "skills/budget", name: "budget", description: "" }],
      },
    }),
  ]);
  await user().type(await screen.findByRole("searchbox"), "budget");

  expect(
    await screen.findByRole("link", { name: catalogCopy.viewPlugins })
  ).toHaveAttribute("href", "/app/customize/plugins?filter=mine&q=budget");
});

test("a search that matches own and shared plugins counts and points to the shared ones on Discover", async () => {
  const kit = (id: string, name: string) => ({
    kind: "plugin" as const,
    enabled: false,
    plugin: {
      manifest: null,
      needs: [],
      hooks: [],
      skills: [{ path: `skills/${id}`, name, description: "" }],
    },
  });
  open([
    own("own-kit", "own-kit", kit("own", "budget-own")),
    shared("team-kit", "team-kit", kit("team", "budget-team")),
    shared("other-kit", "other-kit", kit("other", "budget-other")),
  ]);
  await user().type(await screen.findByRole("searchbox"), "budget");

  expect(
    await screen.findByText(
      catalogCopy.pluginMatches.replace(
        "{count, plural, one {# plugin has} other {# plugins have}}",
        "2 plugins have"
      )
    )
  ).toBeVisible();
  expect(
    screen.getByRole("link", { name: catalogCopy.viewPlugins })
  ).toHaveAttribute("href", "/app/customize/plugins?q=budget");
});

test("a link to a skill that is gone says so, not the catalog", async () => {
  open([shared("on", "team-notes")], {
    path: "/app/customize/skills/gone-skill",
  });
  expect(
    await screen.findByText(
      "This skill is not available to you, or it was removed."
    )
  ).toBeVisible();
  expect(screen.queryByText("team-notes")).not.toBeInTheDocument();
});

test("the user's own skill that cannot be turned on shows under Created by you with no control", async () => {
  open([own("own", "broken-notes", { enabled: false, can_toggle: false })], {
    path: "/app/customize/skills?filter=mine",
  });

  expect(await screen.findByText("broken-notes")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Install broken-notes" })
  ).not.toBeInTheDocument();
});

test("a card's name links to its page, and the card itself is no tab stop", async () => {
  open([own("own", "notes", { description: "Take notes" })], {
    path: "/app/customize/skills?filter=mine",
  });

  const link = await screen.findByRole("link", { name: "notes" });
  expect(link).toHaveAttribute("href", "/app/customize/skills/own");
  const card = link.closest<HTMLElement>(".opal-select-card");
  if (!card) throw new Error("No card");
  expect(card).not.toHaveAttribute("role");
  expect(card).not.toHaveAttribute("aria-label");
  expect(card).not.toHaveAttribute("tabindex", "0");
  // A click anywhere on the card opens the page too.
  await user().click(screen.getByText("Take notes"));
  expect(window.location.pathname).toBe("/app/customize/skills/own");
});

test("a cut description shows in full in a tooltip", async () => {
  jest.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(100);
  open([own("own", "notes", { description: "A long description" })], {
    path: "/app/customize/skills?filter=mine",
  });

  await user().hover(await screen.findByText("A long description"));
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "A long description"
  );
});

describe("the list crumb returns to the list as the user left it", () => {
  function listCrumb() {
    return screen.getByRole("link", { name: "Skills" });
  }

  test("with the sections Show all opened, which load opened", async () => {
    const { rerender } = open(sharedSkills(9));
    await user().click(
      await screen.findByRole("button", { name: "Show all (9)" })
    );
    expect(window.location.search).toBe("?expanded=organization");
    // The mocked router does not render again on a URL change.
    rerender(<CustomizeSkillsPage />);
    expect(
      await screen.findByRole("button", { name: "Show less" })
    ).toBeVisible();
    cleanup();

    open(sharedSkills(9), { path: "/app/customize/skills/shared-0" });
    await screen.findByRole("heading", { name: "shared-00" });
    expect(listCrumb()).toHaveAttribute(
      "href",
      "/app/customize/skills?expanded=organization"
    );
    cleanup();

    open(sharedSkills(9), {
      path: "/app/customize/skills?expanded=organization",
    });
    expect(
      await screen.findByRole("button", { name: "Show less" })
    ).toHaveAttribute("aria-expanded", "true");
  });

  test("with Created by you chosen", async () => {
    open([own("own", "notes")], { path: "/app/customize/skills?filter=mine" });
    await screen.findByText("notes");
    cleanup();

    open([own("own", "notes")], { path: "/app/customize/skills/own" });
    await screen.findByRole("heading", { name: "notes" });
    expect(listCrumb()).toHaveAttribute(
      "href",
      "/app/customize/skills?filter=mine"
    );
  });

  test("with the search", async () => {
    open(sharedSkills(2));
    await user().type(await screen.findByRole("searchbox"), "shared-01");
    expect(window.location.search).toBe("?q=shared-01");
    // The filter links keep the search.
    expect(
      screen.getByRole("link", { name: catalogCopy.filters.mine })
    ).toHaveAttribute("href", "/app/customize/skills?filter=mine&q=shared-01");
    expect(
      screen.getByRole("link", { name: catalogCopy.filters.discover })
    ).toHaveAttribute("href", "/app/customize/skills?q=shared-01");
    await user().clear(screen.getByRole("searchbox"));
    expect(window.location.href).toBe(
      `${window.location.origin}/app/customize/skills`
    );
    await user().type(screen.getByRole("searchbox"), "shared-01");
    cleanup();

    open(sharedSkills(2), { path: "/app/customize/skills/shared-1" });
    await screen.findByRole("heading", { name: "shared-01" });
    expect(listCrumb()).toHaveAttribute(
      "href",
      "/app/customize/skills?q=shared-01"
    );
  });

  test("with the search, when the URL also has a parameter the list does not use", async () => {
    open(sharedSkills(2), { path: "/app/customize/skills?utm_source=docs" });
    await user().type(await screen.findByRole("searchbox"), "shared-01");
    expect(window.location.search).toBe("?utm_source=docs&q=shared-01");
    cleanup();

    open(sharedSkills(2), { path: "/app/customize/skills/shared-1" });
    await screen.findByRole("heading", { name: "shared-01" });
    expect(listCrumb()).toHaveAttribute(
      "href",
      "/app/customize/skills?q=shared-01"
    );
  });

  test("and a link without the search opens it fresh, though the page stayed mounted", async () => {
    const { rerender } = open(sharedSkills(2));
    await user().type(await screen.findByRole("searchbox"), "shared-01");
    expect(screen.queryByText("shared-00")).not.toBeInTheDocument();

    window.history.pushState(null, "", "/app/customize/skills/shared-1");
    rerender(<CustomizeSkillsPage />);
    await screen.findByRole("heading", { name: "shared-01" });
    window.history.pushState(null, "", "/app/customize/skills");
    rerender(<CustomizeSkillsPage />);

    expect(await screen.findByRole("searchbox")).toHaveValue("");
    expect(screen.getByText("shared-00")).toBeInTheDocument();
  });

  test("with the search, while the subpage's route still loads", async () => {
    const { rerender } = open(sharedSkills(2));
    await user().type(await screen.findByRole("searchbox"), "shared-01");

    mockRenderedPath = "/app/customize/skills";
    window.history.pushState(null, "", "/app/customize/skills/shared-1");
    rerender(<CustomizeSkillsPage />);
    expect(screen.getByRole("searchbox")).toHaveValue("shared-01");

    mockRenderedPath = null;
    rerender(<CustomizeSkillsPage />);
    await screen.findByRole("heading", { name: "shared-01" });
    expect(listCrumb()).toHaveAttribute(
      "href",
      "/app/customize/skills?q=shared-01"
    );
  });

  test("and a link or Back on the list itself loads the search from the URL", async () => {
    const { rerender } = open(sharedSkills(2));
    await user().type(await screen.findByRole("searchbox"), "shared-01");

    // Back to an earlier search.
    window.history.pushState(null, "", "/app/customize/skills?q=shared-00");
    rerender(<CustomizeSkillsPage />);
    expect(await screen.findByRole("searchbox")).toHaveValue("shared-00");

    // The sidebar's link to the tab.
    window.history.pushState(null, "", "/app/customize/skills");
    rerender(<CustomizeSkillsPage />);
    expect(await screen.findByRole("searchbox")).toHaveValue("");
    expect(screen.getByText("shared-01")).toBeInTheDocument();
  });

  test("while the sidebar opens the tab fresh", async () => {
    open(sharedSkills(9), {
      path: "/app/customize/skills?expanded=organization",
    });
    await screen.findByRole("button", { name: "Show less" });
    cleanup();

    render(<CustomizeSidebarContent />);
    expect(screen.getByRole("link", { name: "Skills" })).toHaveAttribute(
      "href",
      "/app/customize/skills"
    );
    cleanup();

    open(sharedSkills(9));
    expect(
      await screen.findByRole("button", { name: "Show all (9)" })
    ).toHaveAttribute("aria-expanded", "false");
  });
});

test("a built-in plugin's skill is From Onyx, names its plugin and opens under Plugins", async () => {
  open([], {
    builtins: [
      builtinFixture({
        id: "research",
        name: "deep-research",
        kind: "plugin",
        plugin: {
          manifest: null,
          needs: [],
          hooks: [],
          skills: [
            { path: "skills/run", name: "run", description: "Research." },
          ],
        },
      }),
    ],
    chatSkills: [
      chatSkill({
        name: "onyx:deep-research:run",
        built_in_skill_id: "deep-research",
        version_id: "research",
        path: "skills/run",
      }),
    ],
  });

  const builtins = await screen.findByRole("region", {
    name: sections.builtin,
  });
  expect(within(builtins).getByText("deep-research")).toBeVisible();
  expect(
    screen.queryByRole("region", { name: sections.plugins })
  ).not.toBeInTheDocument();

  await user().click(within(builtins).getByText("run"));
  expect(window.location.pathname + window.location.search).toBe(
    "/app/customize/plugins/research?skill=skills%2Frun"
  );
});
