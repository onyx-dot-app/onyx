import { render, screen, setupUser } from "@tests/setup/test-utils";
import { SvgFileText } from "@opal/icons";
import type { CatalogGroup } from "@/lib/customize/catalog";
import {
  CustomizeCatalog,
  type CatalogCard,
} from "@/sections/customize/CustomizeList";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

function group(title: string, names: string[]): CatalogGroup<CatalogCard> {
  return {
    key: title,
    title,
    items: names.map((name) => ({
      id: name,
      icon: SvgFileText,
      title: name,
      label: `Open ${name}`,
      onOpen: () => {},
    })),
  };
}

function catalog(
  available: CatalogGroup<CatalogCard>[],
  installed: CatalogGroup<CatalogCard>[] = []
) {
  return (
    <CustomizeCatalog
      tab="skills"
      query=""
      onQueryChange={() => {}}
      available={available}
      installed={installed}
      installedTotal={installed.length}
      empty={null}
    />
  );
}

test("a linked source that has no items yet opens when its items arrive", () => {
  window.history.replaceState(null, "", "/app/customize/skills?source=Later");
  const { rerender } = render(
    catalog([group("First", ["alpha"]), group("Later", [])])
  );
  // Until the source has items, All shows and the link keeps the source.
  expect(screen.getByRole("button", { name: "All" })).toHaveAttribute(
    "data-interactive-state",
    "selected"
  );
  expect(window.location.search).toBe("?source=Later");

  rerender(catalog([group("First", ["alpha"]), group("Later", ["beta"])]));
  expect(screen.getByRole("button", { name: "Later" })).toHaveAttribute(
    "data-interactive-state",
    "selected"
  );
  expect(screen.getByRole("button", { name: "Open beta" })).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Open alpha" })
  ).not.toBeInTheDocument();
});

test("an installed group that empties shows All, and shows again when it has items", async () => {
  window.history.replaceState(null, "", "/app/customize/skills/installed");
  const { rerender } = render(
    catalog([], [group("Mine", ["alpha"]), group("Shared", ["beta"])])
  );
  const user = setupUser();
  await user.click(screen.getByRole("button", { name: "Filter" }));
  await user.click(await screen.findByRole("option", { name: "Shared" }));
  expect(
    screen.queryByRole("button", { name: "Open alpha" })
  ).not.toBeInTheDocument();

  rerender(catalog([], [group("Mine", ["alpha"]), group("Shared", [])]));
  expect(screen.getByRole("button", { name: "Open alpha" })).toBeVisible();

  rerender(catalog([], [group("Mine", ["alpha"]), group("Shared", ["beta"])]));
  expect(screen.getByRole("button", { name: "Open beta" })).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Open alpha" })
  ).not.toBeInTheDocument();
});
