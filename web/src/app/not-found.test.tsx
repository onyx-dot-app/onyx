import { render, waitFor } from "@tests/setup/test-utils";
import NotFound from "@/app/not-found";
import {
  getWindowPlaces,
  rememberWindowPlace,
} from "@/lib/sidebar/windowPlaces";

const mockReplace = jest.fn();
jest.mock("next/navigation", () => {
  const { nextNavigationMock } = jest.requireActual<
    typeof import("@tests/setup/mocks/nextNavigation")
  >("@tests/setup/mocks/nextNavigation");
  return {
    ...nextNavigationMock,
    usePathname: () => window.location.pathname,
    useRouter: () => ({
      ...nextNavigationMock.useRouter(),
      replace: mockReplace,
    }),
  };
});

test("a URL that matches nothing is forgotten as its window's place, then goes to sign in", async () => {
  window.history.replaceState(null, "", "/app/customize/skills/item/old-id");
  rememberWindowPlace("customize", "/app/customize/skills/item/old-id");
  render(<NotFound />);

  expect(getWindowPlaces().customize).toBeUndefined();
  await waitFor(() => expect(mockReplace).toHaveBeenCalled());
  expect(String(mockReplace.mock.calls[0]?.[0])).toContain("/auth/login");
});
