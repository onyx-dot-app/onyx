import { render, screen } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import CustomizeSidebarContent from "@/sections/customize/CustomizeSidebarContent";
import {
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";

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

test("an installed built-in skill is a row that opens its page", async () => {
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

  expect(await screen.findByRole("link", { name: "pptx" })).toHaveAttribute(
    "href",
    "/app/customize/skills/pptx"
  );
  expect(
    screen.queryByRole("link", { name: /View all/ })
  ).not.toBeInTheDocument();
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
