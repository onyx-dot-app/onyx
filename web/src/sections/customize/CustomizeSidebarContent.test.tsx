import { render, screen } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import CustomizeSidebarContent from "@/sections/customize/CustomizeSidebarContent";
import { builtinFixture } from "@/lib/skills/__fixtures__/picker";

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

test("a built-in skill alone still leads to the installed view", async () => {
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

  // The sidebar leaves built-ins out, so View all is the way to them.
  expect(
    await screen.findByRole("link", { name: /View all \(1\)/ })
  ).toHaveAttribute("href", "/app/customize/skills/installed");
});
