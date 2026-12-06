import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import CustomizePluginsPage from "@/sections/customize/CustomizePluginsPage";
import { detailFixture } from "@/sections/marketplaces/__fixtures__/marketplace";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: true,
    isScopedManager: false,
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-me", email: "me@example.com" },
    isAdmin: true,
  }),
}));
const mockRefreshSkillLists = jest.fn(() => Promise.resolve(true));
jest.mock("@/lib/skills/cache", () => ({
  ...jest.requireActual("@/lib/skills/cache"),
  refreshSkillListsChecked: () => mockRefreshSkillLists(),
}));
type OnAdded = (marketplace: ReturnType<typeof detailFixture>) => void;
jest.mock("@/sections/marketplaces/AddMarketplaceForm", () => ({
  AddMarketplaceForm: ({ onAdded }: { onAdded: OnAdded }) => (
    <button onClick={() => onAdded(detailFixture())}>Finish add</button>
  ),
}));

beforeEach(() => {
  mockRefreshSkillLists.mockClear();
  mockFetch({
    "/api/plugins": { builtins: [], customs: [] },
    "/api/marketplaces": { marketplaces: [] },
  });
});

async function addFromMenu(): Promise<void> {
  const user = setupUser();
  await user.click(await screen.findByRole("button", { name: "Add" }));
  await user.click(
    await screen.findByRole("menuitem", { name: "Add marketplace" })
  );
  await user.click(screen.getByRole("button", { name: "Finish add" }));
}

async function addFromEmptyState(): Promise<void> {
  const user = setupUser();
  await user.click(
    await screen.findByRole("button", { name: "Add marketplace" })
  );
  await user.click(screen.getByRole("button", { name: "Finish add" }));
}

test.each([
  [
    "/app/customize/plugins",
    `/app/customize/plugins?marketplaces=${detailFixture().id}`,
  ],
  ["/admin/plugins", `/admin/plugins?marketplaces=${detailFixture().id}`],
])(
  "on %s an added marketplace opens in the marketplaces and refreshes the plugin list",
  async (path, target) => {
    window.history.replaceState(null, "", path);
    render(<CustomizePluginsPage />);

    await addFromMenu();

    await waitFor(() =>
      expect(
        window.location.pathname + window.location.search + window.location.hash
      ).toBe(target)
    );
    await waitFor(() => expect(mockRefreshSkillLists).toHaveBeenCalled());
  }
);

test("a marketplace added from the empty state refreshes the plugin list", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  render(<CustomizePluginsPage />);

  await addFromEmptyState();

  await waitFor(() => expect(mockRefreshSkillLists).toHaveBeenCalled());
});
