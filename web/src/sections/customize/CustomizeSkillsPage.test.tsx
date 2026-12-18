import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  cleanup,
  render,
  screen,
  setupUser,
  waitFor,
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
const placement = catalogCopy.placement;
const sections = placement.sections;
const yours = "Your skills";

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
let mockAdminCapabilities: string[] = [];
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-me", email: "me@example.com" },
    isAdmin: false,
    adminCapabilities: mockAdminCapabilities,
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

/** `count` skills that other users shared and the user has not added, so
 * From your organization has that many cards. */
function sharedSkills(count: number) {
  return Array.from({ length: count }, (_, index) =>
    shared(`shared-${index}`, `shared-${String(index).padStart(2, "0")}`, {
      enabled: false,
    })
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
  mockAdminCapabilities = [];
});

test("the header explains the tab, with no filter row: the user's own skills are in Your skills", async () => {
  open([
    own("mine", "my-notes"),
    shared("theirs", "team-notes", { enabled: false }),
  ]);

  expect(await screen.findByText(copy.description)).toBeVisible();
  const mine = await screen.findByRole("region", { name: yours });
  expect(within(mine).getByText("my-notes")).toBeInTheDocument();
  const organization = screen.getByRole("region", {
    name: sections.organization,
  });
  expect(within(organization).getByText("team-notes")).toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: "Created by you" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: "Discover" })
  ).not.toBeInTheDocument();
});

test("a skill another user shared and an Organization library skill, not added, are both From your organization", async () => {
  open([
    shared("theirs", "team-notes", { enabled: false }),
    shared("library", "weekly-report", {
      marketplace: ORGANIZATION_LIBRARY,
      enabled: false,
    }),
  ]);

  const organization = await screen.findByRole("region", {
    name: sections.organization,
  });
  expect(within(organization).getByText("team-notes")).toBeInTheDocument();
  expect(within(organization).getByText("weekly-report")).toBeInTheDocument();
  expect(screen.getAllByRole("region")).toHaveLength(1);
});

test("a skill from a company or personal marketplace is in From your marketplaces, and its line names the repository", async () => {
  open([
    shared("synced", "academy-guide", {
      owner: null,
      enabled: false,
      marketplace: githubMarketplace({
        id: "m-acme",
        name: "acme-skills",
        repository: "acme/skills",
      }),
    }),
    own("mine-synced", "my-guide", {
      enabled: false,
      marketplace: githubMarketplace({
        id: "m-mine",
        name: "my-skills",
        repository: "me/skills",
        personal: true,
      }),
    }),
  ]);

  const marketplaces = await screen.findByRole("region", {
    name: sections.marketplaces,
  });
  expect(within(marketplaces).getByText("academy-guide")).toBeInTheDocument();
  expect(within(marketplaces).getByText("From acme/skills")).toBeVisible();
  expect(within(marketplaces).getByText("my-guide")).toBeInTheDocument();
  expect(within(marketplaces).getByText("From me/skills")).toBeVisible();
  expect(
    screen.queryByRole("region", { name: sections.organization })
  ).not.toBeInTheDocument();
});

test("a section shows 8 cards, then Show all links to the section's own page", async () => {
  open(sharedSkills(10));
  const organization = await screen.findByRole("region", {
    name: sections.organization,
  });
  expect(
    within(organization).getAllByRole("link", { name: /^shared-/ })
  ).toHaveLength(8);
  expect(
    within(organization).getByRole("link", { name: placement.showAll })
  ).toHaveAttribute("href", "/app/customize/skills?section=organization");
});

test("a section's own page shows its cards 12 to a page, under a Skills crumb", async () => {
  open(sharedSkills(15), {
    path: "/app/customize/skills?section=organization",
  });
  const cards = () => screen.getAllByRole("link", { name: /^shared-/ });
  expect(
    await screen.findByRole("heading", {
      name: sections.organization,
      level: 1,
    })
  ).toBeVisible();
  expect(screen.getByRole("link", { name: "Skills" })).toHaveAttribute(
    "href",
    "/app/customize/skills"
  );
  expect(cards()).toHaveLength(12);

  await user().click(screen.getByRole("button", { name: "Next page" }));
  expect(cards()).toHaveLength(3);
});

describe("the pages of From your marketplaces", () => {
  const ZEBRA = githubMarketplace({
    id: "m-zebra",
    name: "zebra-skills",
    repository: "zebra/skills",
  });
  const ACME = githubMarketplace({
    id: "m-acme",
    name: "acme-skills",
    repository: "acme/skills",
  });
  const MINE = githubMarketplace({
    id: "m-mine",
    name: "aardvark-skills",
    repository: "me/skills",
    personal: true,
  });
  // Every skill of this marketplace is on, so it waits in no From section.
  const DONE = githubMarketplace({
    id: "m-done",
    name: "done-skills",
    repository: "done/skills",
  });

  /** `count` skills from `marketplace` that the user has not added. */
  function fromMarketplace(
    marketplace: ReturnType<typeof githubMarketplace>,
    count: number
  ) {
    return Array.from({ length: count }, (_, index) =>
      shared(
        `${marketplace.id}-${index}`,
        `${marketplace.name}-${String(index).padStart(2, "0")}`,
        { owner: null, enabled: false, marketplace }
      )
    );
  }

  const skills = [
    ...fromMarketplace(MINE, 2),
    ...fromMarketplace(ZEBRA, 1),
    ...fromMarketplace(ACME, 15),
    shared("done-0", "done-skills-00", { owner: null, marketplace: DONE }),
  ];
  const regionNames = () =>
    screen
      .getAllByRole("region")
      .map((region) => region.getAttribute("aria-label"));

  test("the section's page has a section per marketplace, the company's first, then by name, each up to 8 rows with its own Show all", async () => {
    open(skills, { path: "/app/customize/skills?section=marketplaces" });
    expect(
      await screen.findByRole("heading", {
        name: sections.marketplaces,
        level: 1,
      })
    ).toBeVisible();
    expect(regionNames()).toEqual([
      "acme-skills",
      "zebra-skills",
      "aardvark-skills (personal)",
    ]);
    const acme = screen.getByRole("region", { name: "acme-skills" });
    expect(
      within(acme).getAllByRole("link", { name: /^acme-skills-/ })
    ).toHaveLength(8);
    expect(
      within(acme).getByRole("link", { name: placement.showAll })
    ).toHaveAttribute(
      "href",
      "/app/customize/skills?section=marketplaces&marketplace=m-acme"
    );
    expect(
      within(screen.getByRole("region", { name: "zebra-skills" })).queryByRole(
        "link",
        { name: placement.showAll }
      )
    ).not.toBeInTheDocument();
    // The heading names the marketplace, so the rows do not.
    expect(screen.queryByText(/^From \w+\/skills$/)).not.toBeInTheDocument();
  });

  test("a marketplace's page lists all its rows 12 to a page, with search, under a trail back up", async () => {
    open(skills, {
      path: "/app/customize/skills?section=marketplaces&marketplace=m-acme",
    });
    expect(
      await screen.findByRole("heading", { name: "acme-skills", level: 1 })
    ).toBeVisible();
    expect(screen.getByRole("link", { name: "Skills" })).toHaveAttribute(
      "href",
      "/app/customize/skills"
    );
    expect(
      screen.getByRole("link", { name: sections.marketplaces })
    ).toHaveAttribute("href", "/app/customize/skills?section=marketplaces");
    const rows = () => screen.queryAllByRole("link", { name: /-skills-/ });
    expect(rows()).toHaveLength(12);
    expect(rows().every((row) => row.textContent?.startsWith("acme-"))).toBe(
      true
    );
    expect(screen.queryByText(/^From \w+\/skills$/)).not.toBeInTheDocument();
    await user().click(screen.getByRole("button", { name: "Next page" }));
    expect(rows()).toHaveLength(3);

    await user().type(screen.getByRole("searchbox"), "acme-skills-14");
    expect(window.location.search).toBe(
      "?section=marketplaces&marketplace=m-acme&q=acme-skills-14"
    );
    expect(rows().map((row) => row.textContent)).toEqual(["acme-skills-14"]);
    await user().clear(screen.getByRole("searchbox"));
    await user().type(screen.getByRole("searchbox"), "zebra");
    expect(await screen.findByText(copy.noMatches.description)).toBeVisible();
    expect(
      screen.getByRole("heading", { name: "acme-skills", level: 1 })
    ).toBeVisible();
  });

  test.each([
    ["an unknown", "m-gone"],
    ["a malformed", "%%%"],
  ])(
    "%s marketplace id says the marketplace is not available",
    async (_, id) => {
      open(skills, {
        path: `/app/customize/skills?section=marketplaces&marketplace=${id}`,
      });
      expect(
        await screen.findByText(
          "This item is not available to you, or it was removed."
        )
      ).toBeVisible();
      expect(screen.getByRole("link", { name: "Skills" })).toHaveAttribute(
        "href",
        "/app/customize/skills"
      );
      expect(
        screen.queryByRole("link", { name: /-skills-/ })
      ).not.toBeInTheDocument();
    }
  );

  test("a marketplace page whose skills fail to load says so, not that the marketplace is gone", async () => {
    open([], {
      path: "/app/customize/skills?section=marketplaces&marketplace=m-acme",
      extra: { "/api/plugins": new Response(null, { status: 500 }) },
    });
    expect(await screen.findByText(copy.loadFailed)).toBeVisible();
    expect(
      screen.queryByText(
        "This item is not available to you, or it was removed."
      )
    ).not.toBeInTheDocument();
  });

  test("an empty marketplace id opens From your marketplaces", async () => {
    open(skills, {
      path: "/app/customize/skills?section=marketplaces&marketplace=",
    });
    expect(
      await screen.findByRole("heading", {
        name: sections.marketplaces,
        level: 1,
      })
    ).toBeVisible();
  });

  test("a marketplace whose skills are all on has no page of rows", async () => {
    open(skills, {
      path: "/app/customize/skills?section=marketplaces&marketplace=m-done",
    });
    expect(
      await screen.findByRole("heading", { name: "done-skills", level: 1 })
    ).toBeVisible();
    expect(screen.getByText(placement.sectionEmpty)).toBeVisible();
  });

  test("an item's list crumb returns to the marketplace's page", async () => {
    open(skills, {
      path: "/app/customize/skills?section=marketplaces&marketplace=m-acme",
    });
    await screen.findByRole("heading", { name: "acme-skills", level: 1 });
    cleanup();

    open(skills, { path: "/app/customize/skills/m-acme-0" });
    await screen.findByRole("heading", { name: "acme-skills-00" });
    expect(screen.getByRole("link", { name: "Skills" })).toHaveAttribute(
      "href",
      "/app/customize/skills?section=marketplaces&marketplace=m-acme"
    );
  });
});

test("an installed plugin's skills are not rows; a search finds them as Part of the plugin, and one opens under Plugins", async () => {
  const kit = {
    kind: "plugin" as const,
    plugin: {
      manifest: null,
      needs: [],
      hooks: [],
      skills: [{ path: "skills/plan", name: "plan", description: "Plan." }],
    },
  };
  open([
    shared("kit", "review-kit", { ...kit, enabled: true }),
    shared("idle", "idle-kit", {
      ...kit,
      enabled: false,
      plugin: {
        ...kit.plugin,
        skills: [{ path: "skills/idle", name: "plan-idle", description: "" }],
      },
    }),
  ]);
  await screen.findByText(copy.description);
  expect(screen.queryByText("plan")).not.toBeInTheDocument();

  await user().type(screen.getByRole("searchbox"), "plan");
  expect(await screen.findByText("Part of review-kit")).toBeVisible();
  // A plugin the user has not added gives no row; the hint points to it.
  expect(screen.queryByText("plan-idle")).not.toBeInTheDocument();
  await user().click(screen.getByText("plan"));
  expect(window.location.pathname + window.location.search).toBe(
    "/app/customize/plugins/kit?skill=skills%2Fplan"
  );
});

test("with only a plugin's skills, the overview is empty and a search still finds them", async () => {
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
  ]);
  expect(await screen.findByText(copy.empty.title)).toBeVisible();

  await user().type(screen.getByRole("searchbox"), "plan");
  expect(await screen.findByText("Part of review-kit")).toBeVisible();
});

test("+ adds a skill in one click", async () => {
  const skill = shared("off-skill", "standup", { enabled: false });
  const { fetchMock } = open([skill], {
    extra: {
      "PUT /api/plugins/off-skill/enabled": { ...skill, enabled: true },
    },
  });

  await user().click(
    await screen.findByRole("button", { name: "Enable standup" })
  );
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/plugins/off-skill/enabled",
    expect.objectContaining({ method: "PUT" })
  );
});

test("a skill a manager sees but was not given is left out, and one whose version has errors says Has errors and has no control", async () => {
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
    screen.getByText(
      `Shared by other@example.com · ${messages.customize.detail.status.invalid}`
    )
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Enable broken-skill" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", {
      name: catalogCopy.state.menuLabel.replace("{name}", "broken-skill"),
    })
  ).not.toBeInTheDocument();
  expect(screen.queryByText("not-given-skill")).not.toBeInTheDocument();
});

test("a row's menu has no Try in chat", async () => {
  open([shared("plugin-id", "team-notes")], {
    chatSkills: [
      chatSkill({
        name: "acme:team-notes",
        source: "acme",
        plugin_id: "plugin-id",
      }),
    ],
  });
  await user().click(
    await screen.findByRole("button", {
      name: catalogCopy.state.menuLabel.replace("{name}", "team-notes"),
    })
  );
  expect(
    await screen.findByRole("menuitem", { name: placement.actions.disable })
  ).toBeVisible();
  expect(
    screen.queryByRole("menuitem", { name: "Try in chat" })
  ).not.toBeInTheDocument();
});

test("a built-in that chat offers is in Your skills under its display name, Onyx and always on, and a search finds it by that name", async () => {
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
  const mine = await screen.findByRole("region", { name: yours });
  const name = messages.customize.builtinNames.pptx;
  expect(within(mine).getByText(name)).toBeInTheDocument();
  expect(
    within(mine).getByText(
      `${placement.source.onyx} · ${messages.customize.catalog.state.alwaysOn}`
    )
  ).toBeVisible();
  // Always on: no Remove, so no control.
  expect(
    screen.queryByRole("button", {
      name: catalogCopy.state.menuLabel.replace("{name}", name),
    })
  ).not.toBeInTheDocument();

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

test("a search that matches skills of the user's own and shared plugins counts them all and points to Plugins with the search", async () => {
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

test("the user's own skill that cannot be turned on is Not active in Your skills with no Add", async () => {
  open([own("own", "broken-notes", { enabled: false, can_toggle: false })], {
    path: "/app/customize/skills?section=yours",
  });

  const notActive = await screen.findByRole("region", {
    name: placement.notActive,
  });
  expect(within(notActive).getByText("broken-notes")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Enable broken-notes" })
  ).not.toBeInTheDocument();
});

test("a card's name links to its page, and the card itself is no tab stop", async () => {
  open([own("own", "notes", { description: "Take notes" })], {
    path: "/app/customize/skills?section=yours",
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
    path: "/app/customize/skills?section=yours",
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

  test("with a section's own page open", async () => {
    open(sharedSkills(9), {
      path: "/app/customize/skills?section=organization",
    });
    await screen.findByRole("heading", {
      name: sections.organization,
      level: 1,
    });
    cleanup();

    open(sharedSkills(9), { path: "/app/customize/skills/shared-0" });
    await screen.findByRole("heading", { name: "shared-00" });
    expect(listCrumb()).toHaveAttribute(
      "href",
      "/app/customize/skills?section=organization"
    );
  });

  test("with the search", async () => {
    open(sharedSkills(2));
    await user().type(await screen.findByRole("searchbox"), "shared-01");
    expect(window.location.search).toBe("?q=shared-01");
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
      path: "/app/customize/skills?section=organization",
    });
    await screen.findByRole("heading", {
      name: sections.organization,
      level: 1,
    });
    cleanup();

    render(<CustomizeSidebarContent />);
    expect(screen.getByRole("link", { name: "Skills" })).toHaveAttribute(
      "href",
      "/app/customize/skills"
    );
    cleanup();

    open(sharedSkills(9));
    expect(
      await screen.findByRole("region", { name: sections.organization })
    ).toBeVisible();
  });
});

test("a built-in plugin's skill is no row; a search finds it as Part of its plugin, which the user can only view", async () => {
  open([], {
    path: "/app/customize/skills?q=run",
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

  expect(await screen.findByText("Part of deep-research")).toBeVisible();
  expect(screen.queryByRole("region", { name: yours })).not.toBeInTheDocument();
  await user().click(
    screen.getByRole("button", {
      name: catalogCopy.state.menuLabel.replace("{name}", "run"),
    })
  );
  expect(
    screen.getByRole("menuitem", { name: placement.links.viewPlugin })
  ).toBeVisible();
  await user().keyboard("{Escape}");
  await user().click(screen.getByText("run"));
  expect(window.location.pathname + window.location.search).toBe(
    "/app/customize/plugins/research?skill=skills%2Frun"
  );
});

test("Add lists Create a skill, then Upload skill", async () => {
  open([own("mine", "my-notes")]);
  await user().click(
    await screen.findByRole("button", { name: copy.add.label })
  );
  expect(
    screen.getAllByRole("menuitem").map((item) => item.textContent)
  ).toEqual([copy.add.create, copy.add.upload]);
});

test("an empty section page shows the empty state", async () => {
  open([own("mine", "my-notes")], {
    path: "/app/customize/skills?section=onyx",
  });
  expect(await screen.findByText(placement.sectionEmpty)).toBeVisible();
  expect(screen.getByText(copy.description)).toBeVisible();
});

test("no matches says to try another search, and Clear empties it", async () => {
  open([own("mine", "my-notes")], { path: "/app/customize/skills?q=zzz" });
  expect(await screen.findByText(copy.noMatches.description)).toBeVisible();
  expect(copy.noMatches.description).toBe("Try another search.");

  await user().click(
    screen.getByRole("button", { name: copy.noMatches.clear })
  );
  expect(screen.getByRole("searchbox")).toHaveValue("");
  expect(await screen.findByRole("region", { name: yours })).toBeVisible();
  expect(screen.getByText("my-notes")).toBeVisible();
  expect(
    screen.queryByText(copy.noMatches.description)
  ).not.toBeInTheDocument();
});

describe("the M1 sections", () => {
  test("Your skills holds what is on and what the user created; the rest waits in From your organization with a hover +", async () => {
    open([
      own("mine", "my-notes", { is_personal: true }),
      customFixture({
        id: "lib-on",
        name: "brand-voice",
        marketplace: ORGANIZATION_LIBRARY,
        required_for_user: true,
        can_toggle: false,
      }),
      customFixture({
        id: "lib-off",
        name: "api-review",
        marketplace: ORGANIZATION_LIBRARY,
        enabled: false,
      }),
      shared("share-off", "okr-drafting", {
        enabled: false,
        public_permission: null,
      }),
    ]);

    const mine = await screen.findByRole("region", { name: yours });
    expect(within(mine).getByText("my-notes")).toBeVisible();
    expect(within(mine).getByText(placement.source.you)).toBeVisible();
    expect(
      within(mine).getByText(
        `${placement.source.organization} · ${messages.customize.catalog.state.required}`
      )
    ).toBeVisible();
    const org = screen.getByRole("region", {
      name: placement.sections.organization,
    });
    expect(within(org).getByText("api-review")).toBeVisible();
    // A source that repeats the heading is left out; a colleague's share
    // names them.
    expect(
      within(org).getAllByText(placement.source.organization)
    ).toHaveLength(1);
    expect(within(org).getByText(placement.source.organization).tagName).toBe(
      "H2"
    );
    expect(within(org).getByText("Shared by other@example.com")).toBeVisible();
    // The + to add shows on hover, named for its item.
    expect(
      within(org).getByRole("button", { name: "Enable api-review" })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: placement.sections.onyx })
    ).not.toBeInTheDocument();
  });

  test("Show all opens the section's own page, and Your skills splits Active and Not active", async () => {
    open([
      ...Array.from({ length: 9 }, (_, index) =>
        own(`own-${index}`, `own-${index}`, { is_personal: true })
      ),
      own("off", "own-off", { is_personal: true, enabled: false }),
    ]);
    const mine = await screen.findByRole("region", { name: yours });
    expect(within(mine).getAllByText(placement.source.you)).toHaveLength(8);
    expect(
      within(mine).getByRole("link", { name: placement.showAll })
    ).toHaveAttribute("href", "/app/customize/skills?section=yours");

    cleanup();
    open(
      [
        own("on", "own-on", { is_personal: true }),
        own("off", "own-off", { is_personal: true, enabled: false }),
      ],
      { path: "/app/customize/skills?section=yours" }
    );
    expect(
      await screen.findByRole("heading", { name: yours, level: 1 })
    ).toBeVisible();
    expect(
      within(screen.getByRole("region", { name: placement.active })).getByText(
        "own-on"
      )
    ).toBeVisible();
    expect(
      within(
        screen.getByRole("region", { name: placement.notActive })
      ).getByText("own-off")
    ).toBeVisible();
  });

  test("a search finds the skills inside the user's plugins as Part of the plugin", async () => {
    open(
      [
        customFixture({
          id: "kit",
          name: "review-kit",
          kind: "plugin",
          marketplace: ORGANIZATION_LIBRARY,
          plugin: {
            manifest: null,
            needs: [],
            hooks: [],
            skills: [
              { path: "skills/budget", name: "budget-check", description: "" },
            ],
          },
        }),
      ],
      { path: "/app/customize/skills?q=budget" }
    );
    expect(await screen.findByText("budget-check")).toBeVisible();
    expect(screen.getByText("Part of review-kit")).toBeVisible();
    await user().click(
      screen.getByRole("button", {
        name: catalogCopy.state.menuLabel.replace("{name}", "budget-check"),
      })
    );
    expect(
      screen.getByRole("menuitem", { name: placement.links.managePlugin })
    ).toBeVisible();
  });

  function menuItems(name: string) {
    return user()
      .click(
        screen.getByRole("button", {
          name: catalogCopy.state.menuLabel.replace("{name}", name),
        })
      )
      .then(() =>
        screen.getAllByRole("menuitem").map((item) => item.textContent)
      );
  }

  test("the user's own private skill's menu has Share, Move to organization, Remove and Delete", async () => {
    open([
      own("mine", "my-notes", { is_personal: true, current_version_id: "v1" }),
    ]);
    await screen.findByText("my-notes");
    expect(await menuItems("my-notes")).toEqual([
      placement.actions.share,
      messages.skills.modals.share.moveButton.label,
      placement.actions.disable,
      placement.actions.delete,
    ]);
  });

  test("a Can edit user gets Share on the row, as on the skill's page", async () => {
    open([shared("edit", "team-notes", { user_permission: "EDITOR" })]);
    await screen.findByText("team-notes");
    expect(await menuItems("team-notes")).toContain(placement.actions.share);
  });

  test.each([
    ["succeeds, the row goes before the lists refresh", 204, false],
    ["fails, the row and the confirmation stay", 500, true],
  ])("when Delete %s", async (_, status, stays) => {
    const mine = own("mine", "my-notes", {
      is_personal: true,
      current_version_id: "v1",
    });
    let listed = false;
    open([], {
      extra: {
        // The first load lists the skill; a refresh does not answer.
        "/api/plugins": () => {
          if (listed) return new Promise(() => undefined);
          listed = true;
          return { builtins: [], customs: [mine] };
        },
        "DELETE /api/plugins/mine": new Response(null, { status }),
      },
    });
    await screen.findByText("my-notes");
    await menuItems("my-notes");
    await user().click(
      screen.getByRole("menuitem", { name: placement.actions.delete })
    );
    const dialog = await screen.findByRole("dialog");
    await user().click(
      within(dialog).getByRole("button", {
        name: messages.skills.editor.deleteModal.label,
      })
    );

    if (stays) {
      await waitFor(() =>
        expect(
          within(dialog).getByRole("button", {
            name: messages.skills.editor.deleteModal.label,
          })
        ).toBeEnabled()
      );
      expect(screen.getByRole("dialog")).toBeVisible();
      // The modal hides the page from the accessibility tree.
      expect(
        screen.getByRole("button", {
          name: catalogCopy.state.menuLabel.replace("{name}", "my-notes"),
          hidden: true,
        })
      ).toBeInTheDocument();
    } else {
      await waitFor(() =>
        expect(screen.queryByText("my-notes")).not.toBeInTheDocument()
      );
    }
  });

  test("the user's own skill that the server will not delete has no Delete", async () => {
    open([
      own("mine", "my-notes", {
        is_personal: false,
        required_for_user: false,
        can_delete: false,
      }),
    ]);
    await screen.findByText("my-notes");
    expect(await menuItems("my-notes")).not.toContain(placement.actions.delete);
  });

  test("where publishing needs a review, the own skill's menu says Request for organization", async () => {
    open([
      own("mine", "my-notes", {
        is_personal: true,
        current_version_id: "v1",
        publish_action: "review",
      }),
    ]);
    await screen.findByText("my-notes");
    expect(await menuItems("my-notes")).toContain(
      messages.skills.modals.share.requestButton.label
    );
  });

  test("an organization item's menu has Manage in Admin only for a user who opens the admin skills", async () => {
    const library = customFixture({
      id: "lib",
      name: "brand-voice",
      marketplace: ORGANIZATION_LIBRARY,
    });
    open([library]);
    await screen.findByText("brand-voice");
    expect(await menuItems("brand-voice")).toEqual([placement.actions.disable]);
    cleanup();

    mockAdminCapabilities = ["admin"];
    open([library]);
    await screen.findByText("brand-voice");
    await user().click(
      screen.getByRole("button", {
        name: catalogCopy.state.menuLabel.replace("{name}", "brand-voice"),
      })
    );
    await user().click(
      screen.getByRole("menuitem", {
        name: messages.customize.detail.header.manageInAdmin,
      })
    );
    expect(window.location.pathname).toBe("/admin/skills/lib");
  });

  test("a skill inside a Required plugin offers View plugin, not Manage plugin", async () => {
    open(
      [
        customFixture({
          id: "kit",
          name: "sales-kit",
          kind: "plugin",
          marketplace: ORGANIZATION_LIBRARY,
          required_for_user: true,
          can_toggle: false,
          plugin: {
            manifest: null,
            needs: [],
            hooks: [],
            skills: [
              { path: "skills/call", name: "call-guide", description: "" },
            ],
          },
        }),
      ],
      { path: "/app/customize/skills?q=call" }
    );
    await screen.findByText("Part of sales-kit");
    expect(await menuItems("call-guide")).toEqual([placement.links.viewPlugin]);
  });

  test("a row never repeats its heading: Off shows under Your skills, not under Not active", async () => {
    const skills = [
      own("off", "own-off", { is_personal: true, enabled: false }),
    ];
    open(skills);
    const mine = await screen.findByRole("region", { name: yours });
    expect(
      within(mine).getByText(`${placement.source.you} · ${placement.notes.off}`)
    ).toBeVisible();
    cleanup();

    open(skills, { path: "/app/customize/skills?section=yours" });
    const notActive = await screen.findByRole("region", {
      name: placement.notActive,
    });
    expect(within(notActive).getByText(placement.source.you)).toBeVisible();
    expect(
      within(notActive).queryByText(new RegExp(placement.notes.off))
    ).not.toBeInTheDocument();
  });

  test("each card fills its grid row, so rows of cards line up", async () => {
    open([own("mine", "my-notes")]);
    const link = await screen.findByRole("link", { name: "my-notes" });
    expect(link.closest(".opal-select-card")).toHaveClass("h-full");
  });

  test("in Your skills an off item's + shows at rest in place of its menu; in From your organization the + shows on hover beside the menu", async () => {
    mockAdminCapabilities = ["admin"];
    open([
      own("off", "own-off", { is_personal: true, enabled: false }),
      customFixture({
        id: "lib-off",
        name: "api-review",
        marketplace: ORGANIZATION_LIBRARY,
        enabled: false,
      }),
    ]);
    const yoursPlus = await screen.findByRole("button", {
      name: "Enable own-off",
    });
    expect(yoursPlus.closest(".hoverable-item")).toBeNull();
    expect(
      screen.queryByRole("button", {
        name: catalogCopy.state.menuLabel.replace("{name}", "own-off"),
      })
    ).not.toBeInTheDocument();

    const fromPlus = screen.getByRole("button", { name: "Enable api-review" });
    expect(fromPlus.closest(".hoverable-item")).not.toBeNull();
    expect(
      screen.getByRole("button", {
        name: catalogCopy.state.menuLabel.replace("{name}", "api-review"),
      })
    ).toBeInTheDocument();
  });

  test("an organization skill the user owns has no Delete in its row; Admin deletes it", async () => {
    open([
      own("lib-own", "brand-voice", { marketplace: ORGANIZATION_LIBRARY }),
    ]);
    await screen.findByText("brand-voice");
    expect(await menuItems("brand-voice")).not.toContain(
      placement.actions.delete
    );
  });

  test("a Required skill's menu ends with a disabled Disable that says the organization requires it", async () => {
    open([
      customFixture({
        id: "req",
        name: "brand-voice",
        marketplace: ORGANIZATION_LIBRARY,
        required_for_user: true,
        can_toggle: false,
      }),
    ]);
    await screen.findByText("brand-voice");
    await user().click(
      screen.getByRole("button", {
        name: catalogCopy.state.menuLabel.replace("{name}", "brand-voice"),
      })
    );
    const items = screen.getAllByRole("menuitem");
    const disable = items.at(-1);
    expect(disable).toHaveTextContent(placement.actions.disable);
    expect(disable).toHaveAttribute("aria-disabled", "true");
    if (!disable) throw new Error("No item");
    await user().hover(disable);
    expect(
      (
        await screen.findAllByText(
          "This skill is required by your organization."
        )
      )[0]
    ).toBeInTheDocument();
  });
});
