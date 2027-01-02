/**
 * @jest-environment jsdom
 */
import { act } from "@testing-library/react";
import { renderToString } from "react-dom/server";
import { useSWRConfig, type ScopedMutator } from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import ProductGatingWrapper from "@/providers/ProductGatingWrapper";
import SWRConfigProvider from "@/providers/SWRConfigProvider";
import { render, screen } from "@tests/setup/test-utils";

jest.mock("next/navigation", () => ({
  ...jest.requireActual("next/navigation"),
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/auth/login",
}));

const WITH_SETTINGS = { [SWR_KEYS.enterpriseSettings]: {} };
const COMMUNITY = { [SWR_KEYS.enterpriseSettings]: null };
let mutate: ScopedMutator;

function Content() {
  mutate = useSWRConfig().mutate;
  return <p>Sign in</p>;
}

function page(fallback: Record<string, unknown>) {
  return (
    <SWRConfigProvider fallback={fallback}>
      <ProductGatingWrapper>
        <Content />
      </ProductGatingWrapper>
    </SWRConfigProvider>
  );
}

test("the server renders an auth page when it has the settings", () => {
  expect(renderToString(page(WITH_SETTINGS))).toContain("Sign in");
  expect(renderToString(page(COMMUNITY))).toContain("Sign in");
});

test("the server sends no content without the settings", () => {
  expect(renderToString(page({}))).toBe("");
});

test("the page stays when a refresh renders the layout without the settings", () => {
  const { rerender } = render(page(WITH_SETTINGS));
  rerender(page({}));
  expect(screen.getByText("Sign in")).toBeVisible();
});

test("the page stays while the settings are fetched again after a save", async () => {
  jest.spyOn(globalThis, "fetch").mockReturnValue(new Promise(() => {}));
  render(page(WITH_SETTINGS));

  await act(async () => {
    void mutate(SWR_KEYS.enterpriseSettings);
  });

  expect(fetch).toHaveBeenCalledTimes(1);
  expect(screen.getByText("Sign in")).toBeVisible();
});
