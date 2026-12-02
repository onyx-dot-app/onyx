import { act, renderHook } from "@tests/setup/test-utils";
import { SidebarStateProvider, useSidebarState } from "@opal/layouts";
import { useUnfoldForSettings } from "@/lib/sidebar/hooks";

let mockPathname = "/app";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => mockPathname,
  useSearchParams: () => new URLSearchParams(),
}));

beforeEach(() => {
  mockPathname = "/app";
  jest
    .spyOn(global, "fetch")
    .mockImplementation(async () => new Response(JSON.stringify(null)));
});

afterEach(() => jest.restoreAllMocks());

function renderAt(
  pathname: string,
  defaultFolded: boolean,
  onFoldedChange?: (folded: boolean) => void
) {
  mockPathname = pathname;
  return renderHook(
    () => {
      useUnfoldForSettings();
      return useSidebarState();
    },
    {
      wrapper: ({ children }) => (
        <SidebarStateProvider
          defaultFolded={defaultFolded}
          onFoldedChange={onFoldedChange}
        >
          {children}
        </SidebarStateProvider>
      ),
    }
  );
}

function navigate(rerender: () => void, pathname: string) {
  mockPathname = pathname;
  rerender();
}

test("a folded sidebar opens in Settings and folds again on leaving", () => {
  const { result, rerender } = renderAt("/app", true);
  expect(result.current.folded).toBe(true);

  navigate(rerender, "/app/settings/account");
  expect(result.current.folded).toBe(false);

  navigate(rerender, "/app/settings/appearance");
  expect(result.current.folded).toBe(false);

  navigate(rerender, "/app");
  expect(result.current.folded).toBe(true);
});

test("an open sidebar stays open after leaving Settings", () => {
  const { result, rerender } = renderAt("/app/settings/account", false);
  expect(result.current.folded).toBe(false);

  navigate(rerender, "/app");
  expect(result.current.folded).toBe(false);
});

test("a fold by the user in Settings is kept", () => {
  const { result, rerender } = renderAt("/app/settings/account", true);
  expect(result.current.folded).toBe(false);

  act(() => result.current.setFolded(true));
  expect(result.current.folded).toBe(true);

  act(() => result.current.setFolded(false));
  navigate(rerender, "/app");
  expect(result.current.folded).toBe(false);
});

test("the saved fold state stays the user's choice", () => {
  const onFoldedChange = jest.fn();
  const { result, rerender } = renderAt("/app", true, onFoldedChange);

  navigate(rerender, "/app/settings/account");
  expect(result.current.folded).toBe(false);
  navigate(rerender, "/app");
  expect(result.current.folded).toBe(true);
  expect(onFoldedChange).not.toHaveBeenCalled();

  navigate(rerender, "/app/settings/account");
  act(() => result.current.setFolded(true));
  expect(onFoldedChange).toHaveBeenLastCalledWith(true);
});
