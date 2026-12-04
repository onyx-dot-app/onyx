import { renderHook } from "@testing-library/react";
import { useSelectedLayoutSegments } from "next/navigation";
import { isAppRoute, useRenderedPathname } from "@opal/navigation";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useSelectedLayoutSegments: jest.fn(),
}));

const mockSegments = useSelectedLayoutSegments as jest.MockedFunction<
  typeof useSelectedLayoutSegments
>;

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
  // Another origin, also when a tab, a newline or a backslash hides the host.
  ["//evil.example/app", false],
  ["/\t/evil.example/app", false],
  ["/\n/evil.example/app", false],
  ["/\\evil.example/app", false],
  ["https://evil.example/app", false],
  // A host, even the check's own stand-in origin.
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
