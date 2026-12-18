import { act, render, screen, setupUser } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import CustomizeSidebarContent from "@/sections/customize/CustomizeSidebarContent";
import {
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";
import messages from "@/i18n/messages/en.json";

const copy = messages.customize.installed;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-me", email: "me@example.com" },
    isAdmin: false,
  }),
}));

afterEach(() => jest.restoreAllMocks());

test("an installed built-in skill is a row under its display name that opens its page", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  mockFetch({
    "/api/integrations/catalog": [],
    "/api/plugins/chat-skills": [
      {
        name: "pptx",
        source: null,
        description: "Make slides",
        short_description: null,
        version_id: "pptx",
        built_in_skill_id: "pptx",
        plugin_id: null,
      },
    ],
    "/api/plugins": {
      builtins: [builtinFixture({ id: "pptx", name: "pptx" })],
      customs: [],
    },
  });
  render(<CustomizeSidebarContent />);

  expect(
    await screen.findByRole("link", {
      name: messages.customize.builtinNames.pptx,
    })
  ).toHaveAttribute("href", "/app/customize/skills/pptx");
});

test("a dot marks an installed skill whose publish request waits for review", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  mockFetch({
    "/api/integrations/catalog": [],
    "/api/plugins/chat-skills": [],
    "/api/plugins": {
      builtins: [],
      customs: [
        customFixture({
          id: "pending",
          name: "pending-skill",
          user_permission: "OWNER",
          pending_version_number: 2,
        }),
        customFixture({
          id: "viewed",
          name: "viewed-skill",
          user_permission: "VIEWER",
          pending_version_number: 2,
        }),
      ],
    },
  });
  render(<CustomizeSidebarContent />);

  const pending = await screen.findByRole("link", { name: "pending-skill" });
  const markers = screen.getAllByRole("img", {
    name: "Waiting for admin review",
  });
  // Only a user who manages the skill can act on the request.
  expect(markers).toHaveLength(1);
  expect(pending.parentElement).toContainElement(markers[0] ?? null);
  expect(screen.getByRole("link", { name: "viewed-skill" })).toBeVisible();
});

test("the sidebar lists the installed skills by name", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  mockFetch({
    "/api/integrations/catalog": [],
    "/api/plugins/chat-skills": [],
    "/api/plugins": {
      builtins: [],
      customs: [
        customFixture({
          id: "own",
          name: "zeta-notes",
          owner: { id: "user-me", email: "me@example.com" },
          updated_at: "2026-12-01T00:00:00Z",
        }),
        customFixture({
          id: "shared",
          name: "Alpha-review",
          owner: { id: "other", email: "other@example.com" },
        }),
      ],
    },
  });
  render(<CustomizeSidebarContent />);

  const zeta = await screen.findByRole("link", { name: "zeta-notes" });
  const alpha = screen.getByRole("link", { name: "Alpha-review" });
  expect(
    alpha.compareDocumentPosition(zeta) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
});

function installedPlugin(id: string, name: string, skills: string[]) {
  return customFixture({
    id,
    name,
    kind: "plugin",
    plugin: {
      manifest: null,
      needs: [],
      hooks: [],
      skills: skills.map((skill) => ({
        path: `skills/${skill}`,
        name: skill,
        description: "",
      })),
    },
  });
}

test("the Skills sidebar lists every installed skill, then one row per installed plugin", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  mockFetch({
    "/api/integrations/catalog": [],
    "/api/plugins/chat-skills": [],
    "/api/plugins": {
      builtins: [],
      customs: [
        ...Array.from({ length: 12 }, (_, index) =>
          customFixture({ id: `s${index}`, name: `skill-${index}` })
        ),
        installedPlugin("kit", "review-kit", ["plan", "review"]),
        { ...installedPlugin("idle", "idle-kit", ["idle"]), enabled: false },
      ],
    },
  });
  render(<CustomizeSidebarContent />);

  expect(await screen.findByRole("link", { name: "skill-11" })).toBeVisible();
  expect(screen.getAllByRole("link", { name: /^skill-/ })).toHaveLength(12);
  const plugin = screen.getByRole("link", { name: /^review-kit/ });
  expect(plugin).toHaveAttribute(
    "href",
    "/app/customize/plugins/kit?tab=skills"
  );
  expect(screen.getByText("2 skills")).toBeVisible();
  expect(screen.queryByRole("link", { name: /idle/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "plan" })).not.toBeInTheDocument();
});

function mockInstalledPlugins() {
  return mockFetch({
    "/api/integrations/catalog": [],
    "/api/plugins/chat-skills": [],
    "/api/plugins": {
      builtins: [],
      customs: [
        customFixture({ id: "notes", name: "meeting-notes" }),
        installedPlugin("kit", "review-kit", ["budget-check"]),
        installedPlugin("write", "writing-kit", ["tighten"]),
      ],
    },
  });
}

test("the sidebar warms the integration catalog only after entering Customize", async () => {
  window.history.replaceState(null, "", "/app");
  const requests = mockInstalledPlugins();
  const view = render(<CustomizeSidebarContent />);
  expect(requests).not.toHaveBeenCalled();

  window.history.replaceState(null, "", "/app/customize/skills");
  view.rerender(<CustomizeSidebarContent />);
  expect(requests.mock.calls.map(([url]) => url)).not.toContain(
    "/api/integrations/catalog"
  );
  await screen.findByRole("link", { name: "meeting-notes" });
  expect(requests.mock.calls.map(([url]) => url)).toContain(
    "/api/integrations/catalog"
  );
});

test("the Installed row starts without a field; its search button opens one in place, focused", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  mockInstalledPlugins();
  render(<CustomizeSidebarContent />);
  const user = setupUser();

  const button = await screen.findByRole("button", { name: copy.search });
  expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  act(() => button.focus());
  await user.keyboard("{Enter}");
  const field = screen.getByRole("searchbox", { name: copy.search });
  expect(field).toHaveFocus();
  // The compact input is the size of the header row it replaces.
  expect(field.closest(".opal-input")).toHaveAttribute("data-size", "md");
  expect(
    screen.queryByRole("button", { name: copy.search })
  ).not.toBeInTheDocument();
});

test.each(["skills", "plugins"])(
  "Search installed on %s filters the rows and finds a plugin by its skills' names",
  async (tab) => {
    window.history.replaceState(null, "", `/app/customize/${tab}`);
    mockInstalledPlugins();
    render(<CustomizeSidebarContent />);
    const user = setupUser();

    await user.click(await screen.findByRole("button", { name: copy.search }));
    await user.keyboard("budget");
    expect(screen.getByRole("link", { name: /^review-kit/ })).toBeVisible();
    expect(
      screen.queryByRole("link", { name: "meeting-notes" })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: /^writing-kit/ })
    ).not.toBeInTheDocument();
  }
);

test("Escape clears the search, closes the field and returns focus to the search button", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  mockInstalledPlugins();
  render(<CustomizeSidebarContent />);
  const user = setupUser();

  // Escape handlers further up, such as the folded sidebar's peek card,
  // skip a key that the field already handled.
  const escapeHandled: boolean[] = [];
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Escape") escapeHandled.push(event.defaultPrevented);
  };
  document.addEventListener("keydown", onKeyDown);
  await user.click(await screen.findByRole("button", { name: copy.search }));
  await user.keyboard("budget{Escape}");
  document.removeEventListener("keydown", onKeyDown);
  expect(escapeHandled).toEqual([true]);
  expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: copy.search })).toHaveFocus();
  expect(screen.getByRole("link", { name: /^writing-kit/ })).toBeVisible();

  await user.keyboard("{Enter}");
  expect(screen.getByRole("searchbox", { name: copy.search })).toHaveValue("");
});

test("the field closes on blur only while it is empty", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  mockInstalledPlugins();
  render(<CustomizeSidebarContent />);
  const user = setupUser();

  await user.click(await screen.findByRole("button", { name: copy.search }));
  await user.keyboard("budget");
  await user.click(document.body);
  expect(screen.getByRole("searchbox", { name: copy.search })).toHaveValue(
    "budget"
  );

  await user.clear(screen.getByRole("searchbox", { name: copy.search }));
  await user.click(document.body);
  expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: /^writing-kit/ })).toBeVisible();
});

test("the Integrations sidebar lists only the connected integrations, by name", async () => {
  window.history.replaceState(null, "", "/app/customize/integrations");
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 1,
        name: "Zendesk",
        access: makeAccess({ state: "connected", reason: null }),
      }),
      makeMemberIntegration({ id: 2, name: "Linear" }),
      makeMemberIntegration({
        id: 3,
        name: "Box",
        access: makeAccess({ state: "not_available", reason: "not_set_up" }),
      }),
      makeMemberIntegration({
        id: 4,
        name: "asana",
        access: makeAccess({ state: "connected", reason: null }),
      }),
    ],
  });
  render(<CustomizeSidebarContent />);

  const zendesk = await screen.findByRole("link", { name: "Zendesk" });
  expect(zendesk).toHaveAttribute("href", "/app/customize/integrations/1");
  const asana = screen.getByRole("link", { name: "asana" });
  expect(
    asana.compareDocumentPosition(zendesk) & Node.DOCUMENT_POSITION_FOLLOWING
  ).toBeTruthy();
  expect(
    screen.queryByRole("link", { name: "Linear" })
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Box" })).not.toBeInTheDocument();
  expect(screen.getByText("Connected")).toBeInTheDocument();
  expect(screen.queryByText("Installed")).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Search connected" })
  ).toBeInTheDocument();
});

test("Search connected on integrations matches the description that the card shows", async () => {
  window.history.replaceState(null, "", "/app/customize/integrations");
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 7,
        name: "Docs Server",
        description: null,
        server_url: "https://mcp.example.com/mcp",
        status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
        access: makeAccess({ state: "connected", reason: null }),
      }),
      makeMemberIntegration({
        id: 8,
        name: "Team Linear",
        status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
        access: makeAccess({ state: "connected", reason: null }),
      }),
    ],
  });
  render(<CustomizeSidebarContent />);
  const user = setupUser();

  await user.click(
    await screen.findByRole("button", { name: copy.connectedSearch })
  );
  await user.keyboard("mcp.example.com");
  expect(screen.getByRole("link", { name: "Docs Server" })).toBeVisible();
  expect(
    screen.queryByRole("link", { name: "Team Linear" })
  ).not.toBeInTheDocument();
});
