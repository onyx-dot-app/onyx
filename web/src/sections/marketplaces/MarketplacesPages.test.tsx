import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  act,
  render,
  screen,
  setupUser,
  within,
} from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { headerActionNames, headerActions } from "@tests/setup/detailHeader";
import { useMarketplaces } from "@/lib/marketplaces/hooks";
import type { MarketplaceSummary } from "@/lib/marketplaces/types";
import MarketplacesPages, {
  type MarketplacesView,
} from "@/sections/marketplaces/MarketplacesPages";
import {
  MARKETPLACE_ID,
  detailFixture,
  summaryFixture,
} from "@/sections/marketplaces/__fixtures__/marketplace";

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

const DETAIL_URL = `/api/marketplaces/${MARKETPLACE_ID}`;

function Pages({ view }: { view: MarketplacesView }) {
  return (
    <MarketplacesPages
      view={view}
      list={useMarketplaces()}
      onView={jest.fn()}
      onOpenPlugin={jest.fn()}
      onAdded={jest.fn()}
    />
  );
}

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test("the list's Add is the primary button at the end of the header", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({ "/api/marketplaces": { marketplaces: [summaryFixture()] } });
  render(<Pages view={{ kind: "list" }} />);

  await screen.findByRole("table", { name: "Marketplaces" });
  expect(headerActionNames()).toEqual(["Add marketplace"]);
  expect(headerActions()[0]).toHaveAttribute(
    "data-interactive-prominence",
    "primary"
  );
});

test("a list that fails to refresh shows the error, not the empty list it had", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  render(
    <MarketplacesPages
      view={{ kind: "list" }}
      list={{
        marketplaces: [],
        error: new Error("offline"),
        isLoading: false,
        refresh: jest.fn(),
      }}
      onView={jest.fn()}
      onOpenPlugin={jest.fn()}
      onAdded={jest.fn()}
    />
  );

  expect(
    await screen.findByText("Could not load the marketplaces.")
  ).toBeVisible();
});

test("a marketplace page deletes from the trash after a confirmation, with no Uninstall", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins");
  mockFetch({
    "/api/marketplaces": { marketplaces: [summaryFixture()] },
    [DETAIL_URL]: detailFixture(),
  });
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  render(<Pages view={{ kind: "detail", id: MARKETPLACE_ID }} />);

  const remove = await screen.findByRole("button", {
    name: "Delete marketplace",
  });
  expect(headerActionNames()[0]).toBe("Delete marketplace");
  expect(remove).toHaveAttribute("data-interactive-prominence", "tertiary");
  expect(
    screen.queryByRole("button", { name: "Uninstall" })
  ).not.toBeInTheDocument();

  await user.click(remove);
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("acme/plugins");
  expect(
    await within(dialog).findByRole("list", { name: "Plugins to delete" })
  ).toBeInTheDocument();
});

test("a marketplace page that waits for GitHub refreshes until the answer", async () => {
  jest.useFakeTimers();
  window.history.replaceState(null, "", "/app/customize/plugins");
  let state: MarketplaceSummary["sync_on_push"] = "waiting";
  const fetchMock = mockFetch({
    "/api/marketplaces": { marketplaces: [summaryFixture()] },
    [DETAIL_URL]: () => detailFixture({ sync_on_push: state }),
  });
  const detailCalls = () =>
    fetchMock.mock.calls.filter(([url]) => String(url) === DETAIL_URL).length;
  render(<Pages view={{ kind: "detail", id: MARKETPLACE_ID }} />);

  expect(await screen.findByText(/waiting for GitHub/i)).toBeVisible();
  state = "on";
  await act(() => jest.advanceTimersByTimeAsync(3000));
  expect(screen.queryByText(/waiting for GitHub/i)).not.toBeInTheDocument();

  const calls = detailCalls();
  await act(() => jest.advanceTimersByTimeAsync(10_000));
  expect(detailCalls()).toBe(calls);
});
