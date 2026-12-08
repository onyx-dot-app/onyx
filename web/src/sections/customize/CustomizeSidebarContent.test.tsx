import { render, screen, setupUser } from "@tests/setup/test-utils";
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

test.each(["skills", "plugins"])(
  "Search installed on %s filters the rows and finds a plugin by its skills' names",
  async (tab) => {
    window.history.replaceState(null, "", `/app/customize/${tab}`);
    mockFetch({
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
    render(<CustomizeSidebarContent />);
    const user = setupUser();

    await user.type(
      await screen.findByRole("searchbox", { name: copy.search }),
      "budget"
    );
    expect(screen.getByRole("link", { name: /^review-kit/ })).toBeVisible();
    expect(
      screen.queryByRole("link", { name: "meeting-notes" })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: /^writing-kit/ })
    ).not.toBeInTheDocument();
  }
);

test("an integration whose organization sign-in expired stays in the sidebar", async () => {
  window.history.replaceState(null, "", "/app/customize/integrations");
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        auth_mode: "shared",
        status: { state: "needs_reconnect", reason: null },
        access: makeAccess({ state: "sign_in" }),
      }),
    ],
  });
  render(<CustomizeSidebarContent />);

  expect(await screen.findByRole("link", { name: "Linear" })).toHaveAttribute(
    "href",
    "/app/customize/integrations/1"
  );
});
