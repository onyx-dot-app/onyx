import {
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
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

function open(chatSkills: ChatSkill[] = []) {
  window.history.replaceState(null, "", "/app/customize/skills");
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

test("lists the skills in groups and hides built-ins that chat does not offer", async () => {
  open();
  const mine = await screen.findByRole("region", { name: copy.groups.mine });
  expect(within(mine).getByText("standup")).toBeInTheDocument();
  expect(
    within(
      screen.getByRole("region", { name: copy.groups.organization })
    ).getByText("weekly-report")
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("region", { name: copy.groups.builtin })
  ).not.toBeInTheDocument();
});

test("shows the built-in skills that chat offers", async () => {
  open([
    {
      name: "onyx:pptx",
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

test("Turn on enables a skill that is off", async () => {
  const fetchMock = open();
  const mine = await screen.findByRole("region", { name: copy.groups.mine });
  await setupUser().click(
    within(mine).getByRole("button", { name: copy.menu.turnOn })
  );
  expect(
    requestBody(fetchMock, "PUT", "/api/plugins/off-skill/enabled")
  ).toEqual({ enabled: true });
});

test("the second click of a double-click on Turn on does not open the skill", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  let enabled = false;
  mockFetch({
    "/api/plugins": () => ({ builtins: [], customs: [{ ...off, enabled }] }),
    "PUT /api/plugins/off-skill/enabled": () => {
      enabled = true;
      return { ...off, enabled };
    },
  });
  render(<CustomizeSkillsPage />);
  const mine = await screen.findByRole("region", { name: copy.groups.mine });
  await setupUser().click(
    within(mine).getByRole("button", { name: copy.menu.turnOn })
  );
  await waitFor(() =>
    expect(
      within(mine).queryByRole("button", { name: copy.menu.turnOn })
    ).not.toBeInTheDocument()
  );

  fireEvent.click(within(mine).getByRole("button", { name: "Open standup" }), {
    detail: 2,
  });

  expect(window.location.pathname).toBe("/app/customize/skills");
});

test("a synced skill names its marketplace and whether it is personal", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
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

test("a skill whose name another skill keeps says it is not loaded", async () => {
  window.history.replaceState(null, "", "/app/customize/skills");
  mockFetch({
    "/api/plugins": {
      builtins: [],
      customs: [
        customFixture({
          id: "held-skill",
          name: "notes",
          owner: { id: "other", email: "alice@example.com" },
          name_in_use: {
            name: "alice:notes",
            used_by_plugin: "notes",
            used_by_source: "alice@example.com",
          },
        }),
      ],
    },
  });
  render(<CustomizeSkillsPage />);

  expect(
    await screen.findByText(
      /Not loaded: alice:notes is already used by notes \(alice@example\.com\)/
    )
  ).toBeInTheDocument();
});
