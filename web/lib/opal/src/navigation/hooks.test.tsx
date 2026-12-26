import { act, renderHook } from "@testing-library/react";
import {
  usePathname,
  useRouter,
  useSelectedLayoutSegments,
} from "next/navigation";
import {
  isAppRoute,
  otherOriginUrl,
  useNavigation,
  useRenderedPathname,
  useRouteRendering,
} from "@opal/navigation";

jest.mock("next/navigation", () => {
  const { nextNavigationMock } = jest.requireActual<
    typeof import("@tests/setup/mocks/nextNavigation")
  >("@tests/setup/mocks/nextNavigation");
  return {
    ...nextNavigationMock,
    usePathname: jest.fn(nextNavigationMock.usePathname),
    useRouter: jest.fn(nextNavigationMock.useRouter),
    useSelectedLayoutSegments: jest.fn(),
  };
});

const mockSegments = useSelectedLayoutSegments as jest.MockedFunction<
  typeof useSelectedLayoutSegments
>;
const mockPathname = usePathname as jest.MockedFunction<typeof usePathname>;
const mockRouter = useRouter as jest.MockedFunction<typeof useRouter>;

test("names the rendered page under the base", () => {
  mockSegments.mockReturnValue(["language-models"]);
  const { result } = renderHook(() => useRenderedPathname("/admin"));
  expect(result.current).toBe("/admin/language-models");
});

test("skips route groups, which name no URL segment", () => {
  mockSegments.mockReturnValue(["(settings)", "theme"]);
  const { result } = renderHook(() => useRenderedPathname("/ee/admin"));
  expect(result.current).toBe("/ee/admin/theme");
});

test("is the base itself when the base page is rendered", () => {
  mockSegments.mockReturnValue([]);
  const { result } = renderHook(() => useRenderedPathname("/admin"));
  expect(result.current).toBe("/admin");
});

test.each([
  ["/app?chatId=1", true],
  ["/admin/agents", true],
  ["/app/agents#pinned", true],
  ["/app/%2F%2Fevil.example", true],
  ["//evil.example/app", false],
  ["/\t/evil.example/app", false],
  ["/\n/evil.example/app", false],
  ["/\\evil.example/app", false],
  ["https://evil.example/app", false],
  ["//app.invalid/app", false],
  ["javascript:alert(1)", false],
  // Not canonical: the parser would rewrite it, so it is not the URL that runs.
  ["app/agents", false],
  ["/app/a\tb", false],
  ["/app?q=a b", false],
  ["", false],
])("isAppRoute(%j) is %s", (url, expected) => {
  expect(isAppRoute(url)).toBe(expected);
});

describe("otherOriginUrl", () => {
  type DesktopWindow = Window & {
    __ONYX_DESKTOP__?: { handoffToken?: string };
  };
  afterEach(() => {
    delete (window as DesktopWindow).__ONYX_DESKTOP__;
  });

  test("is the page itself outside the desktop app", () => {
    expect(otherOriginUrl("https://billing.example/portal?s=1")).toBe(
      "https://billing.example/portal?s=1"
    );
  });

  test("is the desktop app's handoff in its main window", () => {
    (window as DesktopWindow).__ONYX_DESKTOP__ = {
      handoffToken: "launch-token",
    };
    const handoff = new URL(
      otherOriginUrl("https://billing.example/portal?s=1")
    );
    expect(handoff.origin).toBe(window.location.origin);
    expect(handoff.pathname).toBe("/__desktop/open");
    expect(Object.fromEntries(handoff.searchParams)).toEqual({
      t: "launch-token",
      url: "https://billing.example/portal?s=1",
    });
  });
});

describe("a shallow switch after a route navigation", () => {
  const replace = jest.fn();

  beforeEach(() => {
    replace.mockReset();
    mockRouter.mockReturnValue({
      back: jest.fn(),
      forward: jest.fn(),
      refresh: jest.fn(),
      push: jest.fn(),
      replace,
      prefetch: jest.fn(),
    });
    window.history.replaceState(null, "", "/app");
  });

  /**
   * The /app chrome with Next's view of the app: `commit` renders it with the
   * pathname and the route segments Next has committed.
   */
  function renderAppChrome() {
    mockPathname.mockReturnValue("/app");
    mockSegments.mockReturnValue([]);
    const view = renderHook(() => {
      useRouteRendering("/app");
      return useNavigation();
    });
    const commit = (pathname: string, segments: string[]) => {
      mockPathname.mockReturnValue(pathname);
      mockSegments.mockReturnValue(segments);
      view.rerender();
    };
    return { navigation: view.result.current, commit };
  }

  test("skips the router once Next commits the URL and its route together", () => {
    const { navigation, commit } = renderAppChrome();

    act(() => navigation.go("/app/automations"));
    commit("/app/automations", ["automations"]);
    act(() => navigation.go("/app"));
    commit("/app", []);
    expect(replace.mock.calls).toEqual([["/app/automations"], ["/app"]]);

    act(() => navigation.go("/app?chatId=1", { shallow: true }));

    expect(window.location.search).toBe("?chatId=1");
    expect(replace).toHaveBeenCalledTimes(2);
  });

  test("goes through the router until the route renders", () => {
    const { navigation, commit } = renderAppChrome();

    act(() => navigation.go("/app/automations"));
    // A render before Next applies the navigation still shows /app.
    commit("/app", []);
    act(() => navigation.go("/app/automations?tab=1", { shallow: true }));
    expect(replace).toHaveBeenLastCalledWith("/app/automations?tab=1");

    commit("/app/automations", ["automations"]);
    act(() => navigation.go("/app/automations?tab=2", { shallow: true }));

    expect(window.location.search).toBe("?tab=2");
    expect(replace).toHaveBeenCalledTimes(2);
  });
});
